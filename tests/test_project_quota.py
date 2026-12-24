import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit


MODULE_PATH = (Path(__file__).resolve().parents[1] / "collections/ansible_collections/cldr/automation"
               / "plugins/modules/ccf_project_quota.py")
SPEC = importlib.util.spec_from_file_location("ccf_project_quota", MODULE_PATH)
quota_module = importlib.util.module_from_spec(SPEC)
basic = types.ModuleType("ansible.module_utils.basic")
basic.AnsibleModule = None
urls = types.ModuleType("ansible.module_utils.urls")
urls.open_url = None
with patch.dict(sys.modules, {"ansible": types.ModuleType("ansible"),
                              "ansible.module_utils": types.ModuleType("ansible.module_utils"),
                              "ansible.module_utils.basic": basic,
                              "ansible.module_utils.urls": urls}):
    SPEC.loader.exec_module(quota_module)
GIB = 1073741824


class ModuleResult(Exception):
    def __init__(self, result):
        self.result = result


class FakeModule:
    def __init__(self, params, **kwargs):
        self.params = params

    def fail_json(self, **kwargs):
        raise ModuleResult(dict(kwargs, failed=True))

    def exit_json(self, **kwargs):
        raise ModuleResult(kwargs)


class Response:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def getcode(self):
        return 200

    def read(self, size):
        return json.dumps(self.content).encode()


class ProjectQuotaTest(unittest.TestCase):
    def setUp(self):
        self.params = {"api_url": "https://ccf.example.com", "organization_id": 7, "project_id": 42,
                       "server_cpu": 12, "server_ram_gib": 64, "server_disk_gib": 200,
                       "vm_cpu": None, "vm_ram_gib": None, "vm_volume_size_gib": None,
                       "token": "test-token", "access_key": None, "secret_key": None, "ca_path": None}
        self.quota = {"projectId": 42, "serverCpu": 8, "serverRam": 32 * GIB,
                      "serverDiskSize": 300 * GIB, "vmCpu": 3, "vmRam": 8 * GIB,
                      "vmVolumeSize": 12.5}
        self.project = {"id": 42, "organizationId": 7, "quotaId": 99}
        self.writes = []
        self.responses = {}
        self.ambiguous = False

    def open_url(self, url, data, method, headers, **kwargs):
        self.assertEqual(headers["Authorization"], "Bearer test-token")
        self.assertTrue(kwargs["validate_certs"])
        self.assertEqual(kwargs["follow_redirects"], "none")
        self.assertFalse(kwargs["use_netrc"])
        parsed = urlsplit(url)
        if method == "POST":
            self.assertEqual(parsed.path, "/api/v1/projectquotas/update")
            body = json.loads(data)
            self.writes.append(body)
            if self.ambiguous:
                raise URLError("unavailable")
            self.quota.update({field: body[field] for field in quota_module.FIELDS})
            return Response({"isError": False})
        query = parse_qs(parsed.query)
        self.assertEqual(query["OrganizationId"], ["7"])
        self.assertEqual(query["Offset"], ["0"])
        if parsed.path == "/api/v1/projects":
            self.assertEqual(query["Id"], ["42"])
            item = self.project
        elif parsed.path == "/api/v1/projectquotas":
            self.assertEqual(query["Id"], ["99"])
            item = self.quota
        else:
            self.fail("unexpected path")
        return Response(self.responses.get(parsed.path, {
            "data": [item], "totalCount": 1, "offset": 0, "hasMore": False,
        }))

    def run_module(self):
        with patch.object(quota_module, "AnsibleModule", side_effect=lambda **kw: FakeModule(self.params, **kw)), \
                patch.object(quota_module, "open_url", side_effect=self.open_url), \
                patch.object(quota_module.time, "sleep"):
            with self.assertRaises(ModuleResult) as result:
                quota_module.main()
        return result.exception.result

    def test_raise_only_server_minimums_and_reuse(self):
        result = self.run_module()
        self.assertTrue(result["changed"])
        self.assertEqual(result["quota_id"], 99)
        self.assertEqual(self.writes, [{
            "quotaId": 99, "serverCpu": 12, "serverRam": 64 * GIB,
            "serverDiskSize": 300 * GIB, "vmCpu": 3, "vmRam": 8 * GIB,
            "vmVolumeSize": 12.5,
        }])
        self.assertFalse(self.run_module()["changed"])
        self.assertEqual(len(self.writes), 1)

    def test_invalid_quota_and_inventory_are_rejected_without_write(self):
        for field, value in (("vmRam", 0), ("vmCpu", None), ("serverRam", 32 * GIB + 1),
                             ("serverCpu", 2.5), ("vmVolumeSize", float("nan"))):
            with self.subTest(field=field, value=value):
                old = self.quota[field]
                self.quota[field] = value
                self.assertTrue(self.run_module()["failed"])
                self.quota[field] = old
        self.responses["/api/v1/projectquotas"] = {
            "data": [], "totalCount": 1, "offset": 0, "hasMore": True, "nextOffset": 0,
        }
        self.assertIn("incomplete", self.run_module()["msg"])
        self.assertEqual(self.writes, [])

    def test_wrong_project_and_missing_quota_id_fail(self):
        self.project["quotaId"] = None
        self.assertTrue(self.run_module()["failed"])
        self.project["quotaId"] = 99
        self.quota["projectId"] = 43
        self.assertTrue(self.run_module()["failed"])
        self.assertEqual(self.writes, [])

    def test_duplicate_quota_and_invalid_update_response(self):
        self.responses["/api/v1/projectquotas"] = {
            "data": [self.quota, self.quota], "totalCount": 2, "offset": 0, "hasMore": False,
        }
        self.assertTrue(self.run_module()["failed"])
        self.assertEqual(self.writes, [])
        self.responses.clear()
        original = self.open_url

        def malformed(*args, **kwargs):
            response = original(*args, **kwargs)
            return Response({"isError": True}) if kwargs["method"] == "POST" else response

        with patch.object(self, "open_url", side_effect=malformed):
            result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertEqual(len(self.writes), 1)

    def test_update_rejects_unpreservable_api_range(self):
        self.quota["vmVolumeSize"] = 0.5
        result = self.run_module()
        self.assertIn("outside the API update limits", result["msg"])
        self.assertEqual(self.writes, [])

    def test_raise_vm_minimums_and_preserve_sufficient_values(self):
        self.params.update(server_cpu=8, server_ram_gib=32, server_disk_gib=300,
                           vm_cpu=2, vm_ram_gib=16, vm_volume_size_gib=20.25)
        result = self.run_module()
        self.assertTrue(result["changed"])
        self.assertEqual(self.writes[0], {
            "quotaId": 99, "serverCpu": 8, "serverRam": 32 * GIB, "serverDiskSize": 300 * GIB,
            "vmCpu": 3, "vmRam": 16 * GIB, "vmVolumeSize": 20.25,
        })
        self.assertFalse(self.run_module()["changed"])
        self.assertEqual(len(self.writes), 1)

    def test_one_vm_minimum_preserves_other_vm_values(self):
        self.params.update(server_cpu=8, server_ram_gib=32, server_disk_gib=300, vm_cpu=7)
        self.assertTrue(self.run_module()["changed"])
        self.assertEqual(self.writes[0]["vmCpu"], 7)
        self.assertEqual(self.writes[0]["vmRam"], 8 * GIB)
        self.assertEqual(self.writes[0]["vmVolumeSize"], 12.5)

    def test_vm_only_preserves_server_limits_and_is_idempotent(self):
        self.params.update(server_cpu=None, server_ram_gib=None, server_disk_gib=None,
                           vm_cpu=6, vm_ram_gib=16, vm_volume_size_gib=20.5)
        self.assertTrue(self.run_module()["changed"])
        self.assertEqual(self.writes[0], {
            "quotaId": 99, "serverCpu": 8, "serverRam": 32 * GIB, "serverDiskSize": 300 * GIB,
            "vmCpu": 6, "vmRam": 16 * GIB, "vmVolumeSize": 20.5,
        })
        self.assertFalse(self.run_module()["changed"])
        self.assertEqual(len(self.writes), 1)

    def test_mixed_minimums_preserve_omitted_fields(self):
        self.params.update(server_cpu=None, server_ram_gib=64, server_disk_gib=None,
                           vm_cpu=7)
        self.assertTrue(self.run_module()["changed"])
        self.assertEqual(self.writes[0], {
            "quotaId": 99, "serverCpu": 8, "serverRam": 64 * GIB, "serverDiskSize": 300 * GIB,
            "vmCpu": 7, "vmRam": 8 * GIB, "vmVolumeSize": 12.5,
        })

    def test_each_server_minimum_can_be_used_alone(self):
        baseline = dict(self.quota)
        for field, value, api_field, expected in (
                ("server_cpu", 10, "serverCpu", 10),
                ("server_ram_gib", 40, "serverRam", 40 * GIB),
                ("server_disk_gib", 400, "serverDiskSize", 400 * GIB)):
            with self.subTest(field=field):
                self.quota = dict(baseline)
                self.writes.clear()
                self.params.update(server_cpu=None, server_ram_gib=None, server_disk_gib=None)
                self.params[field] = value
                self.assertTrue(self.run_module()["changed"])
                self.assertEqual(self.writes[0][api_field], expected)
                for other in set(quota_module.FIELDS) - {api_field}:
                    self.assertEqual(self.writes[0][other], baseline[other])

    def test_no_minimums_fails_before_network(self):
        self.params.update(server_cpu=None, server_ram_gib=None, server_disk_gib=None)
        with patch.object(self, "open_url", side_effect=AssertionError("unexpected network request")):
            result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertIn("at least one", result["msg"])
        self.assertEqual(self.writes, [])

    def test_vm_only_verification_detects_omitted_server_change(self):
        self.params.update(server_cpu=None, server_ram_gib=None, server_disk_gib=None, vm_cpu=7)
        original = self.open_url

        def mutate(*args, **kwargs):
            response = original(*args, **kwargs)
            if kwargs["method"] == "POST":
                self.quota["serverCpu"] = 9
            return response

        with patch.object(self, "open_url", side_effect=mutate):
            result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("could not be verified", result["msg"])
        self.assertEqual(len(self.writes), 1)

    def test_invalid_vm_minimums_fail_without_write(self):
        for field, value in (("vm_cpu", 0), ("vm_cpu", 1000001), ("vm_ram_gib", -1),
                             ("vm_ram_gib", 102401), ("vm_volume_size_gib", 0.5),
                             ("vm_volume_size_gib", float("inf")),
                             ("vm_volume_size_gib", float("nan"))):
            with self.subTest(field=field, value=value):
                self.params[field] = value
                self.assertTrue(self.run_module()["failed"])
                self.params[field] = None
        self.assertEqual(self.writes, [])

    def test_vm_minimum_update_requires_verification(self):
        self.params.update(server_cpu=8, server_ram_gib=32, server_disk_gib=300, vm_cpu=7)
        original = self.open_url

        def mutate(*args, **kwargs):
            response = original(*args, **kwargs)
            if kwargs["method"] == "POST":
                self.quota["vmCpu"] = 6
            return response

        with patch.object(self, "open_url", side_effect=mutate):
            result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("could not be verified", result["msg"])
        self.assertIn("may have changed", result["msg"])
        self.assertEqual(len(self.writes), 1)

    def test_ambiguous_vm_update(self):
        self.params.update(server_cpu=8, server_ram_gib=32, server_disk_gib=300, vm_ram_gib=16)
        self.ambiguous = True
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("may have changed", result["msg"])
        self.assertEqual(len(self.writes), 1)

    def test_ambiguous_write_fails_changed_without_retry(self):
        self.ambiguous = True
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("may have changed", result["msg"])
        self.assertNotIn("test-token", str(result))
        self.assertEqual(len(self.writes), 1)

    def test_verification_detects_vm_change(self):
        original = self.open_url

        def mutate(*args, **kwargs):
            response = original(*args, **kwargs)
            if kwargs["method"] == "POST":
                self.quota["vmCpu"] = 4
            return response

        with patch.object(self, "open_url", side_effect=mutate):
            result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("could not be verified", result["msg"])
        self.assertEqual(len(self.writes), 1)


if __name__ == "__main__":
    unittest.main()
