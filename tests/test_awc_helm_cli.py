import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class AwcHelmCliTest(unittest.TestCase):
    def test_helm_install_uses_vars_without_environment_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            variables = path / "helm-private.yml"
            variables.write_text("awc_install_mode: nightly\nregistry_password: protected-value\n")
            variables.chmod(0o600)
            capture = path / "invocation.json"
            bin_dir = path / "bin"
            bin_dir.mkdir()
            ansible = bin_dir / "ansible-playbook"
            ansible.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "with open(os.environ['CAPTURE'], 'w') as stream:\n"
                "    json.dump({'args': sys.argv[1:], 'env_file': os.environ.get('AWC_ENV_FILE')}, stream)\n"
            )
            ansible.chmod(0o755)
            env = dict(os.environ)
            env.pop("AWC_ENV_FILE", None)
            env["PATH"] = str(bin_dir) + os.pathsep + env["PATH"]
            env["CAPTURE"] = str(capture)
            result = subprocess.run(
                ["./awc", "helm", "install", "--vars", str(variables)],
                cwd=ROOT, env=env, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            invocation = json.loads(capture.read_text())
            self.assertEqual(invocation["env_file"], None)
            self.assertEqual(
                invocation["args"],
                [
                    "-i", str(ROOT / "inventory/hosts.yml"),
                    str(ROOT / "playbooks/install-awc-app-with-helm.yml"),
                    "-e", "@" + str(variables),
                ],
            )
            self.assertEqual(variables.read_text().splitlines()[0], "awc_install_mode: nightly")
            alias_result = subprocess.run(
                ["./awc", "install", "--vars", str(variables)],
                cwd=ROOT, env=env, text=True, capture_output=True,
            )
            self.assertEqual(alias_result.returncode, 0, alias_result.stdout + alias_result.stderr)
            self.assertEqual(json.loads(capture.read_text()), invocation)

    def test_helm_install_requires_a_vars_file_not_awc_env(self):
        env = dict(os.environ)
        env.pop("AWC_ENV_FILE", None)
        result = subprocess.run(
            ["./awc", "helm", "install"], cwd=ROOT, env=env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("requires --vars FILE", result.stderr)

    def test_provision_passes_explicit_method_and_private_vars_without_awc_env(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            variables = path / "provision-private.yml"
            variables.write_text("awc_deployment_method: catalog\nprivate_secret: not-for-logs\n")
            variables.chmod(0o600)
            capture = path / "invocation.json"
            bin_dir = path / "bin"
            bin_dir.mkdir()
            ansible = bin_dir / "ansible-playbook"
            ansible.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "with open(os.environ['CAPTURE'], 'w') as stream:\n"
                "    json.dump({'args': sys.argv[1:], 'env_file': os.environ.get('AWC_ENV_FILE')}, stream)\n"
            )
            ansible.chmod(0o755)
            env = dict(os.environ)
            env.pop("AWC_ENV_FILE", None)
            env["PATH"] = str(bin_dir) + os.pathsep + env["PATH"]
            env["CAPTURE"] = str(capture)
            result = subprocess.run(
                ["./awc", "provision", "--method", "helm", "--vars", str(variables)],
                cwd=ROOT, env=env, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            invocation = json.loads(capture.read_text())
            self.assertEqual(invocation["env_file"], None)
            self.assertEqual(
                invocation["args"],
                [
                    "-i", str(ROOT / "inventory/hosts.yml"),
                    str(ROOT / "playbooks/deploy-ccf-cluster-and-install-awc-app.yml"),
                    "-e", "@" + str(variables),
                    "-e", "awc_deployment_method=helm",
                ],
            )
            self.assertNotIn("not-for-logs", result.stdout + result.stderr)
            variables.chmod(0o644)
            unsafe = subprocess.run(
                ["./awc", "provision", "--method", "helm", "--vars", str(variables)],
                cwd=ROOT, env=env, text=True, capture_output=True,
            )
            self.assertEqual(unsafe.returncode, 2)
            self.assertIn("owner-only", unsafe.stderr)
            variables.chmod(0o600)
            invalid = subprocess.run(
                ["./awc", "provision", "--method", "public", "--vars", str(variables)],
                cwd=ROOT, env=env, text=True, capture_output=True,
            )
            self.assertEqual(invalid.returncode, 2)
            self.assertIn("must be catalog or helm", invalid.stderr)


if __name__ == "__main__":
    unittest.main()
