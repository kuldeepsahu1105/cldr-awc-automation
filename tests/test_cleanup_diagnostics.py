import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location("utility", ROOT / "scripts" / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IamInspectionTests(unittest.TestCase):
    def setUp(self):
        self.module = load("inspect-aws-project-iam.py")
        self.account = "123456789012"
        self.project = "demo-project"
        self.control = self.project + "-kube-control_plane-profile"
        self.role_arn = f"arn:aws:iam::{self.account}:role/{self.control}"
        self.profile_arn = f"arn:aws:iam::{self.account}:instance-profile/{self.control}"
        self.calls = []

    def fake_aws(self, region, *args, **kwargs):
        self.calls.append((region, args))
        if args[:2] == ("sts", "get-caller-identity"):
            return {"Account": self.account, "Arn": f"arn:aws:iam::{self.account}:user/operator"}
        if args[:2] == ("iam", "get-role"):
            if args[-1] != self.control:
                return None
            return {"Role": {"Arn": self.role_arn, "RoleId": "AROA12345678"}}
        if args[:2] == ("iam", "get-instance-profile"):
            if args[-1] != self.control:
                return None
            return {"InstanceProfile": {"Arn": self.profile_arn, "InstanceProfileId": "AIPA12345678",
                                        "Roles": [{"Arn": self.role_arn}]}}
        if args[:2] == ("iam", "list-instance-profiles-for-role"):
            return {"InstanceProfiles": [{"Arn": self.profile_arn}]}
        if args[:2] == ("iam", "list-attached-role-policies"):
            return {"AttachedPolicies": [{"PolicyArn": "arn:aws:iam::aws:policy/ReadOnlyAccess"}]}
        if args[:2] == ("iam", "list-role-policies"):
            return {"PolicyNames": ["inline-policy"]}
        if args[:2] == ("ec2", "describe-regions"):
            return {"Regions": [{"RegionName": "us-east-1"}, {"RegionName": "us-west-2"}]}
        if args[:2] == ("ec2", "describe-instances"):
            if region == "us-east-1":
                return {"Reservations": [{"Instances": [{"InstanceId": "i-12345678",
                         "State": {"Name": "running"}, "IamInstanceProfile": {"Arn": self.profile_arn}}]}]}
            return {"Reservations": []}
        raise AssertionError(args)

    def test_scans_matching_profile_in_all_enabled_regions(self):
        with patch.object(self.module, "aws", side_effect=self.fake_aws):
            report = self.module.inspect(self.account, self.project, "us-west-2")
        self.assertEqual(report["regions_checked"], ["us-east-1", "us-west-2"])
        self.assertEqual(report["identities"][0]["role_id"], "AROA12345678")
        self.assertEqual(report["identities"][0]["ec2_consumers"][0]["instance_id"], "i-12345678")
        self.assertIsNone(report["identities"][1]["role_arn"])
        self.assertIn("do not prove ownership", report["notice"])
        self.assertTrue(all(not any("delete" in str(arg) for arg in args) for _, args in self.calls))

    def test_rejects_mismatched_account_or_profile(self):
        with patch.object(self.module, "aws", return_value={"Account": "000000000000",
                          "Arn": "arn:aws:iam::000000000000:user/other"}) as call:
            with self.assertRaises(ValueError):
                self.module.inspect(self.account, self.project, "us-west-2")
            self.assertEqual(call.call_count, 1)

        def altered(region, *args, **kwargs):
            result = self.fake_aws(region, *args, **kwargs)
            if args[:2] == ("iam", "get-instance-profile") and result is not None:
                result["InstanceProfile"]["Roles"] = [{"Arn": "arn:aws:iam::123456789012:role/other"}]
            return result
        with patch.object(self.module, "aws", side_effect=altered), self.assertRaises(ValueError):
            self.module.inspect(self.account, self.project, "us-west-2")

    def test_incomplete_aws_pagination_fails_without_exposing_stderr(self):
        response = subprocess.CompletedProcess(args=[], returncode=0,
                                               stdout=b'{"IsTruncated":true}', stderr=b"secret")
        with patch.object(self.module.subprocess, "run", return_value=response):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                self.module.aws("us-west-2", "iam", "list-roles")
        response = subprocess.CompletedProcess(args=[], returncode=1, stdout=b"", stderr=b"secret")
        with patch.object(self.module.subprocess, "run", return_value=response):
            with self.assertRaises(ValueError) as error:
                self.module.aws("us-west-2", "iam", "list-roles")
            self.assertNotIn("secret", str(error.exception))


class TeardownInspectionTests(unittest.TestCase):
    def test_markers_block_when_uninstaller_missing(self):
        module = load("inspect-teardown-stage.py")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            empty = module.inspect(root)
            self.assertEqual(empty["assessment"], "no-known-markers")
            self.assertIn("does not establish", empty["notice"])
            marker = root / "awc_installer_workspace/ccf/kubeconfig.yaml"
            marker.parent.mkdir(parents=True)
            marker.write_text("do-not-print")
            report = module.inspect(root)
            self.assertEqual(report["assessment"], "blocked-missing-uninstaller")
            self.assertIn("ccf-kubeconfig", report["markers"])
            self.assertNotIn("do-not-print", json.dumps(report))
            uninstaller = root / "awc-bastion-scripts/uninstall-best-effort.sh"
            uninstaller.parent.mkdir()
            uninstaller.write_text("# existing uninstaller")
            self.assertEqual(module.inspect(root)["assessment"], "installation-evidence")

    def test_refuses_symlink_home_and_uninstaller(self):
        module = load("inspect-teardown-stage.py")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "home"
            home.mkdir()
            link = root / "link"
            link.symlink_to(home)
            with self.assertRaises(ValueError):
                module.inspect(link)
            scripts = home / "awc-bastion-scripts"
            scripts.mkdir()
            (scripts / "uninstall-best-effort.sh").symlink_to(root / "elsewhere")
            with self.assertRaises(ValueError):
                module.inspect(home)


if __name__ == "__main__":
    unittest.main()
