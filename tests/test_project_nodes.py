import importlib.util
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

try:
    import ansible.module_utils.basic as ansible_basic
except ImportError:
    ansible_basic = None


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "collections/ansible_collections/cldr/automation/plugins/modules/ccf_project_nodes.py"


def load_module():
    modules = {name: types.ModuleType(name) for name in (
        "ansible", "ansible.module_utils", "ansible.module_utils.basic", "ansible.module_utils.urls"
    )}
    modules["ansible.module_utils.basic"].AnsibleModule = object
    modules["ansible.module_utils.urls"].open_url = None
    with patch.dict(sys.modules, modules):
        spec = importlib.util.spec_from_file_location("ccf_project_nodes", MODULE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class Result(Exception):
    def __init__(self, value):
        self.value = value


class FakeModule:
    def __init__(self, params, **kwargs):
        self.params = params
        self.spec = kwargs

    def fail_json(self, **kwargs):
        raise Result(dict(failed=True, **kwargs))

    def exit_json(self, **kwargs):
        raise Result(dict(failed=False, **kwargs))


class Response:
    def __init__(self, value):
        self.body = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def getcode(self):
        return 200

    def read(self, size):
        return self.body[:size]


class NodesTest(unittest.TestCase):
    def setUp(self):
        self.module = load_module()
        self.params = {
            "api_url": "https://ccf.example.com",
            "project_id": 42,
            "name_prefix": "team",
            "worker_count": 2,
            "master_count": 1,
            "worker_flavor": "work",
            "master_flavor": "master",
            "bastion_flavor": "small",
            "worker_disk_gib": 100,
            "master_disk_gib": 80,
            "bastion_disk_gib": 30,
            "token": "secret-token",
            "access_key": None,
            "secret_key": None,
            "ca_path": None,
        }
        self.servers = []
        self.calls = []
        self.get_response = None
        self.get_error = None
        self.post_error = None
        self.post_response = {"status": 200, "isError": False}
        self.get_snapshots = []

    def request(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if kwargs["method"] == "GET":
            if self.get_error:
                raise self.get_error
            if self.get_snapshots:
                return Response(self.get_snapshots.pop(0))
            value = (self.get_response if self.get_response is not None
                     else {"project": {"id": 42, "name": "team-awc", "status": "Ready"},
                           "data": list(self.servers)})
            return Response(value)
        if self.post_error:
            raise self.post_error
        body = json.loads(kwargs["data"])
        self.servers.append(dict(body, id=100 + len(self.servers)))
        return Response(self.post_response)

    def run_module(self):
        with patch.object(self.module, "AnsibleModule",
                          side_effect=lambda **kw: FakeModule(self.params, **kw)), \
                patch.object(self.module, "open_url", side_effect=self.request), \
                patch.object(self.module.time, "sleep"):
            try:
                self.module.main()
            except Result as result:
                return result.value
        self.fail("Module did not return")

    def test_create_and_reuse_with_secure_requests(self):
        result = self.run_module()
        self.assertFalse(result["failed"])
        self.assertTrue(result["changed"])
        self.assertEqual(result["created"], ["team-worker-1", "team-worker-2", "team-master-1", "team-bastion"])
        self.assertEqual(result["reused"], [])
        self.assertIsNone(result["deployment_pending"])
        bodies = [json.loads(k["data"]) for _, k in self.calls if k["method"] == "POST"]
        self.assertEqual(bodies, [
            {"name": name, "role": role, "flavor": flavor, "diskSize": disk * 1024 ** 3,
             "projectId": 42, "count": 1, "spotInstance": False, "useLocalDisk": False}
            for name, role, flavor, disk in (
                ("team-worker-1", "Kubeworker", "work", 100),
                ("team-worker-2", "Kubeworker", "work", 100),
                ("team-master-1", "Kubemaster", "master", 80),
                ("team-bastion", "Bastion", "small", 30),
            )
        ])
        for _, kwargs in self.calls:
            self.assertTrue(kwargs["validate_certs"])
            self.assertEqual(kwargs["follow_redirects"], "none")
            self.assertFalse(kwargs["use_netrc"])
            self.assertEqual(kwargs["headers"]["Authorization"], "Bearer secret-token")
        self.calls.clear()
        reused = self.run_module()
        self.assertFalse(reused["failed"])
        self.assertFalse(reused["changed"])
        self.assertEqual(reused["reused"], result["created"])
        self.assertEqual(reused["created"], [])
        self.assertIsNone(reused["deployment_pending"])
        self.assertEqual(len(self.calls), 1)

    def test_existing_nodes_reused_independent_of_network_metadata(self):
        nodes = [
            {"id": i, "name": name, "role": role, "flavor": flavor, "diskSize": disk * 1024 ** 3,
             "projectId": 42}
            for i, (name, role, flavor, disk) in enumerate((
                ("team-worker-1", "Kubeworker", "work", 100),
                ("team-worker-2", "Kubeworker", "work", 100),
                ("team-master-1", "Kubemaster", "master", 80),
                ("team-bastion", "Bastion", "small", 30),
            ), 1)
        ]
        for private_only in (True, False, None):
            with self.subTest(private_only=private_only):
                self.calls.clear()
                self.get_response = {"project": {"id": 42, "name": "team-awc", "privateOnly": private_only,
                                                 "cloudSubnets": [{"subnetId": "s", "subnetType": "Private"}]},
                                     "data": nodes}
                result = self.run_module()
                self.assertFalse(result["failed"])
                self.assertFalse(result["changed"])
                self.assertEqual(len(result["reused"]), 4)
                self.assertEqual(len(self.calls), 1)

    def test_creation_requires_safe_project_status(self):
        for status in ("Updating", "Repairing", "Failure", "FailedUpgrade", "FailedToImport",
                       "Deleting", "Upgrading", "unknown", "", None, 1):
            with self.subTest(status=status):
                self.calls.clear()
                self.get_response = {"project": {"id": 42, "name": "team-awc", "status": status},
                                     "data": []}
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertFalse(result["changed"])
                self.assertIn("node creation requires Ready or Null", result["msg"])
                self.assertEqual(len(self.calls), 1)
        for status in ("Ready", "Null"):
            with self.subTest(status=status):
                self.calls.clear()
                self.servers.clear()
                self.get_response = None
                self.get_snapshots = [{"project": {"id": 42, "name": "team-awc", "status": status},
                                       "data": []}]
                result = self.run_module()
                self.assertFalse(result["failed"])
                self.assertTrue(result["changed"])

    def test_existing_matching_nodes_reused_in_busy_failed_or_unknown_status(self):
        self.params.update(master_count=0, worker_count=0)
        self.servers = [{"id": 1, "projectId": 42, "name": "team-bastion", "role": "Bastion",
                         "flavor": "small", "diskSize": 30 * 1024 ** 3}]
        for status in ("Updating", "Failure", None):
            with self.subTest(status=status):
                self.calls.clear()
                self.get_response = {"project": {"id": 42, "name": "team-awc", "status": status},
                                     "data": self.servers}
                result = self.run_module()
                self.assertFalse(result["failed"])
                self.assertFalse(result["changed"])
                self.assertEqual(result["reused"], ["team-bastion"])
                self.assertEqual(len(self.calls), 1)

    def test_status_change_during_batch_stops_further_creates(self):
        self.get_snapshots = [
            {"project": {"id": 42, "name": "team-awc", "status": "Ready"}, "data": []},
            {"project": {"id": 42, "name": "team-awc", "status": "Updating"}, "data": []},
        ]
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("node creation requires Ready or Null", result["msg"])
        self.assertIn("may have changed", result["msg"])
        self.assertEqual(sum(call[1]["method"] == "POST" for call in self.calls), 1)

    def test_concurrent_node_appearance_stops_further_creates(self):
        self.get_snapshots = [
            {"project": {"id": 42, "name": "team-awc", "status": "Ready"}, "data": []},
            {"project": {"id": 42, "name": "team-awc", "status": "Ready"}, "data": [
                {"id": 55, "projectId": 42, "name": "team-worker-2"}]},
        ]
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("appeared during reconciliation", result["msg"])
        self.assertEqual(sum(call[1]["method"] == "POST" for call in self.calls), 1)

    def test_existing_conflict_prevents_all_writes(self):
        for field, value in (("role", "Bastion"), ("flavor", "other"), ("diskSize", 30 * 1024 ** 3),
                             ("role", None), ("flavor", None), ("diskSize", None),
                             ("diskSize", True), ("diskSize", float("nan"))):
            with self.subTest(field=field, value=value):
                node = {"id": 10, "projectId": 42, "name": "team-master-1", "role": "Kubemaster",
                        "flavor": "master", "diskSize": 80 * 1024 ** 3}
                node[field] = value
                self.servers = [node]
                self.calls.clear()
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertFalse(result["changed"])
                self.assertIn("conflicting or unverifiable", result["msg"])
                self.assertEqual(len(self.calls), 1)

    def test_invalid_inventories_do_not_create(self):
        valid = {"id": 1, "projectId": 42, "name": "other"}
        cases = [
            {"project": {"id": 43, "name": "team-awc"}, "data": []},
            {"project": {"id": 42, "name": "team-awc"}, "data": None},
            {"project": {"id": 42}, "data": []},
            {"project": {"id": 42, "name": "team-awc"}, "data": [valid, valid]},
            {"project": {"id": 42, "name": "team-awc"}, "data": [dict(valid, projectId=43)]},
            {"project": {"id": 42, "name": "team-awc"}, "data": [dict(valid, id=True)]},
        ]
        for response in cases:
            with self.subTest(response=response):
                self.calls.clear()
                self.get_response = response
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertFalse(result["changed"])
                self.assertEqual(len(self.calls), 1)

    def test_inventory_errors_fail_closed_without_exposing_credentials(self):
        for error in (URLError("secret-token"), HTTPError("https://x", 409, "secret-token", {}, io.BytesIO())):
            with self.subTest(error=error):
                self.calls.clear()
                self.get_error = error
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertFalse(result["changed"])
                self.assertNotIn("secret-token", result["msg"])
                self.assertEqual(len(self.calls), 1)
                if isinstance(error, HTTPError):
                    error.close()

    def test_project_and_node_combined_length_validated_before_writes(self):
        self.get_response = {"project": {"id": 42, "name": "a" * 36}, "data": []}
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertFalse(result["changed"])
        self.assertIn("40-character", result["msg"])
        self.assertEqual(len(self.calls), 1)

    def test_validation_precedes_requests(self):
        cases = [("api_url", "http://ccf.example.com"), ("api_url", "https://x:bad"),
                 ("project_id", 0), ("name_prefix", "invalid--prefix"),
                 ("worker_count", -1), ("master_count", 1001),
                 ("worker_disk_gib", 29), ("bastion_disk_gib", 4096),
                 ("master_flavor", "  "), ("token", "")]
        for field, value in cases:
            with self.subTest(field=field):
                old = self.params[field]
                self.params[field] = value
                self.calls.clear()
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertFalse(self.calls)
                self.params[field] = old

    def test_robot_auth_and_zero_counts(self):
        self.params.update(token=None, access_key="robot", secret_key="secret",
                           master_count=0, worker_count=0)
        result = self.run_module()
        self.assertFalse(result["failed"])
        self.assertTrue(result["changed"])
        self.assertEqual(result["created"], ["team-bastion"])
        for _, kwargs in self.calls:
            self.assertEqual(kwargs["url_username"], "robot")
            self.assertEqual(kwargs["url_password"], "secret")
            self.assertTrue(kwargs["force_basic_auth"])
            self.assertNotIn("Authorization", kwargs["headers"])

    def test_partial_reuse_and_extra_nodes(self):
        self.servers = [
            {"id": 1, "projectId": 42, "name": "team-worker-1", "role": "Kubeworker",
             "flavor": "work", "diskSize": float(100 * 1024 ** 3)},
            {"id": 2, "projectId": 42, "name": "unmanaged"},
        ]
        result = self.run_module()
        self.assertFalse(result["failed"])
        self.assertEqual(result["reused"], ["team-worker-1"])
        self.assertEqual(result["created"], ["team-worker-2", "team-master-1", "team-bastion"])
        self.assertEqual(len(self.servers), 5)

    def test_uncertain_write_and_rejected_response(self):
        for error, response in ((URLError("secret-token"), None),
                                (HTTPError("https://x", 409, "secret-token", {}, io.BytesIO()), None),
                                (None, {"status": 200}), (None, {"status": 500, "isError": True}),
                                (None, {"status": True, "isError": False}),
                                (None, {"status": 2 ** 31, "isError": False}),
                                (None, {"status": -(2 ** 31) - 1, "isError": False})):
            with self.subTest(error=error, response=response):
                self.calls.clear()
                self.servers.clear()
                self.post_error = error
                self.post_response = response
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertTrue(result["changed"])
                self.assertIn("may have changed", result["msg"])
                self.assertNotIn("secret-token", result["msg"])
                self.assertEqual(len(self.calls), 2)
                if isinstance(error, HTTPError):
                    error.close()

    def test_missing_nodes_after_writes_are_not_reported_successful(self):
        self.get_response = {"project": {"id": 42, "name": "team-awc", "status": "Ready"}, "data": []}
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("could not be verified", result["msg"])
        self.assertEqual(sum(call[1]["method"] == "GET" for call in self.calls), 9)

    def test_api_status_is_not_assumed_to_be_an_http_code(self):
        for status in (0, -(2 ** 31), 2 ** 31 - 1):
            with self.subTest(status=status):
                self.servers.clear()
                self.post_response = {"status": status, "isError": False}
                result = self.run_module()
                self.assertFalse(result["failed"])
                self.assertTrue(result["changed"])

    def test_inventory_visibility_is_retried_without_repeating_writes(self):
        empty = {"project": {"id": 42, "name": "team-awc", "status": "Ready"}, "data": []}
        self.get_snapshots = [empty] * 5
        result = self.run_module()
        self.assertFalse(result["failed"])
        self.assertEqual(len(result["created"]), 4)
        self.assertEqual(sum(call[1]["method"] == "POST" for call in self.calls), 4)
        self.assertEqual(sum(call[1]["method"] == "GET" for call in self.calls), 6)

    def test_duplicate_inventory_after_write_fails_uncertain(self):
        node = {"id": 1, "projectId": 42, "name": "team-bastion"}
        self.params.update(worker_count=0, master_count=0)
        self.get_snapshots = [
            {"project": {"id": 42, "name": "team-awc", "status": "Ready"}, "data": []},
            {"project": {"id": 42, "name": "team-awc"}, "data": [node, node]},
        ]
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("duplicate", result["msg"])
        self.assertIn("may have changed", result["msg"])

    def test_conflict_after_write_is_not_reported_successful(self):
        self.params.update(worker_count=0, master_count=0)
        self.get_snapshots = [
            {"project": {"id": 42, "name": "team-awc", "status": "Ready"}, "data": []},
            {"project": {"id": 42, "name": "team-awc"}, "data": [
                {"id": 1, "projectId": 42, "name": "team-bastion",
                 "role": "Bastion", "flavor": "other", "diskSize": 30 * 1024 ** 3}]},
        ]
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("conflicting or unverifiable", result["msg"])

    @unittest.skipIf(ansible_basic is None, "Ansible is not installed for this Python interpreter")
    def test_real_ansible_module_execution(self):
        output = io.StringIO()
        args = json.dumps({"ANSIBLE_MODULE_ARGS": {k: v for k, v in self.params.items()
                                                   if v is not None}}).encode()
        with patch.object(self.module, "AnsibleModule", ansible_basic.AnsibleModule), \
                patch.object(ansible_basic, "_ANSIBLE_ARGS", args), \
                patch.object(ansible_basic, "_ANSIBLE_PROFILE", "legacy", create=True), \
                patch.object(self.module, "open_url", side_effect=self.request), \
                patch.object(self.module.time, "sleep"), redirect_stdout(output):
            with self.assertRaises(SystemExit) as exit_result:
                self.module.main()
        self.assertEqual(exit_result.exception.code, 0, output.getvalue())
        result = json.loads(output.getvalue())
        self.assertTrue(result["changed"])
        self.assertEqual(len(result["created"]), 4)
        self.assertIsNone(result["deployment_pending"])


if __name__ == "__main__":
    unittest.main()
