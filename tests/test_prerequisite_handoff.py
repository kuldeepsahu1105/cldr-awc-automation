import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/prepare-prerequisite-handoff.py"


def wrapped(**outputs):
    return {key: {"value": value, "sensitive": False} for key, value in outputs.items()}


class PrerequisiteHandoffTest(unittest.TestCase):
    def run_stages(self, environment, outputs, confirm_aws=True):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            source = path / "environment.yml"
            source.write_text(yaml.safe_dump(environment))
            results = []
            for stage in ("terraform", "awc"):
                destination = path / (stage + ".json")
                command = ["python3", str(SCRIPT), "--environment", str(source), "--stage", stage,
                           "--destination", str(destination)]
                if (stage == "awc" and confirm_aws and environment["prerequisites"]["provider"] == "aws"
                        and "vpc_id" not in environment["prerequisites"]):
                    command += ["--verified-aws-vpc-id", "vpc-new", "--confirm-aws-state-identity"]
                result = subprocess.run(
                    command,
                    input=json.dumps(outputs), text=True, capture_output=True,
                )
                data = json.loads(destination.read_text()) if destination.exists() else None
                mode = stat.S_IMODE(destination.stat().st_mode) if destination.exists() else None
                results.append((result, data, mode))
            return results

    def run_handoff(self, selection, outputs, awc=None, existing=False):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            env = path / "environment.yml"
            env.write_text(yaml.safe_dump({"prerequisites": selection, "awc": awc or {}}))
            dest = path / "vars.json"
            if existing:
                dest.write_text("unchanged")
            result = subprocess.run(
                ["python3", str(SCRIPT), "--environment", str(env), "--destination", str(dest)],
                input=json.dumps(outputs), text=True, capture_output=True,
            )
            data = dest.read_text() if dest.exists() else None
            mode = stat.S_IMODE(dest.stat().st_mode) if dest.exists() else None
            return result, data, mode

    def run_dns_handoff(self, environment, outputs):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            source = path / "environment.yml"
            source.write_text(yaml.safe_dump(environment))
            dest = path / "vars.json"
            result = subprocess.run(
                ["python3", str(SCRIPT), "--environment", str(source), "--destination", str(dest)],
                input=json.dumps(outputs), text=True, capture_output=True)
            return result, json.loads(dest.read_text()) if dest.exists() else None

    def test_aws_selection_and_private_handoff(self):
        selection = {"provider": "aws", "region": "us-east-1", "account_id": "123456789012",
                     "vpc_id": "vpc-abc", "private_subnet_ids": ["subnet-b"],
                     "public_subnet_ids": [], "private_only": True, "az_count": 1, "ip_mode": "Ipv4"}
        outputs = wrapped(vpc_id="vpc-abc", private_subnets=[{"id": "subnet-a", "name": "a"},
                                                             {"id": "subnet-b", "name": "b"}],
                          public_subnets=[{"id": "subnet-c", "name": "c"}],
                          sensitive_extra="do-not-copy")
        result, data, mode = self.run_handoff(selection, outputs, {"awc_deployment_method": "helm"})
        self.assertEqual(result.returncode, 0, result.stderr)
        variables = json.loads(data)
        self.assertEqual(variables["ccf_cloud_subnets"], [{"awsSubnetId": "subnet-b", "subnetType": "Private"}])
        self.assertEqual(variables["awc_deployment_method"], "helm")
        self.assertEqual(variables["awc_cloud_credential_action"], "ensure")
        self.assertEqual(mode, 0o600)
        self.assertNotIn("do-not-copy", data + result.stdout + result.stderr)
        for change in ({"vpc_id": "vpc-other"}, {"private_subnet_ids": ["subnet-z"]},
                       {"public_subnet_ids": ["subnet-c"]}, {"account_id": "not-an-account"}):
            with self.subTest(change=change):
                result, data, _ = self.run_handoff({**selection, **change}, outputs)
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(data)
        result, data, _ = self.run_handoff(selection, outputs, existing=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(data, "unchanged")
        result, data, _ = self.run_handoff(selection, outputs, {"ccf_cloud_vpc_id": "vpc-other"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(data)

    def test_explicit_aws_subnet_names_match_root_outputs(self):
        environment = {"prerequisites": {"provider": "aws", "region": "us-east-1",
                                         "account_id": "123456789012",
                                         "private_subnet_names": ["private-blue"],
                                         "public_subnet_names": [], "private_only": True,
                                         "az_count": 1, "ip_mode": "Ipv4"},
                       "terraform": {"prefix": "demo", "create_vpc": True,
                                     "private_subnets": [
                                         {"name": "private-green", "cidr": "10.0.1.0/24", "az": "us-east-1a", "tags": {}},
                                         {"name": "private-blue", "cidr": "10.0.2.0/24", "az": "us-east-1b", "tags": {}}]},
                       "awc": {}}
        outputs = wrapped(vpc_id="vpc-new",
                          private_subnets=[{"id": "subnet-green", "name": "private-green"},
                                           {"id": "subnet-blue", "name": "private-blue"}],
                          public_subnets=[])
        tf, awc = self.run_stages(environment, outputs)
        self.assertEqual(tf[0].returncode, 0, tf[0].stderr)
        self.assertEqual(awc[0].returncode, 0, awc[0].stderr)
        self.assertEqual(awc[1]["ccf_cloud_subnets"],
                         [{"awsSubnetId": "subnet-blue", "subnetType": "Private"}])
        environment["prerequisites"]["private_subnet_names"] = ["missing"]
        self.assertNotEqual(self.run_stages(environment, outputs)[0][0].returncode, 0)

    def test_azure_resource_identity_and_names(self):
        network = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet"
        selection = {"provider": "azure", "region": "eastus", "subscription_id": "sub",
                     "tenant_id": "tenant", "resource_group": "rg", "vnet_name": "vnet",
                     "subnet_keys": ["workers"], "az_count": 2, "ip_mode": "Ipv4",
                     "azure_client_id": "{{ lookup('env', 'AZURE_CLIENT_ID') }}",
                     "azure_client_secret": "{{ lookup('env', 'AZURE_CLIENT_SECRET') }}"}
        outputs = wrapped(azure_subscription_id="sub", azure_tenant_id="tenant", resource_group_name="rg",
                          vnet_id=network, private_subnet_ids={"workers": network + "/subnets/workers-real"},
                          public_subnet_ids={})
        result, data, _ = self.run_handoff(selection, outputs)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(data)["ccf_cloud_provider_config"]
        self.assertEqual(config["subnets"], [{"subnetName": "workers-real"}])
        self.assertEqual(config["existingVirtualNetworkName"], "vnet")
        self.assertIn("AZURE_CLIENT_SECRET", config["azureClientSecret"])
        outputs["private_subnet_ids"]["value"]["workers"] = network.replace("vnet", "other") + "/subnets/workers"
        result, data, _ = self.run_handoff(selection, outputs)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(data)

    def test_gcp_project_region_and_shared_vpc(self):
        base = "https://www.googleapis.com/compute/v1/projects/project"
        selection = {"provider": "gcp", "region": "us-east1", "project_id": "project",
                     "network_name": "network", "subnet_keys": ["workers"], "az_count": 2, "ip_mode": "Ipv4"}
        outputs = wrapped(project_id="project", network_self_link=base + "/global/networks/network",
                          subnet_self_links={"workers": base + "/regions/us-east1/subnetworks/actual-name"})
        awc = {"ccf_cloud_gcp_service_account_file": "/private/account.json"}
        result, data, _ = self.run_handoff(selection, outputs, awc)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(data)["ccf_cloud_provider_config"]
        self.assertEqual(config["subnets"], ["actual-name"])
        self.assertEqual(config["importedVpcName"], "network")
        for key, value in (("network_self_link", base.replace("/project", "/host") + "/global/networks/network"),
                           ("subnet_self_links", {"workers": base + "/regions/us-west1/subnetworks/actual-name"})):
            changed = {**outputs, key: {"value": value}}
            result, data, _ = self.run_handoff(selection, changed, awc)
            self.assertNotEqual(result.returncode, 0)
            self.assertIsNone(data)
        result, data, _ = self.run_handoff(selection, outputs)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(data)

    def test_gcp_requires_exactly_one_secret_source(self):
        base = "https://www.googleapis.com/compute/v1/projects/project"
        selection = {"provider": "gcp", "region": "us-east1", "project_id": "project",
                     "network_name": "network", "subnet_keys": ["workers"], "az_count": 2, "ip_mode": "Ipv4"}
        outputs = wrapped(project_id="project", network_self_link=base + "/global/networks/network",
                          subnet_self_links={"workers": base + "/regions/us-east1/subnetworks/workers"})
        file_source = {"ccf_cloud_gcp_service_account_file": "/private/account.json"}
        json_source = {"ccf_cloud_gcp_service_account_json":
                       "{{ (lookup('ansible.builtin.file', '/private/bundle.json') | from_json).credential.private_key_json }}"}
        for awc in (file_source, json_source):
            result, data, _ = self.run_handoff(selection, outputs, awc)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(data)[next(iter(awc))], next(iter(awc.values())))
        for awc in ({}, {**file_source, **json_source}, {"ccf_cloud_gcp_service_account_json": ""}):
            result, data, _ = self.run_handoff(selection, outputs, awc)
            self.assertNotEqual(result.returncode, 0)
            self.assertIsNone(data)
            self.assertNotIn("bundle.json", result.stdout + result.stderr)

    def test_gcp_bundle_lookup_reaches_ansible_as_raw_json(self):
        base = "https://www.googleapis.com/compute/v1/projects/project"
        selection = {"provider": "gcp", "region": "us-east1", "project_id": "project",
                     "network_name": "network", "subnet_keys": ["workers"], "az_count": 1, "ip_mode": "Ipv4"}
        outputs = wrapped(project_id="project", network_self_link=base + "/global/networks/network",
                          subnet_self_links={"workers": base + "/regions/us-east1/subnetworks/workers"})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            bundle = path / "bundle.json"
            secret = '{"type":"service_account","private_key":"test-key"}'
            bundle.write_text(json.dumps({"credential": {"private_key_json": secret}}))
            expression = "{{ (lookup('ansible.builtin.file', '" + str(bundle) + "') | from_json).credential.private_key_json }}"
            result, data, _ = self.run_handoff(selection, outputs, {"ccf_cloud_gcp_service_account_json": expression})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("test-key", data + result.stdout + result.stderr)
            (path / "vars.json").write_text(data)
            (path / "check.yml").write_text(
                "- hosts: localhost\n  gather_facts: false\n  tasks:\n"
                "    - ansible.builtin.assert:\n        that:\n"
                "          - (ccf_cloud_gcp_service_account_json | from_json).private_key == 'test-key'\n"
                "      no_log: true\n")
            env = {**os.environ, "ANSIBLE_LOCAL_TEMP": str(path / "tmp")}
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local",
                                     str(path / "check.yml"), "-e", "@" + str(path / "vars.json")],
                                    cwd=ROOT, env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("test-key", result.stdout + result.stderr)

    def test_ansible_loads_the_generated_combined_variables(self):
        selection = {"provider": "aws", "region": "us-east-1", "account_id": "123456789012",
                     "vpc_id": "vpc-abc", "private_subnet_ids": ["subnet-a"], "public_subnet_ids": [],
                     "private_only": True, "az_count": 1, "ip_mode": "Ipv4"}
        outputs = wrapped(vpc_id="vpc-abc", private_subnets=[{"id": "subnet-a"}], public_subnets=[])
        result, data, _ = self.run_handoff(selection, outputs, {"awc_deployment_method": "helm"})
        self.assertEqual(result.returncode, 0, result.stderr)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "vars.json").write_text(data)
            (path / "check.yml").write_text(
                "- hosts: localhost\n  gather_facts: false\n  tasks:\n"
                "    - ansible.builtin.assert:\n        that:\n"
                "          - awc_deployment_method == 'helm'\n"
                "          - ccf_cloud_vpc_id == 'vpc-abc'\n"
                "          - ccf_cloud_subnets[0].awsSubnetId == 'subnet-a'\n")
            env = {**os.environ, "ANSIBLE_LOCAL_TEMP": str(path / "tmp")}
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local",
                                     str(path / "check.yml"), "-e", "@" + str(path / "vars.json")],
                                    cwd=ROOT, env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_azure_environment_secret_lookup_reaches_ansible(self):
        network = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet"
        selection = {"provider": "azure", "region": "eastus", "subscription_id": "sub",
                     "tenant_id": "tenant", "resource_group": "rg", "vnet_name": "vnet",
                     "subnet_keys": ["workers"], "az_count": 1, "ip_mode": "Ipv4",
                     "azure_client_id": "{{ lookup('env', 'HANDOFF_TEST_CLIENT_ID') }}",
                     "azure_client_secret": "{{ lookup('env', 'HANDOFF_TEST_CLIENT_SECRET') }}"}
        outputs = wrapped(azure_subscription_id="sub", azure_tenant_id="tenant", resource_group_name="rg",
                          vnet_id=network, private_subnet_ids={"workers": network + "/subnets/workers"},
                          public_subnet_ids={})
        result, data, _ = self.run_handoff(selection, outputs)
        self.assertEqual(result.returncode, 0, result.stderr)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "vars.json").write_text(data)
            (path / "check.yml").write_text(
                "- hosts: localhost\n  gather_facts: false\n  tasks:\n"
                "    - ansible.builtin.assert:\n        that:\n"
                "          - ccf_cloud_provider_config.azureClientId == 'test-client'\n"
                "          - ccf_cloud_provider_config.azureClientSecret == 'test-secret'\n"
                "      no_log: true\n")
            env = {**os.environ, "ANSIBLE_LOCAL_TEMP": str(path / "tmp"),
                   "HANDOFF_TEST_CLIENT_ID": "test-client", "HANDOFF_TEST_CLIENT_SECRET": "test-secret"}
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local",
                                     str(path / "check.yml"), "-e", "@" + str(path / "vars.json")],
                                    cwd=ROOT, env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("test-secret", result.stdout + result.stderr)

    def test_duplicate_environment_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            env = path / "environment.yml"
            env.write_text("prerequisites: {}\nawc: {}\nawc: {}\n")
            dest = path / "vars.json"
            result = subprocess.run(
                ["python3", str(SCRIPT), "--environment", str(env), "--destination", str(dest)],
                input="{}", text=True, capture_output=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(dest.exists())

    def test_aws_bastion_creation_and_unrestricted_ingress_are_rejected(self):
        environment = {"prerequisites": {"provider": "aws", "region": "us-east-1",
                                        "account_id": "123456789012",
                                        "private_subnet_names": ["demo-csk-private-01"],
                                        "public_subnet_names": [], "private_only": True,
                                        "az_count": 1, "ip_mode": "Ipv4"},
                       "terraform": {"prefix": "demo", "create_vpc": True}, "awc": {}}
        outputs = wrapped(vpc_id="vpc-new",
                          private_subnets=[{"id": "subnet-new", "name": "demo-csk-private-01"}],
                          public_subnets=[])
        tf_result, tfvars, _ = self.run_stages(environment, outputs)[0]
        self.assertEqual(tf_result.returncode, 0, tf_result.stderr)
        self.assertIs(tfvars["create_bastion"], False)
        cases = [
            {"create_bastion": True},
            {"create_bastion": True, "bastion_ssm_only": True},
            {"bastion_ssh_allowed_cidrs": ["0.0.0.0/0"]},
            {"bastion_ssh_allowed_cidrs": ["::/0"]},
            {"bastion_ssh_allowed_cidrs": ["192.0.2.1/0"]},
            {"bastion_operator_public_ip": "2001:db8::1/0"},
            {"bastion_ssh_allowed_cidrs": None},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                environment["terraform"] = {"prefix": "demo", "create_vpc": True, **changes}
                stages = self.run_stages(environment, outputs)
                self.assertNotEqual(stages[0][0].returncode, 0)
                self.assertIsNone(stages[0][1])
                self.assertNotEqual(stages[1][0].returncode, 0)
                self.assertIsNone(stages[1][1])

    def test_bastion_ingress_environment_maps_to_terraform_inputs(self):
        environment = {"prerequisites": {"provider": "aws", "region": "us-east-1",
                                        "account_id": "123456789012",
                                        "private_subnet_names": ["demo-csk-private-01"],
                                        "public_subnet_names": [], "private_only": True,
                                        "az_count": 1, "ip_mode": "Ipv4"},
                       "terraform": {"prefix": "demo", "create_vpc": True}, "awc": {}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            source = path / "environment.yml"
            source.write_text(yaml.safe_dump(environment))
            ingress = path / "awc.env"
            ingress.write_text('BASTION_SSH_ALLOWED_CIDRS="192.0.2.1/24,198.51.100.0/24"\n')
            ingress.chmod(0o600)
            dest = path / "tfvars.json"
            command = ["python3", str(SCRIPT), "--environment", str(source), "--stage", "terraform",
                       "--destination", str(dest), "--ingress-env-file", str(ingress)]
            clean_env = {key: value for key, value in os.environ.items()
                         if key not in ("EXTERNAL_CIDRS", "BASTION_SSH_ALLOWED_CIDRS", "INFRA_KUBERNETES_ACCESS_HOSTS")}
            result = subprocess.run(command, env=clean_env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(dest.read_text())["bastion_ssh_allowed_cidrs"],
                             ["192.0.2.0/24", "198.51.100.0/24"])
            dest.unlink()
            rejected = subprocess.run(command, env={**clean_env, "BASTION_SSH_ALLOWED_CIDRS": "::/0"},
                                      text=True, capture_output=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse(dest.exists())
            self.assertIn("World-open ingress", rejected.stderr)
            environment["terraform"]["bastion_ssh_allowed_cidrs"] = ["203.0.113.0/24"]
            source.write_text(yaml.safe_dump(environment))
            rejected = subprocess.run(command, env=clean_env, text=True, capture_output=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("conflict", rejected.stderr)
            self.assertFalse(dest.exists())

    def test_common_ingress_is_used_for_aws_bastion_and_bounds_override(self):
        environment = {"prerequisites": {"provider": "aws", "region": "us-east-1",
                                        "account_id": "123456789012",
                                        "private_subnet_names": ["demo-csk-private-01"],
                                        "public_subnet_names": [], "private_only": True,
                                        "az_count": 1, "ip_mode": "Ipv4"},
                       "terraform": {"prefix": "demo", "create_vpc": True}, "awc": {}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            source, ingress, dest = path / "environment.yml", path / "awc.env", path / "tfvars.json"
            source.write_text(yaml.safe_dump(environment))
            ingress.write_text('EXTERNAL_CIDRS="192.0.2.0/24"\n')
            ingress.chmod(0o600)
            command = ["python3", str(SCRIPT), "--environment", str(source), "--stage", "terraform",
                       "--destination", str(dest), "--ingress-env-file", str(ingress)]
            clean_env = {key: value for key, value in os.environ.items()
                         if key not in ("EXTERNAL_CIDRS", "BASTION_SSH_ALLOWED_CIDRS", "INFRA_KUBERNETES_ACCESS_HOSTS")}
            result = subprocess.run(command, env=clean_env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(dest.read_text())["bastion_ssh_allowed_cidrs"], ["192.0.2.0/24"])
            dest.unlink()
            ingress.write_text('EXTERNAL_CIDRS="192.0.2.0/24"\nBASTION_SSH_ALLOWED_CIDRS="198.51.100.0/24"\n')
            result = subprocess.run(command, env=clean_env, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("within EXTERNAL_CIDRS", result.stderr)
            self.assertFalse(dest.exists())

    def test_from_scratch_contract_to_terraform_and_awc_for_each_provider(self):
        network = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet"
        base = "https://www.googleapis.com/compute/v1/projects/project"
        cases = [
            ({"prerequisites": {"provider": "aws", "region": "us-east-1", "account_id": "123456789012",
                                "private_subnet_names": ["demo-csk-private-01"], "public_subnet_names": [],
                                "private_only": True, "az_count": 1, "ip_mode": "Ipv4"},
              "terraform": {"prefix": "demo", "create_vpc": True}, "awc": {"awc_deployment_method": "helm"}},
             wrapped(vpc_id="vpc-new", private_subnets=[{"id": "subnet-new", "name": "demo-csk-private-01"}],
                     public_subnets=[]),
             {"aws_region": "us-east-1", "existing_vpc_id": ""},
             {"ccf_cloud_vpc_id": "vpc-new",
              "ccf_cloud_subnets": [{"awsSubnetId": "subnet-new", "subnetType": "Private"}]}),
            ({"prerequisites": {"provider": "azure", "region": "eastus", "subscription_id": "sub",
                                "tenant_id": "tenant", "resource_group": "rg", "vnet_name": "vnet",
                                "subnet_keys": ["workers"], "az_count": 2, "ip_mode": "Ipv4",
                                "azure_client_id": "{{ lookup('env', 'AZURE_CLIENT_ID') }}",
                                "azure_client_secret": "{{ lookup('env', 'AZURE_CLIENT_SECRET') }}"},
              "terraform": {"prefix": "demo", "create_vnet": True,
                            "private_subnets": {"workers": {"address_prefixes": ["10.0.1.0/24"]},
                                                "workers2": {"address_prefixes": ["10.0.2.0/24"]}},
                            "public_subnets": {}}, "awc": {}},
             wrapped(azure_subscription_id="sub", azure_tenant_id="tenant", resource_group_name="rg",
                     vnet_id=network, private_subnet_ids={"workers": network + "/subnets/demo-awc-workers-snet"},
                     public_subnet_ids={}),
             {"location": "eastus", "azure_subscription_id": "sub", "vnet_name": "vnet"},
             {"ccf_cloud_provider_config": {"subnets": [{"subnetName": "demo-awc-workers-snet"}]}}),
            ({"prerequisites": {"provider": "gcp", "region": "us-east1", "project_id": "project",
                                "network_name": "demo-vpc", "subnet_keys": ["workers"], "az_count": 2,
                                "ip_mode": "Ipv4"},
              "terraform": {"prefix": "demo", "create_vpc": True,
                            "subnets": {"workers": {"cidr": "10.0.1.0/24"}}},
              "awc": {"ccf_cloud_gcp_service_account_file": "/secure/key.json"}},
             wrapped(project_id="project", network_self_link=base + "/global/networks/demo-vpc",
                     subnet_self_links={"workers": base + "/regions/us-east1/subnetworks/demo-workers"}),
             {"project_id": "project", "region": "us-east1", "existing_network": None},
             {"ccf_cloud_provider_config": {"subnets": ["demo-workers"]}}),
        ]
        for environment, outputs, tf_expected, awc_expected in cases:
            with self.subTest(provider=environment["prerequisites"]["provider"]):
                (tf_result, tfvars, tf_mode), (awc_result, awc, awc_mode) = self.run_stages(environment, outputs)
                self.assertEqual(tf_result.returncode, 0, tf_result.stderr)
                self.assertEqual(awc_result.returncode, 0, awc_result.stderr)
                self.assertEqual((tf_mode, awc_mode), (0o600, 0o600))
                self.assertIs(tfvars["enable_hosted_ccf_registration"], False)
                for key, value in tf_expected.items():
                    self.assertEqual(tfvars[key], value)
                for key, value in awc_expected.items():
                    if key == "ccf_cloud_provider_config":
                        for item, expected in value.items():
                            self.assertEqual(awc[key][item], expected)
                    else:
                        self.assertEqual(awc[key], value)

    def test_shared_contract_conflicts_fail_before_writing(self):
        base = {"prerequisites": {"provider": "aws", "region": "us-east-1", "account_id": "123456789012",
                                  "private_subnet_names": ["demo-csk-private-01"], "public_subnet_names": [],
                                  "private_only": True, "az_count": 1, "ip_mode": "Ipv4"},
                "terraform": {"prefix": "demo", "create_vpc": True}, "awc": {}}
        outputs = wrapped(vpc_id="vpc-new", private_subnets=[{"id": "subnet-new", "name": "demo-csk-private-01"}],
                          public_subnets=[])
        for changes in ({"aws_region": "us-west-2"}, {"not_a_variable": 1},
                        {"existing_vpc_id": "vpc-old"}, {"enable_hosted_ccf_registration": True},
                        {"private_subnet_name": "different"}, {"owner": "{{ lookup('env', 'SECRET') }}"}):
            with self.subTest(changes=changes):
                env = {**base, "terraform": {**base["terraform"], **changes}}
                for result, data, _ in self.run_stages(env, outputs):
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIsNone(data)
        duplicates = wrapped(vpc_id="vpc-new",
                             private_subnets=[{"id": "subnet-a", "name": "demo-csk-private-01"},
                                              {"id": "subnet-b", "name": "demo-csk-private-01"}],
                             public_subnets=[])
        stages = self.run_stages(base, duplicates)
        self.assertEqual(stages[0][0].returncode, 0)
        self.assertNotEqual(stages[1][0].returncode, 0)
        self.assertIsNone(stages[1][1])
        stages = self.run_stages(base, outputs, confirm_aws=False)
        self.assertEqual(stages[0][0].returncode, 0)
        self.assertNotEqual(stages[1][0].returncode, 0)
        self.assertIsNone(stages[1][1])

    def test_provider_conflicts_and_reused_gcp_subnet_output(self):
        network = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet"
        azure = {"prerequisites": {"provider": "azure", "region": "eastus", "subscription_id": "sub",
                                   "tenant_id": "tenant", "resource_group": "rg", "vnet_name": "vnet",
                                   "subnet_keys": ["a"], "az_count": 1, "ip_mode": "Ipv4",
                                   "azure_client_id": "client", "azure_client_secret": "secret"},
                 "terraform": {"prefix": "demo", "create_vnet": False, "location": "westus",
                               "private_subnets": {"a": {"existing_id": network + "/subnets/a"}},
                               "public_subnets": {}}, "awc": {}}
        self.assertNotEqual(self.run_stages(azure, {})[0][0].returncode, 0)
        azure["terraform"]["location"] = "eastus"
        azure["terraform"]["private_subnets"]["a"]["existing_id"] = network.replace("vnet", "other") + "/subnets/a"
        self.assertNotEqual(self.run_stages(azure, {})[0][0].returncode, 0)
        gcp = {"prerequisites": {"provider": "gcp", "region": "us-east1", "project_id": "project",
                                 "network_name": "existing", "subnet_keys": ["a"], "az_count": 1, "ip_mode": "Ipv4"},
               "terraform": {"prefix": "demo", "create_vpc": False,
                             "subnets": {"a": {"create": False,
                                              "existing_self_link": "projects/project/regions/us-east1/subnetworks/a"}}},
               "awc": {"ccf_cloud_gcp_service_account_file": "/secure/key.json"}}
        outputs = wrapped(project_id="project",
                          network_self_link="https://www.googleapis.com/compute/v1/projects/project/global/networks/existing",
                          subnet_self_links={"a": "projects/project/regions/us-east1/subnetworks/a"})
        stages = self.run_stages(gcp, outputs)
        self.assertEqual(stages[0][0].returncode, 0, stages[0][0].stderr)
        self.assertEqual(stages[1][0].returncode, 0, stages[1][0].stderr)
        outputs["subnet_self_links"]["value"]["a"] = "projects/project/regions/us-east1/subnetworks/other"
        self.assertNotEqual(self.run_stages(gcp, outputs)[1][0].returncode, 0)
        gcp["terraform"]["network_project_id"] = "other-project"
        self.assertNotEqual(self.run_stages(gcp, outputs)[0][0].returncode, 0)

    def test_existing_aws_id_selection_is_bound_to_terraform_vpc(self):
        env = {"prerequisites": {"provider": "aws", "region": "us-east-1", "account_id": "123456789012",
                                 "vpc_id": "vpc-old", "private_subnet_ids": ["subnet-a"],
                                 "public_subnet_ids": [], "private_only": True, "az_count": 1, "ip_mode": "Ipv4"},
               "terraform": {"prefix": "demo", "create_vpc": False}, "awc": {}}
        outputs = wrapped(vpc_id="vpc-old", private_subnets=[{"id": "subnet-a"}], public_subnets=[])
        tf, awc = self.run_stages(env, outputs)
        self.assertEqual(tf[0].returncode, 0, tf[0].stderr)
        self.assertEqual(tf[1]["existing_vpc_id"], "vpc-old")
        self.assertEqual(awc[0].returncode, 0, awc[0].stderr)
        env["terraform"]["existing_vpc_id"] = "vpc-other"
        self.assertNotEqual(self.run_stages(env, outputs)[0][0].returncode, 0)

    def test_subnet_output_must_match_declared_names(self):
        network = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet"
        azure = {"prerequisites": {"provider": "azure", "region": "eastus", "subscription_id": "sub",
                                   "tenant_id": "tenant", "resource_group": "rg", "vnet_name": "vnet",
                                   "subnet_keys": ["a"], "az_count": 1, "ip_mode": "Ipv4",
                                   "azure_client_id": "client", "azure_client_secret": "secret"},
                 "terraform": {"prefix": "demo", "create_vnet": True,
                               "private_subnets": {"a": {"name": "wanted", "address_prefixes": ["10.0.1.0/24"]},
                                                   "b": {"address_prefixes": ["10.0.2.0/24"]}},
                               "public_subnets": {}}, "awc": {}}
        outputs = wrapped(azure_subscription_id="sub", azure_tenant_id="tenant", resource_group_name="rg",
                          vnet_id=network, private_subnet_ids={"a": network + "/subnets/other"},
                          public_subnet_ids={})
        stages = self.run_stages(azure, outputs)
        self.assertEqual(stages[0][0].returncode, 0)
        self.assertNotEqual(stages[1][0].returncode, 0)
        self.assertIsNone(stages[1][1])
        gcp = {"prerequisites": {"provider": "gcp", "region": "us-east1", "project_id": "project",
                                 "network_name": "demo-vpc", "subnet_keys": ["a"], "az_count": 1, "ip_mode": "Ipv4"},
               "terraform": {"prefix": "demo", "create_vpc": True, "subnets": {"a": {"cidr": "10.0.1.0/24"}}},
               "awc": {"ccf_cloud_gcp_service_account_file": "/secure/key.json"}}
        base = "https://www.googleapis.com/compute/v1/projects/project"
        outputs = wrapped(project_id="project", network_self_link=base + "/global/networks/demo-vpc",
                          subnet_self_links={"a": base + "/regions/us-east1/subnetworks/other"})
        stages = self.run_stages(gcp, outputs)
        self.assertEqual(stages[0][0].returncode, 0)
        self.assertNotEqual(stages[1][0].returncode, 0)
        self.assertIsNone(stages[1][1])

    @unittest.skipUnless(shutil.which("terraform"), "Terraform is not installed")
    def test_generated_terraform_vars_are_consumed_by_terraform(self):
        environment = {"prerequisites": {"provider": "aws", "region": "us-east-1", "account_id": "123456789012",
                                         "private_subnet_names": ["demo-csk-private-01"], "public_subnet_names": [],
                                         "private_only": True, "az_count": 1, "ip_mode": "Ipv4"},
                       "terraform": {"prefix": "demo", "create_vpc": True}, "awc": {}}
        tf_result, _, _ = self.run_stages(environment, {})[0]
        self.assertEqual(tf_result.returncode, 0, tf_result.stderr)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            source = path / "environment.yml"
            source.write_text(yaml.safe_dump(environment))
            dest = path / "prereqs.tfvars.json"
            generated = subprocess.run(["python3", str(SCRIPT), "--stage", "terraform", "--environment", str(source),
                                        "--destination", str(dest)], text=True, capture_output=True)
            self.assertEqual(generated.returncode, 0, generated.stderr)
            (path / "main.tf").write_text(
                'variable "prefix" { type = string }\n'
                'variable "create_vpc" { type = bool }\n'
                'variable "aws_region" { type = string }\n'
                'variable "existing_vpc_id" { type = string }\n'
                'variable "enable_hosted_ccf_registration" { type = bool }\n'
                'output "selected_region" { value = var.aws_region }\n'
            )
            env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_CLI_CONFIG_FILE": str(path / "empty.tfrc")}
            (path / "empty.tfrc").write_text("")
            for command in (["terraform", "init", "-backend=false", "-input=false", "-no-color"],
                            ["terraform", "plan", "-input=false", "-no-color", "-refresh=false",
                             "-var-file=" + str(dest)]):
                result = subprocess.run(command, cwd=path, env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('selected_region = "us-east-1"', result.stdout)

    def test_explicit_dns_output_mapping(self):
        network = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet"
        base = "https://www.googleapis.com/compute/v1/projects/project"
        cases = [
            ({"prerequisites": {"provider": "aws", "region": "us-east-1", "account_id": "123456789012",
                                "vpc_id": "vpc-old", "private_subnet_ids": ["subnet-a"], "public_subnet_ids": [],
                                "private_only": True, "az_count": 1, "ip_mode": "Ipv4"},
              "dns": {"provider": "aws", "zone": "private", "domain": "example.test", "region": "us-west-2"},
              "awc": {"ccf_dns_use_lets_encrypt": False}},
             wrapped(vpc_id="vpc-old", private_subnets=[{"id": "subnet-a"}], public_subnets=[],
                     route53_private_zone={"id": "Z123", "name": "example.test."}),
             {"ccf_dns_zone_type": "private", "ccf_dns_hosted_zone_id": "Z123", "ccf_dns_aws_region": "us-west-2"}),
            ({"prerequisites": {"provider": "azure", "region": "eastus", "subscription_id": "sub",
                                "tenant_id": "tenant", "resource_group": "rg", "vnet_name": "vnet",
                                "subnet_keys": ["a"], "az_count": 1, "ip_mode": "Ipv4",
                                "azure_client_id": "client", "azure_client_secret": "secret"},
              "dns": {"provider": "azure", "zone": "public", "domain": "example.test"},
              "awc": {"ccf_dns_use_lets_encrypt": True,
                      "ccf_dns_provider_config": {"azureClientId": "external-client",
                                                  "azureClientSecret": "external-secret"}}},
             wrapped(azure_subscription_id="sub", azure_tenant_id="tenant", resource_group_name="rg",
                     vnet_id=network, private_subnet_ids={"a": network + "/subnets/a"}, public_subnet_ids={},
                     public_dns_zone_id="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/dnsZones/example.test",
                     public_dns_zone_name="example.test"),
             {"ccf_dns_provider_config": {"azureSubscriptionId": "sub", "azureTenantId": "tenant",
                                          "azureResourceGroup": "rg", "azureClientSecret": "external-secret"}}),
            ({"prerequisites": {"provider": "gcp", "region": "us-east1", "project_id": "project",
                                "network_name": "network", "subnet_keys": ["a"], "az_count": 1, "ip_mode": "Ipv4"},
              "dns": {"provider": "gcp", "zone": "public", "domain": "example.test"},
              "awc": {"ccf_cloud_gcp_service_account_file": "/secure/key.json",
                      "ccf_dns_use_lets_encrypt": False,
                      "ccf_dns_provider_config": {"authMethod": "workload-identity", "authVariant": "gke-wi",
                                                  "gcpServiceAccountEmail": "dns@example.test"}}},
             wrapped(project_id="project", network_self_link=base + "/global/networks/network",
                     subnet_self_links={"a": base + "/regions/us-east1/subnetworks/a"},
                     ccf_dns_zones={"public": {"project_id": "project", "dns_name": "example.test.",
                                                "visibility": "public", "name": "ignored"}}),
             {"ccf_dns_provider_config": {"gcpProject": "project", "authVariant": "gke-wi"}}),
        ]
        for environment, outputs, expected in cases:
            with self.subTest(provider=environment["dns"]["provider"]):
                result, data = self.run_dns_handoff(environment, outputs)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(data["ccf_dns_provider"], environment["dns"]["provider"])
                self.assertEqual(data["ccf_dns_credential_domain"], "example.test")
                for key, value in expected.items():
                    if key == "ccf_dns_provider_config":
                        for item, expected_value in value.items():
                            self.assertEqual(data[key][item], expected_value)
                    else:
                        self.assertEqual(data[key], value)
                conflict = {**environment, "awc": {**environment["awc"], "ccf_dns_provider": "cloudflare"}}
                failed, data = self.run_dns_handoff(conflict, outputs)
                self.assertNotEqual(failed.returncode, 0)
                self.assertIsNone(data)
                wrong = {**environment, "dns": {**environment["dns"], "domain": "other.test"}}
                failed, data = self.run_dns_handoff(wrong, outputs)
                self.assertNotEqual(failed.returncode, 0)
                self.assertIsNone(data)
                cross_provider = {**environment, "dns": {**environment["dns"], "provider": "cloudflare"}}
                failed, data = self.run_dns_handoff(cross_provider, outputs)
                self.assertNotEqual(failed.returncode, 0)
                self.assertIsNone(data)
                other_auth = {**environment, "awc": {**environment["awc"], "ccf_dns_credential_action": "lookup"}}
                failed, data = self.run_dns_handoff(other_auth, outputs)
                self.assertNotEqual(failed.returncode, 0)
                self.assertIsNone(data)

    def test_dns_provider_identity_conflicts_fail_closed(self):
        base = "https://www.googleapis.com/compute/v1/projects/project"
        environment = {"prerequisites": {"provider": "gcp", "region": "us-east1", "project_id": "project",
                                         "network_name": "network", "subnet_keys": ["a"], "az_count": 1,
                                         "ip_mode": "Ipv4"},
                       "dns": {"provider": "gcp", "zone": "public", "domain": "example.test"},
                       "awc": {"ccf_cloud_gcp_service_account_file": "/secure/key.json",
                               "ccf_dns_use_lets_encrypt": False,
                               "ccf_dns_provider_config": {"gcpProject": "different", "gcpServiceAccountJson": "secret"}}}
        outputs = wrapped(project_id="project", network_self_link=base + "/global/networks/network",
                          subnet_self_links={"a": base + "/regions/us-east1/subnetworks/a"},
                          ccf_dns_zones={"public": {"project_id": "project", "dns_name": "example.test.",
                                                     "visibility": "public"}})
        failed, data = self.run_dns_handoff(environment, outputs)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIsNone(data)
        self.assertNotIn("secret", failed.stdout + failed.stderr)
        environment["awc"]["ccf_dns_provider_config"]["gcpProject"] = "project"
        outputs["ccf_dns_zones"]["value"]["public"]["project_id"] = "different"
        failed, data = self.run_dns_handoff(environment, outputs)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIsNone(data)


if __name__ == "__main__":
    unittest.main()
