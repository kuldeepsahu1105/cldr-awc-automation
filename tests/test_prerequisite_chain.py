import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PrerequisiteChainTest(unittest.TestCase):
    def test_ccf_install_blocks_unverified_ingress_before_other_steps(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "install-ccf-and-awc-from-prerequisites.yml").write_text(
                (ROOT / "playbooks/install-ccf-and-awc-from-prerequisites.yml").read_text())
            output = path / "calls"
            for name, label in (("check-ccf-installer-prerequisites.yml", "preflight"),
                                ("run-ccf-installer.yml", "ccf"), ("deploy-ccf-cluster-and-install-awc-app.yml", "awc")):
                check = ("    - ansible.builtin.assert:\n        that: [ccf_operation == 'apply']\n"
                         if label == "ccf" else "")
                (path / name).write_text(
                    "- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n"
                    + check +
                    "    - ansible.builtin.lineinfile:\n"
                    f"        path: '{output}'\n        create: true\n        line: '{label}'\n")
            command = ["ansible-playbook", "-i", "localhost,", str(path / "install-ccf-and-awc-from-prerequisites.yml")]
            env = {**os.environ, "ANSIBLE_LOCAL_TEMP": str(path / "ansible-tmp")}

            def run(*options):
                return subprocess.run(command + list(options), cwd=ROOT, env=env, text=True, capture_output=True)

            default = run()
            self.assertEqual(default.returncode, 0, default.stdout + default.stderr)
            self.assertEqual(output.read_text().splitlines(), ["awc"])
            output.unlink()

            rejected = run("-e", "awc_install_ccf=true")
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse(output.exists())

            invalid = run("-e", "awc_install_ccf=unexpected")
            self.assertNotEqual(invalid.returncode, 0)
            self.assertFalse(output.exists())

            accepted = run("-e", "awc_install_ccf=true", "-e", "awc_ccf_apply_approved=true")
            self.assertNotEqual(accepted.returncode, 0)
            self.assertIn("security-group ingress cannot be", accepted.stdout)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
