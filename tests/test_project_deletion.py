import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
import urllib.parse
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class ProjectDeletionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        basic = types.ModuleType("ansible.module_utils.basic")
        basic.AnsibleModule = None
        urls = types.ModuleType("ansible.module_utils.urls")
        urls.open_url = None
        modules = {"ansible": types.ModuleType("ansible"),
                   "ansible.module_utils": types.ModuleType("ansible.module_utils"),
                   "ansible.module_utils.basic": basic, "ansible.module_utils.urls": urls}
        path = ROOT / "collections/ansible_collections/cldr/automation/plugins/modules/ccf_project.py"
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location("ccf_project_delete_test", path)
            cls.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.module)

    def setUp(self):
        self.projects = [{"id": 42, "name": "team-awc", "organizationId": 7}]
        self.details = {"id": 42, "name": "team-awc", "organizationId": 7, "status": "Ready"}
        self.servers = []
        self.writes = []
        self.post_response = {}
        self.fail_post = False

    def run_module(self, **overrides):
        test = self

        class Exit(Exception):
            def __init__(self, value):
                self.value = value

        class Failure(Exit):
            pass

        class FakeModule:
            params = dict({"api_url": "https://ccf.example.test", "action": "delete", "organization_id": 7,
                           "name": "team-awc", "project_id": 42, "access_key": "key", "secret_key": "secret",
                           "token": None, "ca_path": None}, **overrides)

            def fail_json(self, **value):
                raise Failure(value)

            def exit_json(self, **value):
                raise Exit(value)

        class Response:
            def __init__(self, value):
                self.value = value

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def getcode(self):
                return 200

            def read(self, _):
                return json.dumps(self.value).encode()

        def request(url, data=None, method=None, **_):
            path = urllib.parse.urlsplit(url).path
            if path == "/api/v1/projects" and method == "GET":
                return Response({"data": test.projects, "totalCount": len(test.projects),
                                 "offset": 0, "hasMore": False})
            if path == "/api/v1/servers/42" and method == "GET":
                return Response({"data": test.servers, "project": test.details})
            if path == "/api/v1/projects/delete" and method == "POST":
                test.writes.append(json.loads(data))
                if test.fail_post:
                    raise OSError("connection lost")
                return Response(test.post_response)
            raise AssertionError((method, path))

        with patch.object(self.module, "AnsibleModule", return_value=FakeModule()), \
             patch.object(self.module, "open_url", side_effect=request):
            try:
                self.module.main()
            except Failure as error:
                return False, error.value
            except Exit as result:
                return True, result.value
        self.fail("module did not exit")

    def test_request_nonforced_deletion_and_absent_noop(self):
        ok, result = self.run_module()
        self.assertTrue(ok, result)
        self.assertTrue(result["changed"])
        self.assertTrue(result["deletion_requested"])
        self.assertEqual(self.writes, [{"projectId": 42, "isForceDelete": False}])
        self.projects.clear()
        ok, result = self.run_module()
        self.assertTrue(ok, result)
        self.assertFalse(result["changed"])
        self.assertFalse(result["deletion_requested"])
        self.assertEqual(len(self.writes), 1)

    def test_reject_ambiguous_or_mismatched_target(self):
        for projects in (
            [{"id": 42, "name": "other", "organizationId": 7}],
            [{"id": 42, "name": "team-awc", "organizationId": 8}],
            [{"id": 43, "name": "team-awc", "organizationId": 7}],
            [{"id": 42, "name": "team-awc", "organizationId": 7},
             {"id": 43, "name": "team-awc", "organizationId": 7}],
        ):
            with self.subTest(projects=projects):
                self.projects = projects
                ok, result = self.run_module()
                self.assertFalse(ok, result)
                self.assertIn("uniquely identify", result["msg"])
                self.assertEqual(self.writes, [])

    def test_reject_servers_unready_and_invalid_details(self):
        for servers, details in (
            ([{"id": 1}], self.details),
            (None, self.details),
            ([], dict(self.details, status="Updating")),
            ([], dict(self.details, status=None)),
            ([], dict(self.details, id=43)),
            ([], dict(self.details, organizationId=8)),
        ):
            with self.subTest(servers=servers, details=details):
                self.servers, self.details = servers, details
                ok, result = self.run_module()
                self.assertFalse(ok, result)
                self.assertEqual(self.writes, [])

    def test_invalid_id_and_uncertain_write_are_errors(self):
        for invalid in (0, -1, 2147483648):
            ok, result = self.run_module(project_id=invalid)
            self.assertFalse(ok, result)
            self.assertEqual(self.writes, [])
        self.fail_post = True
        ok, result = self.run_module()
        self.assertFalse(ok, result)
        self.assertTrue(result["changed"])
        self.assertIn("may have changed", result["msg"])

    def test_api_rejection_is_not_reported_as_success(self):
        self.post_response = {"isError": True}
        ok, result = self.run_module()
        self.assertFalse(ok, result)
        self.assertTrue(result["changed"])


if __name__ == "__main__":
    unittest.main()
