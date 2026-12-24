import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

import yaml

from test_aws_ccf_bootstrap import fixture


ROOT = Path(__file__).resolve().parents[1]
RENDER = ROOT / "scripts/prepare-aws-ccf-bootstrap.py"
STAGE = ROOT / "scripts/stage-aws-ccf-inputs.py"


class AwsCcfInputStagingTest(unittest.TestCase):
    def setup_files(self, path, ingress=False):
        environment, outputs = fixture()
        if ingress:
            del environment["ccf_bootstrap"]["env"]["INFRA_KUBERNETES_ACCESS_HOSTS"]
        outputs["iam_user_name"] = {"value": "demo-csk-ccf-awc-restricted"}
        source = path / "shared.yml"
        source.write_text(yaml.safe_dump(environment))
        source.chmod(0o600)
        config = path / "demo"
        config.mkdir(mode=0o700)
        outputs_json = json.dumps(outputs)
        common = ["--environment", str(source), "--verified-aws-vpc-id", "vpc-abc",
                  "--confirm-aws-state-identity"]
        if ingress:
            ingress_file = path / "awc.env"
            ingress_file.write_text('INFRA_KUBERNETES_ACCESS_HOSTS="192.0.2.0/24"\n')
            ingress_file.chmod(0o600)
            common.extend(["--ingress-env-file", str(ingress_file)])
        rendered = subprocess.run(["python3", str(RENDER), *common, "--destination", str(config / "bootstrap.env")],
                                  input=outputs_json, text=True, capture_output=True)
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        iam = path / "iam.csv"
        iam.write_text("User Name,Access key ID,Secret access key\n"
                       "demo-csk-ccf-awc-restricted,AKIATEST,secretABC123\n")
        iam.chmod(0o600)
        key = path / "ssh-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        license_file = path / "license"
        license_file.write_bytes(b"private-license-content")
        license_file.chmod(0o600)
        digest = hashlib.sha256(license_file.read_bytes()).hexdigest()
        command = ["python3", str(STAGE), *common, "--environment-id", "demo", "--config-dir", str(config),
                   "--iam-csv", str(iam), "--ssh-private-key", str(key), "--ssh-public-key", str(key) + ".pub",
                   "--license-file", str(license_file), "--license-sha256", digest]
        return command, outputs_json, config

    def run_staging(self, command, outputs):
        return subprocess.run(command, input=outputs, text=True, capture_output=True)

    def test_stages_idempotently_without_leaking_or_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            command, outputs, config = self.setup_files(Path(directory).resolve())
            result = self.run_staging(command, outputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            paths = [".ccf-environment.json", "license.txt", "infra/cloud-credentials.env",
                     "infra/ssh/id", "infra/ssh/id.pub"]
            for name in paths:
                self.assertEqual(stat.S_IMODE((config / name).stat().st_mode), 0o600)
            self.assertNotIn("secretABC123", result.stdout + result.stderr)
            self.assertNotIn("private-license-content", result.stdout + result.stderr)
            repeated = self.run_staging(command, outputs)
            self.assertEqual(repeated.returncode, 0, repeated.stderr)
            credentials = config / "infra/cloud-credentials.env"
            credentials.write_text("existing different credentials")
            conflict = self.run_staging(command, outputs)
            self.assertNotEqual(conflict.returncode, 0)
            self.assertEqual(credentials.read_text(), "existing different credentials")

    def test_staging_uses_same_ingress_environment_as_renderer(self):
        with tempfile.TemporaryDirectory() as directory:
            command, outputs, config = self.setup_files(Path(directory).resolve(), ingress=True)
            result = self.run_staging(command, outputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('INFRA_KUBERNETES_ACCESS_HOSTS="192.0.2.0/24"',
                          (config / "bootstrap.env").read_text())

    def test_identity_conflicts_and_unapproved_inputs_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            command, outputs, config = self.setup_files(Path(directory).resolve())
            bad = command.copy()
            bad[bad.index("--environment-id") + 1] = "another"
            result = self.run_staging(bad, outputs)
            self.assertNotEqual(result.returncode, 0)
            bad = [value for value in command if value != "--confirm-aws-state-identity"]
            self.assertNotEqual(self.run_staging(bad, outputs).returncode, 0)
            wrong = json.loads(outputs)
            wrong["iam_user_name"]["value"] = "another-user"
            self.assertNotEqual(self.run_staging(command, json.dumps(wrong)).returncode, 0)
            self.assertFalse((config / "infra").exists())
            self.assertFalse((config / ".ccf-environment.json").exists())

    def test_existing_unbound_files_and_symlink_directories_are_not_adopted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve()
            command, outputs, config = self.setup_files(path)
            (config / "license.txt").write_bytes(b"private-license-content")
            (config / "license.txt").chmod(0o600)
            self.assertNotEqual(self.run_staging(command, outputs).returncode, 0)
            self.assertFalse((config / ".ccf-environment.json").exists())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve()
            command, outputs, config = self.setup_files(path)
            external = path / "external"
            external.mkdir(mode=0o700)
            (config / "infra").symlink_to(external, target_is_directory=True)
            self.assertNotEqual(self.run_staging(command, outputs).returncode, 0)
            self.assertFalse(any(external.iterdir()))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve()
            command, outputs, config = self.setup_files(path)
            (config / "terraform.tfstate").write_text("existing state")
            self.assertNotEqual(self.run_staging(command, outputs).returncode, 0)
            self.assertEqual((config / "terraform.tfstate").read_text(), "existing state")

    def test_same_directory_cannot_be_rebound_to_another_account(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve()
            command, outputs, config = self.setup_files(path)
            first = self.run_staging(command, outputs)
            self.assertEqual(first.returncode, 0, first.stderr)
            original = (config / ".ccf-environment.json").read_bytes()
            source = path / "shared.yml"
            environment = yaml.safe_load(source.read_text())
            environment["prerequisites"]["account_id"] = "999999999999"
            source.write_text(yaml.safe_dump(environment))
            second = self.run_staging(command, outputs)
            self.assertNotEqual(second.returncode, 0)
            self.assertEqual((config / ".ccf-environment.json").read_bytes(), original)

    def test_rejects_mismatched_license_and_ssh_key(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve()
            command, outputs, config = self.setup_files(path)
            bad = command.copy()
            bad[bad.index("--license-sha256") + 1] = "0" * 64
            self.assertNotEqual(self.run_staging(bad, outputs).returncode, 0)
            unrelated = path / "other"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(unrelated)], check=True)
            bad = command.copy()
            bad[bad.index("--ssh-public-key") + 1] = str(unrelated) + ".pub"
            self.assertNotEqual(self.run_staging(bad, outputs).returncode, 0)
            self.assertFalse((config / "infra").exists())

    def test_distinct_environments_use_distinct_private_locations(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve()
            command, outputs, first = self.setup_files(path)
            self.assertEqual(self.run_staging(command, outputs).returncode, 0)
            second = path / "demo-two"
            second.mkdir(mode=0o700)
            rendered = subprocess.run(
                ["python3", str(RENDER), "--environment", str(path / "shared.yml"),
                 "--verified-aws-vpc-id", "vpc-abc", "--confirm-aws-state-identity",
                 "--destination", str(second / "bootstrap.env")], input=outputs, text=True, capture_output=True)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            other_command = command.copy()
            other_command[other_command.index("--config-dir") + 1] = str(second)
            other_command[other_command.index("--environment-id") + 1] = "demo-two"
            result = self.run_staging(other_command, outputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotEqual((first / ".ccf-environment.json").read_bytes(),
                                (second / ".ccf-environment.json").read_bytes())
            (second / "infra/cloud-credentials.env").write_text("different")
            self.assertIn("secretABC123", (first / "infra/cloud-credentials.env").read_text())


if __name__ == "__main__":
    unittest.main()
