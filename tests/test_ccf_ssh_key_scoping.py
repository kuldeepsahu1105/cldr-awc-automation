import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CcfSshKeyScopingTest(unittest.TestCase):
    def test_scoped_keys_are_private_stable_and_not_shared_across_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            key_root = path / "ssh"
            key_root.mkdir(mode=0o700)
            legacy = key_root / "id_ed25519"
            legacy.write_text("existing unscoped key")
            legacy.chmod(0o600)
            playbook = path / "keys.yml"
            playbook.write_text(
                "---\n- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n"
                "    - ansible.builtin.import_tasks: " +
                str(ROOT / "playbooks/tasks/ccf-prepare-ssh-key.yml") + "\n"
            )
            env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
            settings = {
                "ssh_public_key": "", "ssh_public_key_file": "", "ssh_key_dir": str(key_root),
                "api_url": "https://one.example", "prefix": "team",
                "project_name": "team-awc", "access_profile": "", "standalone_profile": "",
            }

            def run(domain=2, organization=7, success=True):
                result = subprocess.run(
                    ["ansible-playbook", "-i", "localhost,", str(playbook),
                     "-e", json.dumps({"ccf_settings": settings, "ccf_domain_id": domain,
                                       "ccf_organization_id": organization})],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=90,
                )
                if success:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0)

            run()
            keys = list(key_root.glob("*/id_ed25519"))
            self.assertEqual(len(keys), 1)
            first = keys[0]
            original = first.read_bytes()
            self.assertEqual(first.stat().st_mode & 0o777, 0o600)
            self.assertEqual(first.parent.stat().st_mode & 0o777, 0o700)
            run()
            self.assertEqual(list(key_root.glob("*/id_ed25519")), [first])
            self.assertEqual(first.read_bytes(), original)
            first.chmod(0o644)
            run(success=False)
            first.chmod(0o600)
            first.parent.chmod(0o755)
            run(success=False)
            first.parent.chmod(0o700)
            settings["api_url"] = "https://two.example"
            run()
            settings["api_url"] = "https://one.example"
            run(domain=3)
            run(organization=8)
            settings["prefix"] = "other"
            settings["project_name"] = "other-awc"
            run()
            keys = list(key_root.glob("*/id_ed25519"))
            self.assertEqual(len(keys), 5)
            self.assertEqual(len({key.read_bytes() for key in keys}), 5)
            self.assertEqual(first.read_bytes(), original)
            self.assertEqual(legacy.read_text(), "existing unscoped key")


if __name__ == "__main__":
    unittest.main()
