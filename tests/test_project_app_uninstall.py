import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit


MODULE_PATH = (Path(__file__).resolve().parents[1] / "collections/ansible_collections/"
               "cldr/automation/plugins/modules/ccf_project_app.py")


class Exit(Exception):
    def __init__(self, result):
        self.result = result


class Response:
    def __init__(self, data, status=200):
        self.data = json.dumps(data).encode()
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def getcode(self):
        return self.status

    def read(self, _size):
        return self.data


class UninstallTest(unittest.TestCase):
    def setUp(self):
        self.params = {
            "api_url": "https://ccf.example.com", "organization_id": 7, "project_id": 42,
            "action": "uninstall", "project_app_id": 88, "name": "anywhere-cloud",
            "namespace": "awc-core", "catalog_app_id": 19, "auto_sync": None,
            "extra_values": None, "timeout": None, "access_key": None, "secret_key": None,
            "token": "token", "ca_path": None, "uninstall_retries": 5, "uninstall_delay": None,
        }
        self.app = {"id": 88, "name": "anywhere-cloud", "namespace": "awc-core",
                    "projectId": 42, "catalogAppId": 19, "autoSync": False,
                    "status": "Ready", "version": None}
        self.inventory = [[self.app]]
        self.writes = []
        self.reply = {"isJobSkipped": False}
        self.after_write = []
        self.read_error = None
        self.reads = 0
        self.sleeps = []

    def run_module(self):
        test = self

        class FakeModule:
            def __init__(self, **_kwargs):
                self.params = test.params

            def exit_json(self, **kwargs):
                raise Exit(kwargs)

            def fail_json(self, **kwargs):
                raise Exit({"failed": True, **kwargs})

        def open_url(url, **kwargs):
            parsed = urlsplit(url)
            if kwargs["method"] == "POST":
                self.writes.append((parsed.path, kwargs["data"]))
                if isinstance(self.reply, Exception):
                    raise self.reply
                self.inventory = self.after_write
                return Response(self.reply)
            if self.read_error:
                raise self.read_error
            self.reads += 1
            query = parse_qs(parsed.query)
            assert parsed.path == "/api/v1/projectapp/list"
            assert query["OrganizationId"] == ["7"] and query["ProjectId"] == ["42"]
            offset = int(query["Offset"][0])
            pages = self.inventory or [[]]
            data = pages[offset:offset + 1] if pages != [[]] else []
            # Each item is a page, allowing pagination and malformed inventories to be tested.
            batch = data[0] if data else []
            total = sum(len(page) for page in pages)
            return Response({"data": batch, "offset": offset, "limit": 1, "totalCount": total,
                             "hasMore": offset + len(batch) < total,
                             "nextOffset": offset + len(batch) if offset + len(batch) < total else None})

        basic = types.ModuleType("ansible.module_utils.basic")
        basic.AnsibleModule = FakeModule
        urls = types.ModuleType("ansible.module_utils.urls")
        urls.open_url = open_url
        spec = importlib.util.spec_from_file_location("project_app_under_test", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"ansible": types.ModuleType("ansible"),
                                     "ansible.module_utils": types.ModuleType("ansible.module_utils"),
                                     "ansible.module_utils.basic": basic,
                                     "ansible.module_utils.urls": urls}):
            spec.loader.exec_module(module)
            with patch.object(module.time, "sleep", side_effect=self.sleeps.append):
                with self.assertRaises(Exit) as result:
                    module.main()
        return result.exception.result

    def test_exact_uninstall_and_absent_are_idempotent(self):
        result = self.run_module()
        self.assertEqual(result, {"changed": True, "uninstalled": True})
        self.assertEqual(self.writes, [("/api/v1/projectapp/uninstall/88", None)])
        self.assertEqual(self.run_module(), {"changed": False, "uninstalled": True})
        self.assertEqual(len(self.writes), 1)

    def test_wrong_identity_or_ambiguous_names_never_write(self):
        variants = [
            [[{**self.app, "id": 89}]],
            [[{**self.app, "namespace": "other"}]],
            [[{**self.app, "catalogAppId": 20}]],
            [[self.app], [{**self.app, "id": 89}]],
            [[{**self.app, "name": "different"}]],
        ]
        for inventory in variants:
            with self.subTest(inventory=inventory):
                self.inventory = inventory
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertFalse(result["changed"])
                self.assertEqual(self.writes, [])

    def test_uninstalling_does_not_resubmit_or_claim_absence(self):
        self.inventory = [[{**self.app, "status": "Uninstalling"}]]
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertFalse(result["changed"])
        self.assertIn("not yet verified absent", result["msg"])
        self.assertEqual(self.writes, [])

    def test_accepted_but_remaining_or_replaced_fails_changed(self):
        for next_app in (self.app, {**self.app, "id": 89}):
            with self.subTest(next_app=next_app):
                self.inventory = [[self.app]]
                self.after_write = [[next_app]]
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertTrue(result["changed"])
                self.assertIn("inspect", result["msg"])

    def test_uncertain_write_and_invalid_response_fail_changed_without_retry(self):
        for reply in (URLError("lost"), {}, {"isJobSkipped": "false"}):
            with self.subTest(reply=reply):
                self.inventory = [[self.app]]
                self.writes = []
                self.reply = reply
                result = self.run_module()
                self.assertTrue(result["failed"])
                self.assertTrue(result["changed"])
                self.assertEqual(len(self.writes), 1)

    def test_skipped_job_does_not_count_as_verified_removal(self):
        self.reply = {"isJobSkipped": True}
        self.after_write = [[self.app]]
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("not yet verified absent", result["msg"])
        self.assertEqual(len(self.writes), 1)

    def test_invalid_project_app_id_fails_before_inventory(self):
        for value in (0, -1, 2147483648):
            with self.subTest(value=value):
                self.params["project_app_id"] = value
                self.assertTrue(self.run_module()["failed"])
                self.assertEqual(self.writes, [])

    def test_denied_write_and_incomplete_inventory_fail_safely(self):
        self.reply = HTTPError("https://ccf.example.com", 403, "denied", {}, None)
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertFalse(result["changed"])
        self.inventory = [[self.app, {**self.app, "id": 90}]]
        self.writes = []
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertEqual(self.writes, [])

    def test_other_project_is_not_deleted(self):
        self.inventory = [[{**self.app, "projectId": 43}]]
        self.assertEqual(self.run_module(), {"changed": False, "uninstalled": True})
        self.assertEqual(self.writes, [])

    def test_configurable_uninstall_polling_and_default_delays(self):
        self.after_write = [[self.app]]
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertEqual(self.reads, 6)
        self.assertEqual(self.sleeps, [0.2 * (i + 1) for i in range(4)])

        self.inventory = [[self.app]]
        self.reads, self.sleeps, self.writes = 0, [], []
        self.params.update(uninstall_retries=120, uninstall_delay=15)
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertEqual(self.reads, 121)
        self.assertEqual(self.sleeps, [15] * 119)
        self.assertEqual(len(self.writes), 1)

    def test_invalid_uninstall_polling_is_rejected_before_write(self):
        for retries, delay in ((0, 0), (1001, 0), (1, -1), (1, 3601), (1, float("nan"))):
            with self.subTest(retries=retries, delay=delay):
                self.params.update(uninstall_retries=retries, uninstall_delay=delay)
                self.assertTrue(self.run_module()["failed"])
                self.assertEqual(self.reads, 0)
                self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
