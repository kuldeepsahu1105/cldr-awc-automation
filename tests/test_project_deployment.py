import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from urllib.error import URLError


MODULE = (Path(__file__).resolve().parents[1] / "collections/ansible_collections/cldr/"
          "automation/plugins/modules/ccf_project_deployment.py")


class Finished(Exception):
    def __init__(self, result):
        self.result = result


class Failed(Finished):
    pass


class FakeModule:
    def __init__(self, params):
        self.params = params

    def exit_json(self, **result):
        raise Finished(result)

    def fail_json(self, **result):
        raise Failed(result)


class Response:
    def __init__(self, value):
        self.content = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def getcode(self):
        return 200

    def read(self, size):
        return self.content


class ProjectDeploymentTest(unittest.TestCase):
    def run_module(self, states, pending=False, commit_response=None, commit_error=None):
        params = {
            "api_url": "https://ccf.example.com", "organization_id": 7,
            "project_id": 42, "project_name": "team-awc", "pending_changes": pending,
            "retries": 3, "delay": 0, "access_key": "key", "secret_key": "secret",
            "token": None, "ca_path": None,
        }
        writes = []
        responses = iter(states)
        last = states[-1]

        def open_url(url, **kwargs):
            if kwargs["method"] == "POST":
                writes.append((url, json.loads(kwargs["data"])))
                if commit_error:
                    raise commit_error
                return Response(commit_response if commit_response is not None else {})
            state = next(responses, last)
            return Response({"project": state})

        basic = types.ModuleType("ansible.module_utils.basic")
        basic.AnsibleModule = lambda **kwargs: FakeModule(params)
        urls = types.ModuleType("ansible.module_utils.urls")
        urls.open_url = open_url
        modules = {"ansible": types.ModuleType("ansible"),
                   "ansible.module_utils": types.ModuleType("ansible.module_utils"),
                   "ansible.module_utils.basic": basic, "ansible.module_utils.urls": urls}
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location("ccf_project_deployment_test", MODULE)
            loaded = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(loaded)
            try:
                loaded.main()
            except Finished as result:
                return result, writes
        self.fail("Module did not exit")

    @staticmethod
    def state(status, health="Healthy", **changes):
        item = {"id": 42, "organizationId": 7, "name": "team-awc",
                "status": status, "health": health}
        item.update(changes)
        return item

    def test_ready_project_is_not_recommitted(self):
        result, writes = self.run_module([self.state("Ready")])
        self.assertNotIsInstance(result, Failed)
        self.assertFalse(result.result["changed"])
        self.assertEqual(writes, [])

    def test_changed_nodes_commit_and_wait_for_healthy(self):
        result, writes = self.run_module([
            self.state("Ready"), self.state("Updating", "Unknown"), self.state("Ready")
        ], pending=True)
        self.assertNotIsInstance(result, Failed)
        self.assertTrue(result.result["changed"])
        self.assertEqual(writes, [("https://ccf.example.com/api/v1/project-deployment/commit",
                                   {"projectId": 42})])

    def test_initial_project_commits(self):
        result, writes = self.run_module([self.state("Null", "None"), self.state("Ready")])
        self.assertNotIsInstance(result, Failed)
        self.assertTrue(result.result["changed"])
        self.assertEqual(len(writes), 1)

    def test_updating_project_is_not_committed_again(self):
        result, writes = self.run_module([self.state("Updating")], pending=True)
        self.assertIsInstance(result, Failed)
        self.assertEqual(writes, [])

    def test_rejects_mismatched_identity(self):
        result, writes = self.run_module([self.state("Ready", organizationId=8)])
        self.assertIsInstance(result, Failed)
        self.assertEqual(writes, [])

    def test_timeout_reports_no_change(self):
        result, writes = self.run_module([self.state("Updating", "None")])
        self.assertIsInstance(result, Failed)
        self.assertFalse(result.result["changed"])
        self.assertIn("polling limit", result.result["msg"])
        self.assertEqual(writes, [])

    def test_stale_ready_does_not_confirm_a_new_rollout(self):
        result, writes = self.run_module([self.state("Ready")], pending=True)
        self.assertIsInstance(result, Failed)
        self.assertTrue(result.result["changed"])
        self.assertIn("cannot be verified", result.result["msg"])
        self.assertEqual(len(writes), 1)

    def test_rejected_commit_reports_uncertain_change(self):
        result, writes = self.run_module([self.state("Null", "None")],
                                         commit_response={"isError": True})
        self.assertIsInstance(result, Failed)
        self.assertTrue(result.result["changed"])
        self.assertIn("may have changed", result.result["msg"])
        self.assertEqual(len(writes), 1)

    def test_interrupted_commit_reports_uncertain_change_without_retry(self):
        result, writes = self.run_module([self.state("Null", "None")],
                                         commit_error=URLError("connection lost"))
        self.assertIsInstance(result, Failed)
        self.assertTrue(result.result["changed"])
        self.assertIn("may have changed", result.result["msg"])
        self.assertEqual(len(writes), 1)

    def test_failed_project_is_not_recommitted(self):
        result, writes = self.run_module([self.state("Failure", "Unhealthy")])
        self.assertIsInstance(result, Failed)
        self.assertFalse(result.result["changed"])
        self.assertEqual(writes, [])


if __name__ == "__main__":
    unittest.main()
