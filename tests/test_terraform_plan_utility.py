import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-terraform-plan.py"
DESTROY_SCRIPT = SCRIPT.with_name("check-terraform-destroy-plan.py")


def run_plan(plan):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "-"],
        input=json.dumps(plan), text=True, capture_output=True, check=False,
    )


def plan_for(actions):
    return {
        "errored": False,
        "resource_changes": [{
            "mode": "managed", "type": "terraform_data", "change": {
                "actions": actions, "before": {"secret": "do-not-print"},
            },
        }],
    }


def resource(kind, after, unknown=None, actions=None):
    return {
        "mode": "managed", "type": kind, "address": "test.example",
        "change": {"actions": actions or ["create"], "after": after,
                   "after_unknown": unknown if unknown is not None else {}},
    }


def plan_with(*resources):
    return {"errored": False, "complete": True, "resource_changes": list(resources)}


class PlanUtilityTests(unittest.TestCase):
    def test_create_and_update_are_safe_to_review(self):
        plan = plan_for(["create"])
        plan["resource_changes"].append({"mode": "managed", "type": "terraform_data", "change": {"actions": ["update"]}})
        result = run_plan(plan)
        self.assertEqual(result.returncode, 0)
        self.assertIn("create=1", result.stdout)
        self.assertNotIn("do-not-print", result.stdout + result.stderr)

    def test_delete_replace_and_unsupported_actions_fail(self):
        for actions in (["delete"], ["delete", "create"], ["create", "delete"], ["forget"], []):
            with self.subTest(actions=actions):
                result = run_plan(plan_for(actions))
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("do-not-print", result.stdout + result.stderr)

    def test_incomplete_or_invalid_plans_fail(self):
        for plan in ({}, {"errored": True, "resource_changes": []},
                     {"errored": False, "complete": False, "resource_changes": []},
                     {"errored": False, "resource_changes": [{}]}):
            with self.subTest(plan=plan):
                self.assertNotEqual(run_plan(plan).returncode, 0)

    def test_inline_security_group_ingress(self):
        private = {"cidr_blocks": ["10.0.0.0/8"], "ipv6_cidr_blocks": ["fd00::/8"], "prefix_list_ids": []}
        for kind in ("aws_security_group", "aws_default_security_group"):
            for actions in (["create"], ["update"], ["no-op"]):
                with self.subTest(kind=kind, actions=actions):
                    self.assertEqual(run_plan(plan_with(resource(kind, {"ingress": [private]},
                                                                actions=actions))).returncode, 0)
                    for field, cidr in (("cidr_blocks", "0.0.0.0/0"),
                                        ("ipv6_cidr_blocks", "0:0:0:0:0:0:0:0/0")):
                        rule = {**private, field: [cidr]}
                        self.assertNotEqual(run_plan(plan_with(resource(kind, {"ingress": [rule]},
                                                                       actions=actions))).returncode, 0)

    def test_standalone_security_group_ingress(self):
        for kind, after in (
            ("aws_security_group_rule", {"type": "ingress", "cidr_blocks": ["10.0.0.0/8"], "ipv6_cidr_blocks": [], "prefix_list_ids": []}),
            ("aws_vpc_security_group_ingress_rule", {"cidr_ipv4": "10.0.0.0/8", "cidr_ipv6": None, "prefix_list_id": None}),
        ):
            with self.subTest(kind=kind):
                self.assertEqual(run_plan(plan_with(resource(kind, after))).returncode, 0)
                ipv4 = {"cidr_blocks": ["0.0.0.1/0"]} if kind == "aws_security_group_rule" else {"cidr_ipv4": "0.0.0.0/0"}
                ipv6 = {"ipv6_cidr_blocks": ["::/0"]} if kind == "aws_security_group_rule" else {"cidr_ipv6": "::/0"}
                for values in (ipv4, ipv6):
                    self.assertNotEqual(run_plan(plan_with(resource(kind, {**after, **values}))).returncode, 0)

    def test_unknown_or_missing_ingress_fails_closed(self):
        rule = {"cidr_blocks": ["10.0.0.0/8"], "ipv6_cidr_blocks": [], "prefix_list_ids": []}
        cases = (
            resource("aws_security_group", {"ingress": []}, {"ingress": True}),
            resource("aws_security_group", {"ingress": [rule]}, {"ingress": [{"cidr_blocks": [True]}]}),
            resource("aws_security_group", {"ingress": None}),
            resource("aws_security_group", {"ingress": [{"cidr_blocks": []}]}),
            resource("aws_vpc_security_group_ingress_rule", {"cidr_ipv4": None, "cidr_ipv6": None}, {"cidr_ipv6": True}),
            resource("aws_security_group_rule", {"type": "ingress", "cidr_blocks": [], "ipv6_cidr_blocks": []}, {"type": True}),
            resource("aws_security_group_rule", {"type": "ingress", "cidr_blocks": ["not-a-cidr"], "ipv6_cidr_blocks": []}),
            {"mode": "managed", "change": {"actions": ["create"]}},
        )
        for change in cases:
            with self.subTest(change=change):
                self.assertNotEqual(run_plan(plan_with(change)).returncode, 0)

    def test_egress_and_unrelated_resources_are_not_restricted(self):
        changes = (
            resource("aws_security_group", {"ingress": [], "egress": [{"cidr_blocks": ["0.0.0.0/0"]}]}),
            resource("aws_security_group_rule", {"type": "egress", "cidr_blocks": ["0.0.0.0/0"], "prefix_list_ids": ["pl-123"]}, {"prefix_list_ids": True}),
            resource("aws_vpc_security_group_egress_rule", {"cidr_ipv6": "::/0", "prefix_list_id": "pl-123"}),
            resource("terraform_data", {"cidr": "0.0.0.0/0"}),
        )
        self.assertEqual(run_plan(plan_with(*changes)).returncode, 0)

    def test_aws_ingress_prefix_lists_fail_closed(self):
        private = {"cidr_blocks": [], "ipv6_cidr_blocks": [], "prefix_list_ids": []}
        for kind in ("aws_security_group", "aws_default_security_group"):
            for actions in (["create"], ["update"], ["no-op"]):
                with self.subTest(kind=kind, actions=actions):
                    base = {"ingress": [private]}
                    self.assertEqual(run_plan(plan_with(resource(kind, base, actions=actions))).returncode, 0)
                    for mask in (True, [True]):
                        unknown = {"ingress": [{"prefix_list_ids": mask}]}
                        self.assertNotEqual(run_plan(plan_with(resource(kind, base, unknown, actions))).returncode, 0)
                    self.assertNotEqual(run_plan(plan_with(resource(kind, {"ingress": [
                        {**private, "prefix_list_ids": ["pl-123"]}]}, actions=actions))).returncode, 0)
                    self.assertNotEqual(run_plan(plan_with(resource(kind, {"ingress": [
                        {"cidr_blocks": [], "ipv6_cidr_blocks": []}]}, actions=actions))).returncode, 0)
                    reference = {**private, "security_groups": ["sg-123"]}
                    self.assertEqual(run_plan(plan_with(resource(kind, {"ingress": [reference]},
                                                                actions=actions))).returncode, 0)
        for kind, field, no_prefix, prefix, after in (
            ("aws_security_group_rule", "prefix_list_ids", [], ["pl-123"],
             {"type": "ingress", "cidr_blocks": [], "ipv6_cidr_blocks": [],
              "source_security_group_id": "sg-123"}),
            ("aws_vpc_security_group_ingress_rule", "prefix_list_id", None, "pl-123",
             {"cidr_ipv4": None, "cidr_ipv6": None, "referenced_security_group_id": "sg-123"}),
        ):
            for actions in (["create"], ["update"], ["no-op"]):
                with self.subTest(kind=kind, actions=actions):
                    self.assertEqual(run_plan(plan_with(resource(kind, {**after, field: no_prefix},
                                                                actions=actions))).returncode, 0)
                    self.assertNotEqual(run_plan(plan_with(resource(kind, {**after, field: prefix},
                                                                   actions=actions))).returncode, 0)
                    self.assertNotEqual(run_plan(plan_with(resource(kind, {**after, field: no_prefix},
                                                                   {field: True}, actions))).returncode, 0)
                    self.assertNotEqual(run_plan(plan_with(resource(kind, after, actions=actions))).returncode, 0)

    def test_azure_inline_and_standalone_rules(self):
        private = {"direction": "Inbound", "access": "Allow",
                   "source_address_prefix": "10.0.0.0/8",
                   "source_address_prefixes": [], "source_application_security_group_ids": []}
        for kind in ("azurerm_network_security_group", "azurerm_network_security_rule"):
            def wrap(rule, unknown=None):
                if kind == "azurerm_network_security_group":
                    after = {"security_rule": [rule]}
                    mask = {"security_rule": [unknown]} if unknown is not None else {}
                else:
                    after = rule
                    mask = unknown or {}
                return plan_with(resource(kind, after, mask))

            with self.subTest(kind=kind):
                self.assertEqual(run_plan(wrap(private)).returncode, 0)
                for source in ("*", "Internet", "0.0.0.0/0", "::/0", "0:0:0:0:0:0:0:0/0"):
                    self.assertNotEqual(run_plan(wrap({**private, "source_address_prefix": source})).returncode, 0)
                    self.assertNotEqual(run_plan(wrap({**private, "source_address_prefix": None,
                                                       "source_address_prefixes": [source]})).returncode, 0)
                for unknown in ({"direction": True}, {"access": True},
                                {"source_address_prefix": True}, {"source_address_prefixes": [True]},
                                {"source_application_security_group_ids": True}):
                    self.assertNotEqual(run_plan(wrap(private, unknown)).returncode, 0)
                self.assertEqual(run_plan(wrap({**private, "direction": "Outbound",
                                                "source_address_prefix": "*"},
                                               {"source_address_prefix": True})).returncode, 0)
                self.assertEqual(run_plan(wrap({**private, "access": "Deny",
                                                "source_address_prefix": "*"})).returncode, 0)
                self.assertEqual(run_plan(wrap({**private, "source_address_prefix": None,
                                                "source_application_security_group_ids": ["/subscriptions/id/asg"]})).returncode, 0)
                self.assertNotEqual(run_plan(wrap({**private, "source_address_prefix": "VirtualNetwork"})).returncode, 0)
        for unknown in ({"security_rule": True}, {"security_rule": [{"access": True}]}):
            after = {"security_rule": [] if unknown["security_rule"] is True else [private]}
            self.assertNotEqual(run_plan(plan_with(resource("azurerm_network_security_group", after, unknown))).returncode, 0)

    def test_gcp_firewall_sources_and_defaults(self):
        private = {"direction": "INGRESS", "allow": [{"protocol": "tcp"}], "disabled": False,
                   "source_ranges": ["10.0.0.0/8"], "source_tags": [], "source_service_accounts": []}
        def firewall(after, unknown=None):
            return plan_with(resource("google_compute_firewall", after, unknown))
        self.assertEqual(run_plan(firewall(private)).returncode, 0)
        for cidr in ("0.0.0.0/0", "::/0", "0:0:0:0:0:0:0:0/0"):
            self.assertNotEqual(run_plan(firewall({**private, "source_ranges": [cidr]})).returncode, 0)
            self.assertNotEqual(run_plan(firewall({**private, "source_ranges": [cidr],
                                                   "source_tags": ["bastion"]})).returncode, 0)
        for mask in ({"direction": True}, {"allow": True}, {"disabled": True},
                     {"source_ranges": [True]}, {"source_tags": True}, {"source_service_accounts": True}):
            self.assertNotEqual(run_plan(firewall(private, mask)).returncode, 0)
        self.assertNotEqual(run_plan(firewall({**private, "source_ranges": []})).returncode, 0)
        self.assertNotEqual(run_plan(firewall({**private, "source_ranges": [], "source_tags": ["*"]})).returncode, 0)
        self.assertEqual(run_plan(firewall({**private, "source_ranges": [], "source_tags": ["operator"]})).returncode, 0)
        self.assertEqual(run_plan(firewall({**private, "source_ranges": ["0.0.0.0/0"], "disabled": True})).returncode, 0)
        self.assertEqual(run_plan(firewall({**private, "source_ranges": ["0.0.0.0/0"], "allow": []})).returncode, 0)
        self.assertEqual(run_plan(firewall({**private, "allow": None})).returncode, 0)
        self.assertEqual(run_plan(firewall({"direction": "EGRESS"}, {"disabled": True})).returncode, 0)

    def test_gcp_policy_rules_fail_closed_on_unverifiable_sources(self):
        match = {"src_ip_ranges": ["192.0.2.0/24"]}
        after = {"direction": "INGRESS", "action": "allow", "disabled": False, "match": [match]}
        kinds = ("google_compute_firewall_policy_rule", "google_compute_network_firewall_policy_rule",
                 "google_compute_region_network_firewall_policy_rule")
        for kind in kinds:
            def policy(value, unknown=None):
                return plan_with(resource(kind, value, unknown))
            with self.subTest(kind=kind):
                self.assertEqual(run_plan(policy(after)).returncode, 0)
                for cidr in ("0.0.0.0/0", "::/0"):
                    self.assertNotEqual(run_plan(policy({**after, "match": [{"src_ip_ranges": [cidr]}]})).returncode, 0)
                for mask in ({"direction": True}, {"action": True}, {"disabled": True},
                             {"match": True}, {"match": [{"src_ip_ranges": [True]}]},
                             {"match": [{"src_network_context": True}]}):
                    self.assertNotEqual(run_plan(policy(after, mask)).returncode, 0)
                for dynamic in ({"src_address_groups": ["group"]}, {"src_fqdns": ["example.test"]},
                                {"src_region_codes": ["US"]}, {"src_network_scope": "INTERNET"},
                                {"src_network_context": "INTERNET"}):
                    self.assertNotEqual(run_plan(policy({**after, "match": [{**match, **dynamic}]})).returncode, 0)
                self.assertNotEqual(run_plan(policy({**after, "match": [{}]})).returncode, 0)
                self.assertEqual(run_plan(policy({"direction": "EGRESS"}, {"action": True})).returncode, 0)
                self.assertEqual(run_plan(policy({"direction": "INGRESS", "action": "deny"})).returncode, 0)

    def test_destroy_checks_surviving_ingress_but_not_deleted_ingress(self):
        deleted = resource("aws_security_group", None, actions=["delete"])
        deleted["address"] = "aws_security_group.deleted"
        deleted["change"]["before"] = {"id": "sg-1", "tags": {"Prefix": "example"}}
        surviving = resource("aws_vpc_security_group_ingress_rule",
                             {"cidr_ipv4": "0.0.0.0/0", "cidr_ipv6": None, "prefix_list_id": None}, actions=["no-op"])
        with tempfile.TemporaryDirectory() as directory:
            targets = Path(directory, "targets.json")
            targets.write_text(json.dumps(["aws_security_group.deleted"]), encoding="utf-8")
            def run_destroy(plan):
                return subprocess.run([sys.executable, str(DESTROY_SCRIPT), "--prefix", "example",
                                       "--targets", str(targets), "-"],
                                      input=json.dumps(plan), text=True, capture_output=True, check=False)
            self.assertEqual(run_destroy(plan_with(deleted)).returncode, 0)
            self.assertNotEqual(run_destroy(plan_with(deleted, surviving)).returncode, 0)
            surviving["change"]["after"]["cidr_ipv4"] = "10.0.0.0/8"
            self.assertEqual(run_destroy(plan_with(deleted, surviving)).returncode, 0)
            azure = resource("azurerm_network_security_rule",
                             {"direction": "Inbound", "access": "Allow",
                              "source_address_prefix": "*"}, actions=["no-op"])
            gcp = resource("google_compute_firewall",
                           {"direction": "INGRESS", "allow": [{"protocol": "tcp"}],
                            "disabled": False, "source_ranges": ["::/0"],
                            "source_tags": [], "source_service_accounts": []}, actions=["no-op"])
            self.assertNotEqual(run_destroy(plan_with(deleted, azure)).returncode, 0)
            self.assertNotEqual(run_destroy(plan_with(deleted, gcp)).returncode, 0)
            surviving["change"]["after"]["prefix_list_id"] = "pl-123"
            self.assertNotEqual(run_destroy(plan_with(deleted, surviving)).returncode, 0)

    @unittest.skipUnless(shutil.which("terraform") and
                         (SCRIPT.parent.parent / "terraform/aws-infrastructure-identity/.terraform/providers/"
                          "registry.terraform.io/hashicorp/aws/6.75.0").is_dir(),
                         "Terraform and the locally installed AWS provider are required")
    def test_real_mock_aws_provider_plan(self):
        providers = SCRIPT.parent.parent / "terraform/aws-infrastructure-identity/.terraform/providers"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.tf").write_text('''
terraform {
  required_providers { aws = { source = "hashicorp/aws", version = "= 6.75.0" } }
}
resource "aws_security_group" "example" {
  name = "example"
  vpc_id = "vpc-12345678"
  ingress {
    from_port = 22
    to_port = 22
    protocol = "tcp"
    cidr_blocks = ["10.0.0.0/8"]
    ipv6_cidr_blocks = []
  }
}
resource "aws_security_group_rule" "legacy" {
  type = "ingress"
  security_group_id = "sg-12345678"
  from_port = 22
  to_port = 22
  protocol = "tcp"
  cidr_blocks = ["10.0.0.0/8"]
}
resource "aws_vpc_security_group_ingress_rule" "modern" {
  security_group_id = "sg-12345678"
  ip_protocol = "tcp"
  from_port = 22
  to_port = 22
  cidr_ipv4 = "10.0.0.0/8"
}
''', encoding="utf-8")
            (root / "mock.tftest.hcl").write_text('''
mock_provider "aws" {}
run "plan" { command = plan }
''', encoding="utf-8")
            env = dict(os.environ, CHECKPOINT_DISABLE="1")
            subprocess.run(["terraform", "init", "-backend=false", "-input=false",
                            f"-plugin-dir={providers}"], cwd=root, env=env,
                           capture_output=True, text=True, check=True)
            result = subprocess.run(["terraform", "test", "-json", "-verbose"], cwd=root, env=env,
                                    capture_output=True, text=True, check=True)
            events = [json.loads(line) for line in result.stdout.splitlines()]
            plans = [event["test_plan"] for event in events if event.get("type") == "test_plan"]
            self.assertEqual(len(plans), 1)
            plans[0]["errored"] = False
            checked = run_plan(plans[0])
            self.assertEqual(checked.returncode, 0, checked.stderr)
            changes = {item["type"]: item for item in plans[0]["resource_changes"]}
            self.assertTrue({"aws_security_group", "aws_security_group_rule",
                             "aws_vpc_security_group_ingress_rule"} <= changes.keys())
            changes["aws_security_group"]["change"]["after"]["ingress"][0]["cidr_blocks"] = ["0.0.0.0/0"]
            self.assertNotEqual(run_plan(plans[0]).returncode, 0)
            changes["aws_security_group"]["change"]["after"]["ingress"][0]["cidr_blocks"] = ["10.0.0.0/8"]
            changes["aws_vpc_security_group_ingress_rule"]["change"]["after_unknown"]["cidr_ipv6"] = True
            self.assertNotEqual(run_plan(plans[0]).returncode, 0)

    @unittest.skipUnless(shutil.which("terraform"), "terraform is not installed")
    def test_real_builtin_provider_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, CHECKPOINT_DISABLE="1", TF_DATA_DIR=str(Path(directory, ".terraform")))
            Path(directory, "main.tf").write_text(
                'resource "terraform_data" "example" { input = "example" }\n',
                encoding="utf-8",
            )
            for args in (["init", "-backend=false", "-input=false"],
                         ["plan", "-input=false", "-out=plan.tfplan"]):
                subprocess.run(
                    ["terraform", *args], cwd=directory,
                    capture_output=True, text=True, check=True, env=env,
                )
            shown = subprocess.run(
                ["terraform", "show", "-json", "plan.tfplan"],
                cwd=directory, capture_output=True, text=True, check=True, env=env,
            )
            result = run_plan(json.loads(shown.stdout))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("create=1", result.stdout)


if __name__ == "__main__":
    unittest.main()
