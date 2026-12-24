import importlib.util
import io
import json
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

try:
    import ansible.module_utils.basic as ansible_basic
except ImportError:
    ansible_basic = None


MODULE = (Path(__file__).resolve().parents[1] /
          "collections/ansible_collections/cldr/automation/plugins/modules/ccf_project_nodes_delete.py")


def load_module():
    modules = {name: types.ModuleType(name) for name in (
        "ansible", "ansible.module_utils", "ansible.module_utils.basic", "ansible.module_utils.urls"
    )}
    modules["ansible.module_utils.basic"].AnsibleModule = object
    modules["ansible.module_utils.urls"].open_url = None
    with patch.dict(sys.modules, modules):
        spec = importlib.util.spec_from_file_location("ccf_project_nodes_delete", MODULE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class Result(Exception):
    def __init__(self, value):
        self.value = value


class FakeModule:
    def __init__(self, params, **kwargs):
        self.params = params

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


class DeleteNodesTest(unittest.TestCase):
    def setUp(self):
        self.module = load_module()
        self.params = {
            "action": "delete",
            "api_url": "https://ccf.example.com", "organization_id": 7,
            "project_id": 42, "project_name": "team-awc",
            "nodes": [{"id": 11, "name": "team-worker-1"},
                      {"id": 12, "name": "team-bastion"}],
            "ownership_confirmed": True, "retries": 3, "delay": 0,
            "token": "secret-token", "access_key": None, "secret_key": None, "ca_path": None,
        }
        self.nodes = [{"id": node_id, "name": name, "projectId": 42,
                       "organizationId": 7, "projectName": "team-awc", "role": role}
                      for node_id, name, role in (
                          (11, "team-worker-1", "Kubeworker"),
                          (12, "team-bastion", "Bastion"), (13, "unmanaged", "Kubemaster"))]
        self.calls = []
        self.snapshots = []
        self.post_response = {}
        self.post_error = None
        self.remove_on_post = True

    def inventory(self, nodes=None):
        return {"project": {"id": 42, "organizationId": 7, "name": "team-awc"},
                "data": list(self.nodes if nodes is None else nodes)}

    def request(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if kwargs["method"] == "GET":
            return Response(self.snapshots.pop(0) if self.snapshots else self.inventory())
        if self.post_error:
            raise self.post_error
        if self.remove_on_post:
            ids = json.loads(kwargs["data"])["serverIds"]
            self.nodes = [node for node in self.nodes if node["id"] not in ids]
        return Response(self.post_response)

    def run_module(self):
        with patch.object(self.module, "AnsibleModule", side_effect=lambda **kw: FakeModule(self.params, **kw)), \
                patch.object(self.module, "open_url", side_effect=self.request), \
                patch.object(self.module.time, "sleep"):
            try:
                self.module.main()
            except Result as result:
                return result.value
        self.fail("Module did not return")

    def test_explicit_delete_and_idempotent_retry(self):
        result = self.run_module()
        self.assertEqual(result, {"failed": False, "changed": True, "deleted": [11, 12], "already_absent": []})
        url, request = self.calls[1]
        self.assertTrue(url.endswith("/api/v1/project-deployment/delete"))
        self.assertEqual(json.loads(request["data"]), {
            "projectId": 42, "serverIds": [11, 12],
            "forceDeleteVClusters": False, "deleteAutoscalingServers": False,
        })
        self.assertEqual([node["id"] for node in self.nodes], [13])
        for _, call in self.calls:
            self.assertTrue(call["validate_certs"])
            self.assertFalse(call["use_netrc"])
            self.assertEqual(call["follow_redirects"], "none")
            self.assertEqual(call["headers"]["Authorization"], "Bearer secret-token")
        self.calls.clear()
        result = self.run_module()
        self.assertEqual(result, {"failed": False, "changed": False, "deleted": [], "already_absent": [11, 12]})
        self.assertEqual(len(self.calls), 1)

    def test_partial_absence_never_sends_unmanaged_or_absent_ids(self):
        self.nodes = self.nodes[1:]
        result = self.run_module()
        self.assertEqual(result["deleted"], [12])
        self.assertEqual(result["already_absent"], [11])
        self.assertEqual(json.loads(self.calls[1][1]["data"])["serverIds"], [12])

    def test_input_validation_before_any_requests(self):
        cases = [
            ("ownership_confirmed", False), ("organization_id", 0), ("project_id", 2 ** 31),
            ("project_name", ""), ("api_url", "http://example.com"),
            ("api_url", "https://example.com:bad"), ("nodes", []),
            ("nodes", [{"id": True, "name": "worker"}]),
            ("nodes", [{"id": 1, "name": "a"}, {"id": 1, "name": "b"}]),
            ("nodes", [{"id": 1, "name": "a"}, {"id": 2, "name": "a"}]),
            ("token", ""), ("retries", 0),
        ]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                old = self.params[key]
                self.params[key] = value
                self.calls.clear()
                self.assertTrue(self.run_module()["failed"])
                self.assertEqual(self.calls, [])
                self.params[key] = old

    def test_inventory_identity_and_collisions_fail_before_writing(self):
        cases = []
        for key, value in (("id", 43), ("organizationId", 8), ("name", "other")):
            item = self.inventory()
            item["project"][key] = value
            cases.append(item)
        cases.extend([
            self.inventory([dict(self.nodes[0], projectId=43)]),
            self.inventory([dict(self.nodes[0], organizationId=8)]),
            self.inventory([dict(self.nodes[0], projectName="other")]),
            self.inventory([self.nodes[0], self.nodes[0]]),
            self.inventory([dict(self.nodes[0], name="other")]),
            self.inventory([dict(self.nodes[0], id=99)]),
            self.inventory([dict(self.nodes[0], id=True)]),
        ])
        for snapshot in cases:
            with self.subTest(snapshot=snapshot):
                self.calls.clear()
                self.snapshots = [snapshot]
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertFalse(result["changed"])
                self.assertEqual(len(self.calls), 1)

    def test_uncertain_write_and_unverified_absence_fail_changed(self):
        for error, response, remove in (
            (URLError("secret-token"), {}, False),
            (HTTPError("https://x", 409, "secret-token", {}, io.BytesIO()), {}, False),
            (HTTPError("https://x", 404, "secret-token", {}, io.BytesIO()), {}, False),
            (None, {"isError": True}, False),
            (None, {}, False),
        ):
            with self.subTest(error=error, response=response):
                self.calls.clear()
                self.post_error, self.post_response, self.remove_on_post = error, response, remove
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertTrue(result["changed"])
                self.assertIn("may have changed", result["msg"])
                self.assertNotIn("secret-token", result["msg"])
                self.assertEqual(sum(call["method"] == "POST" for _, call in self.calls), 1)
                if isinstance(error, HTTPError):
                    error.close()

    def test_inventory_visibility_retries_without_repeating_delete(self):
        self.snapshots = [self.inventory(), self.inventory(), self.inventory([])]
        result = self.run_module()
        self.assertFalse(result["failed"])
        self.assertTrue(result["changed"])
        self.assertEqual(sum(call["method"] == "POST" for _, call in self.calls), 1)
        self.assertEqual(sum(call["method"] == "GET" for _, call in self.calls), 3)

    def test_conflict_after_write_is_uncertain(self):
        self.snapshots = [self.inventory(), self.inventory([dict(self.nodes[0], id=99)])]
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])

    def test_inventory_failure_after_write_is_uncertain(self):
        self.snapshots = [self.inventory(), {"project": None, "data": []}]
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("may have changed", result["msg"])

    def test_robot_auth(self):
        self.params.update(token=None, access_key="robot", secret_key="secret")
        self.assertFalse(self.run_module()["failed"])
        for _, call in self.calls:
            self.assertEqual(call["url_username"], "robot")
            self.assertEqual(call["url_password"], "secret")
            self.assertTrue(call["force_basic_auth"])
            self.assertNotIn("Authorization", call["headers"])

    def test_list_returns_only_node_identities_and_never_writes(self):
        self.params.update(action="list", nodes=None, ownership_confirmed=None)
        result = self.run_module()
        self.assertEqual(result, {"failed": False, "changed": False, "nodes": [
            {"id": 11, "name": "team-worker-1", "role": "Kubeworker"},
            {"id": 12, "name": "team-bastion", "role": "Bastion"},
            {"id": 13, "name": "unmanaged", "role": "Kubemaster"},
        ]})
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][1]["method"], "GET")
        self.assertTrue(self.calls[0][0].endswith("/api/v1/servers/42"))
        self.nodes = []
        self.calls.clear()
        self.assertEqual(self.run_module(), {"failed": False, "changed": False, "nodes": []})
        self.assertEqual(len(self.calls), 1)

    def test_list_rejects_bad_project_inventory_or_roles_without_writes(self):
        self.params.update(action="list", nodes=None, ownership_confirmed=None)
        cases = []
        for field, value in (("id", 43), ("organizationId", 8), ("name", "other")):
            snapshot = self.inventory()
            snapshot["project"][field] = value
            cases.append(snapshot)
        cases.extend([
            self.inventory([dict(self.nodes[0], projectId=43)]),
            self.inventory([self.nodes[0], self.nodes[0]]),
            self.inventory([dict(self.nodes[0], role=None)]),
            self.inventory([dict(self.nodes[0], role="")]),
        ])
        for snapshot in cases:
            with self.subTest(snapshot=snapshot):
                self.snapshots = [snapshot]
                self.calls.clear()
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertFalse(result["changed"])
                self.assertEqual([call["method"] for _, call in self.calls], ["GET"])

    def test_list_validates_identity_without_request(self):
        self.params.update(action="list", nodes=None, ownership_confirmed=None, project_id=0)
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertFalse(result["changed"])
        self.assertEqual(self.calls, [])

    @unittest.skipIf(ansible_basic is None, "Ansible is not installed for this Python interpreter")
    def test_real_ansible_module_execution(self):
        output = io.StringIO()
        args = json.dumps({"ANSIBLE_MODULE_ARGS": {k: v for k, v in self.params.items()
                                                   if v is not None and k != "action"}}).encode()
        with patch.object(self.module, "AnsibleModule", ansible_basic.AnsibleModule), \
                patch.object(ansible_basic, "_ANSIBLE_ARGS", args), \
                patch.object(ansible_basic, "_ANSIBLE_PROFILE", "legacy", create=True), \
                patch.object(self.module, "open_url", side_effect=self.request), \
                patch.object(self.module.time, "sleep"), redirect_stdout(output):
            with self.assertRaises(SystemExit) as result:
                self.module.main()
        self.assertEqual(result.exception.code, 0, output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["deleted"], [11, 12])

    @unittest.skipIf(ansible_basic is None, "Ansible is not installed for this Python interpreter")
    def test_real_ansible_list_without_delete_arguments(self):
        output = io.StringIO()
        params = {k: v for k, v in self.params.items()
                  if v is not None and k not in ("nodes", "ownership_confirmed")}
        params["action"] = "list"
        args = json.dumps({"ANSIBLE_MODULE_ARGS": params}).encode()
        with patch.object(self.module, "AnsibleModule", ansible_basic.AnsibleModule), \
                patch.object(ansible_basic, "_ANSIBLE_ARGS", args), \
                patch.object(ansible_basic, "_ANSIBLE_PROFILE", "legacy", create=True), \
                patch.object(self.module, "open_url", side_effect=self.request), redirect_stdout(output):
            with self.assertRaises(SystemExit) as result:
                self.module.main()
        self.assertEqual(result.exception.code, 0, output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["nodes"][0],
                         {"id": 11, "name": "team-worker-1", "role": "Kubeworker"})
        self.assertEqual([call["method"] for _, call in self.calls], ["GET"])


if __name__ == "__main__":
    unittest.main()
