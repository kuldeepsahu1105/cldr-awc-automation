import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load(name):
    spec = importlib.util.spec_from_file_location("utility", ROOT / "scripts" / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SsmTransferTests(unittest.TestCase):
    def test_versioned_private_transfer_with_explicit_identity(self):
        module = load("fetch-ssm-artifacts.py")
        calls = []

        def fake_aws(region, *args, **kwargs):
            calls.append(args)
            operation = args[:2]
            if operation == ("sts", "get-caller-identity"):
                return {"Account": "123456789012"}
            if operation == ("s3api", "get-bucket-versioning"):
                return {"Status": "Enabled"}
            if operation == ("ssm", "send-command"):
                return {"Command": {"CommandId": "12345678-1234-1234-1234-123456789abc"}}
            if operation == ("s3api", "head-object"):
                return {"ContentLength": 11, "ETag": '"abcdef"', "ServerSideEncryption": "AES256",
                        "VersionId": "version-one"}
            if operation == ("s3api", "get-object"):
                Path(args[-1]).write_bytes(b"secret-data")
                return {}
            raise AssertionError(operation)

        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory, "artifacts")
            output = io.StringIO()
            with patch.object(module, "aws", side_effect=fake_aws), \
                    patch.object(module, "wait_for_command", return_value="version-one"), \
                    contextlib.redirect_stdout(output):
                module.fetch("us-west-2", "123456789012", "i-12345678", "example-bucket",
                             "staging", directory, ["cfg=/workspace/kubeconfig"], 100, "artifacts")
            self.assertEqual((dest / "cfg").read_bytes(), b"secret-data")
            self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((dest / "cfg").stat().st_mode), 0o600)
            self.assertNotIn("secret-data", output.getvalue())
            request = json.loads(next(args for args in calls if args[:2] == ("ssm", "send-command"))[-1])
            remote = request["Parameters"]["commands"][0]
            self.assertIn("staging/artifacts/", remote)
            self.assertIn("--server-side-encryption AES256", remote)
            self.assertIn("--if-none-match '*'", remote)
            self.assertIn("--expected-bucket-owner 123456789012", remote)
            self.assertIn("--query VersionId", remote)
            for args in (item for item in calls if item[:2] in (("s3api", "head-object"), ("s3api", "get-object"))):
                self.assertIn("--version-id", args)
                self.assertIn("version-one", args)
            with patch.object(module, "aws", side_effect=fake_aws), \
                    patch.object(module, "wait_for_command", return_value="version-one"), \
                    contextlib.redirect_stdout(io.StringIO()):
                module.fetch("us-west-2", "123456789012", "i-12345678", "example-bucket",
                             "staging", directory, ["cfg=/workspace/kubeconfig"], 100, "other")
                with self.assertRaises(FileExistsError):
                    module.fetch("us-west-2", "123456789012", "i-12345678", "example-bucket",
                                 "staging", directory, ["cfg=/workspace/kubeconfig"], 100, "artifacts")
            self.assertEqual((dest / "cfg").read_bytes(), b"secret-data")
            self.assertEqual((Path(directory) / "other/cfg").read_bytes(), b"secret-data")
            requests = [json.loads(args[-1]) for args in calls if args[:2] == ("ssm", "send-command")]
            self.assertEqual(len(requests), 2)
            self.assertIn("staging/other/", requests[1]["Parameters"]["commands"][0])

    def test_rejects_wrong_account_and_unversioned_bucket_before_writing(self):
        module = load("fetch-ssm-artifacts.py")
        common = ("us-west-2", "123456789012", "i-12345678", "example-bucket", "staging")
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory, "artifacts")
            with patch.object(module, "aws", return_value={"Account": "000000000000"}), self.assertRaises(ValueError):
                module.fetch(*common, directory, ["cfg=/remote/config"], 100, "artifacts")
            self.assertFalse(dest.exists())
            with patch.object(module, "aws", side_effect=[{"Account": "123456789012"}, {}]), self.assertRaises(ValueError):
                module.fetch(*common, directory, ["cfg=/remote/config"], 100, "artifacts")
            self.assertFalse(dest.exists())

    def test_acknowledgement_and_source_validation(self):
        module = load("fetch-ssm-artifacts.py")
        with self.assertRaises(ValueError):
            module.validate("us-west-2", "123456789012", "i-12345678", "example-bucket",
                            "staging", ["cfg=/x/../secret"], 100)
        script = ROOT / "scripts" / "fetch-ssm-artifacts.py"
        result = subprocess.run([sys.executable, str(script), "--region", "us-west-2", "--account",
                                 "123456789012", "--instance-id", "i-12345678", "--bucket", "example-bucket",
                                 "--prefix", "staging", "--destination", "/nonexistent/out", "--target", "demo",
                                 "--file", "cfg=/x"], capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--acknowledge-s3-staging", result.stderr)

    def test_wait_requires_a_successful_version(self):
        module = load("fetch-ssm-artifacts.py")
        with patch.object(module, "aws", return_value={"Status": "Success", "StandardOutputContent": "version-id\n"}):
            self.assertEqual(module.wait_for_command("us-west-2", "i-12345678", "command"), "version-id")
        with patch.object(module, "aws", return_value={"Status": "Success", "StandardOutputContent": "None\n"}):
            with self.assertRaises(ValueError):
                module.wait_for_command("us-west-2", "i-12345678", "command")

    def test_refuses_unmatched_object_version_before_download(self):
        module = load("fetch-ssm-artifacts.py")
        responses = [{"Account": "123456789012"}, {"Status": "Enabled"},
                     {"Command": {"CommandId": "12345678-1234-1234-1234-123456789abc"}},
                     {"ContentLength": 3, "ETag": '"abc"', "ServerSideEncryption": "AES256",
                      "VersionId": "unexpected"}]
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory, "out")
            with patch.object(module, "aws", side_effect=responses) as api, \
                    patch.object(module, "wait_for_command", return_value="expected"), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
                module.fetch("us-west-2", "123456789012", "i-12345678", "example-bucket",
                             "staging", directory, ["cfg=/workspace/config"], 100, "out")
            self.assertEqual(api.call_count, 4)
            self.assertFalse((destination / "cfg").exists())

    def test_remote_upload_command_quotes_path_and_refuses_symlinks(self):
        module = load("fetch-ssm-artifacts.py")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake = root / "aws"
            fake.write_text("#!/bin/sh\nprintf 'version-one\\n'\n")
            fake.chmod(0o700)
            source = root / "file' ; echo injected"
            source.write_text("secret-data")
            env = dict(os.environ, PATH=directory + ":/usr/bin:/bin")
            cmd = module.upload_command(str(source), "example-bucket", "staging/id/cfg",
                                        "123456789012", "us-west-2", 100)
            result = subprocess.run(["sh", "-c", cmd], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.strip(), "version-one")
            self.assertNotIn("secret-data", result.stdout + result.stderr)
            link = root / "symlink"
            link.symlink_to(source)
            cmd = module.upload_command(str(link), "example-bucket", "staging/id/cfg",
                                        "123456789012", "us-west-2", 100)
            self.assertNotEqual(subprocess.run(["sh", "-c", cmd], env=env, capture_output=True).returncode, 0)


class Response:
    def __init__(self, content=b"", status=200):
        self.content = content
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, size):
        return self.content[:size]


class ProbeTests(unittest.TestCase):
    def test_https_redaction_and_auth_required(self):
        module = load("probe-https.py")
        class Opener:
            def open(self, request, timeout):
                raise urllib.error.HTTPError(request.full_url, 401, "unauthorized", {}, None)
        result = module.probe("https://example.test/health", Opener())
        self.assertEqual(result["result"], "authentication-required")
        with self.assertRaises(ValueError):
            module.probe("https://user:secret@example.test/", Opener())
        with self.assertRaises(ValueError):
            module.validate_url("https://example.test/?token=secret")

    def test_redirect_is_not_accepted(self):
        module = load("probe-https.py")
        class Redirect:
            def open(self, request, timeout):
                raise urllib.error.HTTPError(request.full_url, 302, "redirect", {}, None)
        with self.assertRaises(ValueError):
            module.probe("https://example.test/", Redirect())

    def test_oidc_discovery_requires_exact_issuer_and_https_authorization(self):
        module = load("probe-https.py")
        issuer = "https://id.example.test"
        class Opener:
            def __init__(self, data):
                self.data = data
            def open(self, request, timeout):
                return Response(json.dumps(self.data).encode())
        data = {"issuer": issuer, "authorization_endpoint": "https://id.example.test/authorize"}
        url = issuer + "/.well-known/openid-configuration"
        self.assertEqual(module.probe(url, Opener(data), discovery_issuer=issuer)["result"], "discovery-valid")
        for bad in ({**data, "issuer": "https://different.test"},
                    {**data, "authorization_endpoint": "http://id.example.test/authorize"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                module.probe(url, Opener(bad), discovery_issuer=issuer)


if __name__ == "__main__":
    unittest.main()
