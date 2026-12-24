import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "collections/ansible_collections/cldr/automation/plugins/modules/ccf_kubeconfig.py"
spec = importlib.util.spec_from_file_location("ccf_kubeconfig", MODULE)
kubeconfig = importlib.util.module_from_spec(spec)
try:
    import ansible.module_utils.basic  # noqa: F401
except ImportError:
    basic = types.ModuleType("ansible.module_utils.basic")
    basic.AnsibleModule = object
    urls = types.ModuleType("ansible.module_utils.urls")
    urls.open_url = None
    with patch.dict(sys.modules, {"ansible": types.ModuleType("ansible"),
                                 "ansible.module_utils": types.ModuleType("ansible.module_utils"),
                                 "ansible.module_utils.basic": basic,
                                 "ansible.module_utils.urls": urls}):
        spec.loader.exec_module(kubeconfig)
else:
    spec.loader.exec_module(kubeconfig)


class Result(Exception):
    def __init__(self, value):
        self.value = value


class FakeModule:
    params = {}

    def __init__(self, **kwargs):
        self.params = dict(type(self).params)

    def exit_json(self, **kwargs):
        raise Result(kwargs)

    def fail_json(self, **kwargs):
        raise Result(dict(failed=True, **kwargs))


class Response(io.BytesIO):
    def getcode(self):
        return 200


class KubeconfigTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.directory.cleanup)
        self.dest = Path(self.directory.name) / "config"
        FakeModule.params = {
            "api_url": "https://ccf.example", "project_id": 42, "name": "team-kubeconfig",
            "dest": str(self.dest), "token": "private-token", "access_key": None,
            "secret_key": None, "ca_path": None,
        }
        self.items = []
        self.requests = []
        self.content = (b"apiVersion: v1\nkind: Config\nclusters:\n"
                        b"- name: cluster\n  cluster:\n    server: https://cluster.example\n"
                        b"contexts:\n- name: context\n  context:\n    cluster: cluster\n"
                        b"secret: private-content\n")
        self.create_result = {"isError": False, "id": "12"}
        self.malformed = False
        self.hidden_reads = 0
        self.created = False

    def open_url(self, url, data=None, method=None, **kwargs):
        parsed = urlsplit(url)
        body = json.loads(data) if data else None
        self.requests.append((method, parsed.path, body))
        if parsed.path == "/api/v1/kubeconfigrole":
            result = {"data": [{"id": 5, "name": "cluster-admin"}], "totalCount": 1}
        elif parsed.path == "/api/v1/kubeconfig" and method == "GET":
            offset = int(parse_qs(parsed.query)["Offset"][0])
            if self.created and self.hidden_reads:
                self.hidden_reads -= 1
                visible = []
            else:
                visible = self.items
            result = {"data": visible[offset:offset + 100],
                      "totalCount": len(visible) + (1 if self.malformed else 0)}
        elif parsed.path == "/api/v1/kubeconfig" and method == "POST":
            self.items.append(self.item())
            self.created = True
            result = self.create_result
        elif parsed.path == "/api/v1/kubeconfig/download":
            return Response(self.content)
        else:
            raise AssertionError(parsed.path)
        return Response(json.dumps(result).encode())

    @staticmethod
    def item(identifier=12, name="team-kubeconfig"):
        return {"id": identifier, "displayName": name, "projectId": 42,
                "kubeConfigRoleName": "cluster-admin", "namespace": None,
                "isAccessibleForAll": True, "canDownload": True}

    def run_module(self):
        with patch.object(kubeconfig, "AnsibleModule", FakeModule), \
                patch.object(kubeconfig, "open_url", self.open_url), \
                patch.object(kubeconfig.time, "sleep"), \
                self.assertRaises(Result) as result:
            kubeconfig.main()
        return result.exception.value

    def test_create_reuse_and_repair_permissions(self):
        result = self.run_module()
        self.assertTrue(result["changed"])
        self.assertEqual(result["kubeconfig_id"], 12)
        self.assertEqual(self.dest.read_bytes(), self.content)
        self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o600)
        self.assertIn(("POST", "/api/v1/kubeconfig", {
            "name": "team-kubeconfig", "projectId": 42, "isAccessibleForAll": True,
            "kubeConfigRoleId": 5,
        }), self.requests)
        self.assertIn(("POST", "/api/v1/kubeconfig/download", {"id": 12, "projectId": 42}), self.requests)
        self.assertNotIn("private-content", str(result))
        self.assertNotIn("private-token", str(result))
        self.assertFalse(self.run_module()["changed"])
        self.dest.chmod(0o644)
        self.assertTrue(self.run_module()["changed"])
        self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o600)
        self.content += b"# new config\n"
        self.assertTrue(self.run_module()["changed"])
        self.assertEqual(self.dest.read_bytes(), self.content)
        self.assertEqual(sum(r[1] == "/api/v1/kubeconfig" and r[0] == "POST" for r in self.requests), 1)

    def test_pagination_reuses_matching_item(self):
        self.items = [self.item(i + 100, "other-%d" % i) for i in range(100)] + [self.item()]
        result = self.run_module()
        self.assertEqual(result["kubeconfig_id"], 12)
        self.assertFalse(any(r[0] == "POST" and r[1] == "/api/v1/kubeconfig" for r in self.requests))

    def test_rejects_duplicate_and_incompatible_entries(self):
        self.items = [self.item(), self.item(13)]
        self.assertIn("Multiple", self.run_module()["msg"])
        self.items = [self.item()]
        self.items[0]["isAccessibleForAll"] = False
        self.assertIn("incompatible", self.run_module()["msg"])
        self.assertFalse(self.dest.exists())

    def test_incomplete_inventory_never_creates(self):
        self.malformed = True
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertIn("incomplete", result["msg"])
        self.assertFalse(any(r[0] == "POST" for r in self.requests))

    def test_symlink_not_followed(self):
        self.items = [self.item()]
        victim = Path(self.directory.name) / "victim"
        victim.write_bytes(b"untouched")
        self.dest.symlink_to(victim)
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertEqual(victim.read_bytes(), b"untouched")
        self.assertTrue(self.dest.is_symlink())

    def test_hardlink_is_not_modified(self):
        self.items = [self.item()]
        victim = Path(self.directory.name) / "victim"
        victim.write_bytes(self.content)
        victim.chmod(0o644)
        os.link(victim, self.dest)
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertEqual(stat.S_IMODE(victim.stat().st_mode), 0o644)

    def test_empty_download_is_not_written(self):
        self.items = [self.item()]
        self.content = b""
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertFalse(self.dest.exists())

    def test_missing_yaml_dependency_fails_before_network(self):
        with patch.object(kubeconfig, "yaml", None):
            result = self.run_module()
        self.assertIn("PyYAML", result["msg"])
        self.assertFalse(self.requests)

    def test_invalid_download_preserves_existing_file(self):
        self.items = [self.item()]
        previous = b"existing kubeconfig"
        self.dest.write_bytes(previous)
        self.dest.chmod(0o644)
        for invalid in (
            b"service temporarily unavailable: private-content",
            b"apiVersion: v1\nkind: Config\nclusters: []\ncontexts: []\n",
            b"apiVersion: v1\nkind: Config\nclusters: [\n",
            b"!!python/object/apply:os.system ['false']",
            b"apiVersion: v1\nkind: Config\nclusters:\n"
            b"- name: c\n  cluster: {server: 'https://example'}\n"
            b"contexts:\n- name: x\n  context: {cluster: missing}\n",
        ):
            with self.subTest(payload=invalid):
                self.content = invalid
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertNotIn("private-content", str(result))
                self.assertEqual(self.dest.read_bytes(), previous)
                self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o644)

    def test_creation_polling_handles_delayed_visibility(self):
        self.hidden_reads = 2
        result = self.run_module()
        self.assertTrue(result["changed"])
        self.assertEqual(result["kubeconfig_id"], 12)
        self.assertEqual(sum(r[0] == "GET" and r[1] == "/api/v1/kubeconfig"
                             for r in self.requests), 4)

    def test_creation_polling_stops_if_not_visible(self):
        self.hidden_reads = 10
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("could not be verified", result["msg"])
        self.assertFalse(self.dest.exists())
        self.assertEqual(sum(r[0] == "GET" and r[1] == "/api/v1/kubeconfig"
                             for r in self.requests), 6)

    def test_uncertain_create_reports_change_without_secrets(self):
        self.create_result = {"isError": True, "message": "private-content"}
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("may have changed", result["msg"])
        self.assertNotIn("private-content", str(result))
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
