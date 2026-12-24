import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/prepare-aws-acme-http-ingress.py"


class AwsAcmeHttpIngressTest(unittest.TestCase):
    def run_prepare(self, source, destination, enabled=False):
        command = ["python3", str(SCRIPT), "--ingress-env-file", str(source),
                   "--security-group-id", "sg-0123456789abcdef0", "--destination", str(destination)]
        if enabled:
            command.append("--enable-http-ingress")
        env = {key: value for key, value in os.environ.items()
               if key not in ("EXTERNAL_CIDRS", "BASTION_SSH_ALLOWED_CIDRS", "INFRA_KUBERNETES_ACCESS_HOSTS")}
        return subprocess.run(command, env=env, text=True, capture_output=True)

    def test_default_is_disabled_and_opt_in_uses_common_cidrs(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "awc.env"
            source.write_text('EXTERNAL_CIDRS="192.0.2.23/24,2001:db8::/32"\n')
            source.chmod(0o600)
            for enabled in (False, True):
                destination = Path(tmp) / str(enabled)
                result = self.run_prepare(source, destination, enabled)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(destination.read_text())
                self.assertEqual(data["enable_http_ingress"], enabled)
                self.assertEqual(data["external_cidrs"], ["192.0.2.0/24", "2001:db8::/32"])
                self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)

    def test_rejects_empty_or_world_open_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "awc.env"
            source.touch(mode=0o600)
            for value in ("", "0.0.0.0/0", "::/0", "invalid"):
                source.write_text('EXTERNAL_CIDRS="%s"\n' % value)
                destination = Path(tmp) / "out.json"
                result = self.run_prepare(source, destination, True)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(destination.exists())

    def test_example_defaults_to_supplied_vpn_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "awc.env"
            source.write_text((ROOT / "config/awc.env.example").read_text())
            source.chmod(0o600)
            destination = Path(tmp) / "out.json"
            result = self.run_prepare(source, destination, True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(destination.read_text())["external_cidrs"], [
                "137.83.231.109/32", "137.83.231.11/32", "208.127.31.110/32", "208.127.31.11/32"])


if __name__ == "__main__":
    unittest.main()
