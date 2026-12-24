import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DeploymentManifestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(os.path.realpath(self.tmp.name))
        self.env = dict(os.environ, CLDR_MANIFEST_HOME=str(self.home),
                        ANSIBLE_LOCAL_TEMP=str(self.home / "ansible-tmp"))
        self.args = {"origin": "https://CCF.EXAMPLE:443/", "scope": "organization:12",
                     "environment": "project:34"}

    def tearDown(self):
        self.tmp.cleanup()

    def run_module(self, args, check=False):
        cmd = ["ansible", "localhost", "-i", "localhost,", "-c", "local", "-m",
               "cldr.automation.deployment_manifest", "-a", json.dumps(args)]
        if check:
            cmd.append("--check")
        result = subprocess.run(cmd, cwd=ROOT, env=self.env, text=True, capture_output=True)
        return result, json.loads(result.stdout.rsplit("=> ", 1)[-1])

    def test_scoped_merge_idempotence_and_check_mode(self):
        check, predicted = self.run_module(self.args, check=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertTrue(predicted["changed"])
        self.assertFalse((self.home / ".cldr-awc-automation").exists())
        first, data = self.run_module({**self.args, "files": {"ssh_private_key": "/tmp/key file"},
                                       "credential_files": {"robot": "/tmp/robot.json"}})
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        path = Path(data["path"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        update, changed = self.run_module({**self.args, "origin": "https://ccf.example",
                                           "urls": {"awc_console": "https://awc.example"}})
        self.assertEqual(update.returncode, 0, update.stdout + update.stderr)
        self.assertEqual(changed["path"], str(path))
        content = json.loads(path.read_text())
        self.assertEqual(content["files"]["ssh_private_key"], "/tmp/key file")
        self.assertEqual(content["credential_files"]["robot"], "/tmp/robot.json")
        self.assertEqual(content["urls"]["awc_console"], "https://awc.example")
        same, unchanged = self.run_module({**self.args, "urls": {"awc_console": "https://awc.example"}})
        self.assertEqual(same.returncode, 0, same.stdout + same.stderr)
        self.assertFalse(unchanged["changed"])
        preview, planned = self.run_module({**self.args, "urls": {"awc_console": "https://other.example"}}, check=True)
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertTrue(planned["changed"])
        self.assertEqual(json.loads(path.read_text()), content)
        other, other_data = self.run_module({**self.args, "environment": "project:35"})
        self.assertEqual(other.returncode, 0, other.stdout + other.stderr)
        self.assertNotEqual(data["path"], other_data["path"])
        self.assertEqual(json.loads(path.read_text()), content)

    def test_refuses_unsafe_or_secret_shaped_inputs_and_files(self):
        for update in ({"urls": {"awc": "https://user:private-password@example.com"}},
                       {"urls": {"awc": "https://example.com/?token=private-password"}},
                       {"credential_files": {"password": "private-password"}},
                       {"files": {"ssh": "/tmp/../other"}}):
            result, _ = self.run_module({**self.args, **update})
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("private-password", result.stdout + result.stderr)
        first, data = self.run_module(self.args)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        path = Path(data["path"])
        path.unlink()
        outside = self.home / "outside"
        outside.write_text("unchanged")
        path.symlink_to(outside)
        result, _ = self.run_module(self.args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(outside.read_text(), "unchanged")
        path.unlink()
        outside.chmod(0o600)
        os.link(outside, path)
        result, _ = self.run_module(self.args)
        self.assertNotEqual(result.returncode, 0)
        path.unlink()
        path.write_text('{"version":1}')
        path.chmod(0o600)
        result, _ = self.run_module(self.args)
        self.assertNotEqual(result.returncode, 0)

    def test_concurrent_updates_preserve_each_entry(self):
        def update(number):
            return self.run_module({**self.args, "urls": {f"service_{number}": f"https://service{number}.example"}})
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(update, range(4)))
        for result, _ in results:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        content = json.loads(Path(results[0][1]["path"]).read_text())
        self.assertEqual(len(content["urls"]), 4)

    def test_merge_limit_does_not_corrupt_prior_manifest(self):
        first, data = self.run_module({**self.args, "urls": {
            f"service_{i}": f"https://service{i}.example" for i in range(60)}})
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        path = Path(data["path"])
        before = path.read_bytes()
        second, _ = self.run_module({**self.args, "urls": {
            f"service_{i}": f"https://service{i}.example" for i in range(60, 110)}})
        self.assertNotEqual(second.returncode, 0)
        self.assertEqual(path.read_bytes(), before)

    def test_shared_provision_records_observed_paths(self):
        variables = {"ccf_settings": {"api_url": "https://ccf.example", "ssh_public_key": "",
                                      "ssh_public_key_file": ""},
                     "ccf_organization_id": 12, "shared_project": {"project": {"id": 34}},
                     "shared_project_name": "team-shared", "shared_inventory_path": str(self.home / "inventory.yml"),
                     "ccf_ssh_private_key_path": str(self.home / "id_ed25519")}
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "playbooks/provision-shared-services.yml",
             "--start-at-task", "Record shared project connection details", "-e", json.dumps(variables)],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        manifests = list((self.home / ".cldr-awc-automation" / "manifests").glob("*.json"))
        self.assertEqual(len(manifests), 1)
        content = json.loads(manifests[0].read_text())
        self.assertEqual(content["files"]["ssh_private_key"], variables["ccf_ssh_private_key_path"])
        self.assertEqual(content["files"]["shared_inventory"], variables["shared_inventory_path"])
        self.assertEqual(content["urls"]["ccf_console"], "https://ccf.example")

    def test_default_shared_inventory_is_target_scoped_and_uses_generated_key(self):
        inventory_dir = self.home / ".local/share/cldr-awc-automation/inventory"
        inventory_dir.mkdir(parents=True)
        variables = {
            "ccf_settings": {"api_url": "https://ccf.example", "ssh_public_key": "",
                             "ssh_public_key_file": "", "ssh_key_dir": str(self.home)},
            "ccf_organization_id": 12, "shared_project": {"project": {"id": 34}},
            "shared_project_name": "team-shared", "ccf_ssh_private_key_path": str(self.home / "scoped/id_ed25519"),
            "shared_ssh_user": "ubuntu", "shared_vm_results": {"results": [
                {"vm": {"name": "idp", "ip_address": "10.0.0.5"}, "item": {"groups": ["idp_grp"]}}]},
        }
        env = dict(self.env, HOME=str(self.home))
        def execute():
            return subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "playbooks/provision-shared-services.yml",
                 "--start-at-task", "Save shared VM inventory", "-e", json.dumps(variables)],
                cwd=ROOT, env=env, text=True, capture_output=True,
            )
        first = execute()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_inventory = next(inventory_dir.glob("*.yml"))
        content = first_inventory.read_text()
        self.assertIn(variables["ccf_ssh_private_key_path"], content)
        variables["ccf_organization_id"] = 13
        second = execute()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(len(list(inventory_dir.glob("*.yml"))), 2)
        self.assertEqual(first_inventory.read_text(), content)

    def test_explicit_inventory_reuses_same_target_and_refuses_collisions(self):
        variables = {
            "ccf_settings": {"api_url": "https://ccf.example", "ssh_public_key": "external",
                             "ssh_public_key_file": "", "ssh_key_dir": str(self.home)},
            "ccf_organization_id": 12, "shared_project": {"project": {"id": 34}},
            "shared_project_name": "team-shared", "shared_inventory_path": str(self.home / "shared.yml"),
            "shared_ssh_user": "ubuntu", "shared_vm_results": {"results": [
                {"vm": {"name": "idp", "ip_address": "10.0.0.5"}, "item": {"groups": ["idp_grp"]}}]},
        }
        def execute():
            return subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "playbooks/provision-shared-services.yml",
                 "--start-at-task", "Save shared VM inventory", "-e", json.dumps(variables)],
                cwd=ROOT, env=self.env, text=True, capture_output=True,
            )
        inventory = Path(variables["shared_inventory_path"])
        inventory.write_text("legacy inventory\n")
        inventory.chmod(0o600)
        legacy = execute()
        self.assertNotEqual(legacy.returncode, 0)
        self.assertEqual(inventory.read_text(), "legacy inventory\n")
        inventory.unlink()
        initial = execute()
        self.assertEqual(initial.returncode, 0, initial.stdout + initial.stderr)
        repeat = execute()
        self.assertEqual(repeat.returncode, 0, repeat.stdout + repeat.stderr)
        before = inventory.read_bytes()
        variables["ccf_organization_id"] = 13
        conflict = execute()
        self.assertNotEqual(conflict.returncode, 0)
        self.assertEqual(inventory.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
