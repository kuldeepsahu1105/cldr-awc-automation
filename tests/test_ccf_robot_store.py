import importlib.util
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch
import sys


MODULE = (Path(__file__).resolve().parents[1] /
          "collections/ansible_collections/cldr/automation/plugins/modules/ccf_robot_store.py")
modules = {name: types.ModuleType(name) for name in (
    "ansible", "ansible.module_utils", "ansible.module_utils.basic"
)}
modules["ansible.module_utils.basic"].AnsibleModule = object
with patch.dict(sys.modules, modules):
    spec = importlib.util.spec_from_file_location("ccf_robot_store", MODULE)
    store = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(store)


class Result(Exception):
    def __init__(self, value):
        self.value = value


class FakeModule:
    def __init__(self, params):
        self.params = params

    def fail_json(self, **kwargs):
        raise Result(dict(failed=True, **kwargs))

    def exit_json(self, **kwargs):
        raise Result(dict(failed=False, **kwargs))


class RobotStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.directory.chmod(0o700)
        self.target = {"directory": str(self.directory), "name": "team-robot",
                       "organization_id": 7, "domain_id": 2, "api_url": "https://one.example",
                       "credentials": None, "operation": "inspect"}

    def run_store(self, operation, **options):
        params = dict(self.target, operation=operation, **options)
        with patch.object(store, "AnsibleModule", side_effect=lambda **_: FakeModule(params)):
            try:
                store.main()
            except Result as result:
                return result.value
        self.fail("Module did not return")

    def credentials(self, **changes):
        value = {"name": self.target["name"], "api_url": self.target["api_url"],
                 "domain_id": self.target["domain_id"], "organization_id": self.target["organization_id"],
                 "accessKey": "access-one", "secretKey": "secret-one"}
        value.update(changes)
        return value

    def test_isolates_targets_and_preserves_reservations(self):
        first = self.run_store("inspect")
        self.assertFalse(first["exists"])
        self.assertFalse(self.run_store("reserve")["failed"])
        self.assertTrue(self.run_store("inspect")["pending"])
        second = {"api_url": "https://two.example", "domain_id": 2}
        self.assertFalse(self.run_store("inspect", **second)["pending"])
        self.assertFalse(self.run_store("reserve", **second)["failed"])
        self.assertFalse(self.run_store("save", credentials=self.credentials())["failed"])
        self.assertFalse(self.run_store("release")["failed"])
        credentials_two = self.credentials(api_url=second["api_url"], secretKey="secret-two")
        self.assertFalse(self.run_store("save", credentials=credentials_two, **second)["failed"])
        self.assertFalse(self.run_store("release", **second)["failed"])
        one = self.run_store("inspect")
        two = self.run_store("inspect", **second)
        self.assertTrue(one["target_verified"])
        self.assertTrue(two["target_verified"])
        self.assertNotEqual(one["path"], two["path"])
        self.assertEqual(one["credentials"]["secretKey"], "secret-one")
        self.assertEqual(two["credentials"]["secretKey"], "secret-two")
        self.assertEqual(os.stat(one["path"]).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(two["path"]).st_mode & 0o777, 0o600)
        self.assertTrue(self.run_store("reserve")["failed"])
        self.assertEqual(self.run_store("inspect", api_url="https://ONE.example:443/")["path"], one["path"])
        self.assertNotEqual(self.run_store("inspect", domain_id=3)["path"], one["path"])

    def test_legacy_reuse_requires_matching_identity_and_private_files(self):
        legacy = self.directory / "team-robot-org-7.json"
        legacy.write_text(json.dumps(self.credentials()))
        legacy.chmod(0o600)
        found = self.run_store("inspect")
        self.assertTrue(found["legacy"])
        self.assertTrue(found["target_verified"])
        self.assertEqual(found["path"], str(legacy))
        self.assertTrue(self.run_store("reserve")["failed"])
        other = self.run_store("inspect", api_url="https://two.example")
        self.assertFalse(other["exists"])
        self.assertFalse(other["legacy"])
        self.assertFalse(other["target_verified"])
        self.assertFalse(self.run_store("reserve", api_url="https://two.example")["failed"])
        self.assertEqual(json.loads(legacy.read_text())["secretKey"], "secret-one")
        legacy.chmod(0o644)
        self.assertTrue(self.run_store("inspect")["failed"])

    def test_pending_legacy_and_symlinks_fail_closed(self):
        pending = self.directory / "team-robot-org-7.json.pending"
        pending.write_text("pending")
        pending.chmod(0o600)
        self.assertTrue(self.run_store("inspect")["failed"])
        pending.unlink()
        target = self.directory / "unrelated"
        target.write_text("preserved")
        (self.directory / "team-robot-org-7.json").symlink_to(target)
        self.assertTrue(self.run_store("inspect")["failed"])
        self.assertEqual(target.read_text(), "preserved")

    def test_save_rejects_mismatched_target(self):
        self.assertFalse(self.run_store("reserve")["failed"])
        self.assertTrue(self.run_store("save", credentials=self.credentials(domain_id=3))["failed"])
        self.assertTrue(self.run_store("inspect")["pending"])

    def test_refuses_unsafe_store_directory(self):
        self.directory.chmod(0o755)
        self.assertTrue(self.run_store("inspect")["failed"])
        self.directory.chmod(0o700)


if __name__ == "__main__":
    unittest.main()
