import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/prepare-aws-ccf-bootstrap.py"
HANDOFF = ROOT / "scripts/prepare-prerequisite-handoff.py"


def fixture():
    env = {
        "FLUX_OCI_URL": "oci://registry.example/ccf",
        "FLUX_OCI_TAG": "verified",
        "REGISTRY_SERVER": "registry.example",
        "REGISTRY_USERNAME": "user",
        "REGISTRY_PASSWORD": 'secret"$(printf injected)`$\\',
        "DNS_PROVIDER": "route53",
        "BASE_HOST": "ccf.example.test",
        "INFRA_CLUSTER_NAME": "demo-ccf",
        "INFRA_KUBERNETES_ACCESS_HOSTS": "192.0.2.0/24,2001:db8::/32",
        "INFRA_KUBERNETES_VERSION": "v1.36.6",
        "INFRA_KUBERNETES_NETWORK_PLUGIN": "calico",
        "INFRA_CONTROL_PLANE_COUNT": "1",
        "INFRA_WORKER_COUNT": "3",
        "INFRA_CONTROL_PLANE_FLAVOR": "m7i.large",
        "INFRA_WORKER_FLAVOR": "m7i.large",
        "INFRA_CLOUD_CREDENTIALS_FILE": "infra/cloud-credentials.env",
        "INFRA_SSH_PUBLIC_KEY_PATH": "infra/ssh/id.pub",
        "INFRA_SSH_PRIVATE_KEY_PATH": "infra/ssh/id",
        "INFRA_WORK_DIR": "work",
        "INFRA_KUBECONFIG": "work/kubeconfig",
    }
    environment = {
        "prerequisites": {
            "provider": "aws", "region": "us-east-1", "account_id": "123456789012",
            "vpc_id": "vpc-abc", "private_subnet_names": ["blue", "green"],
            "public_subnet_names": [], "private_only": True, "az_count": 1, "ip_mode": "Ipv4",
        },
        "awc": {},
        "ccf_bootstrap": {"private_subnet": "green", "availability_zone": "us-east-1b", "env": env},
    }
    outputs = {
        "vpc_id": {"value": "vpc-abc"},
        "private_subnets": {"value": [{"id": "subnet-blue", "name": "blue"},
                                     {"id": "subnet-green", "name": "green"}]},
        "public_subnets": {"value": []},
    }
    return environment, outputs


class AwsCcfBootstrapTest(unittest.TestCase):
    def run_renderer(self, directory, environment, outputs, *, confirmation=True, vpc="vpc-abc", mode=0o600,
                     ingress_file=None, process_env=None):
        source = directory / "shared.yml"
        source.write_text(yaml.safe_dump(environment))
        source.chmod(mode)
        destination = directory / "bootstrap.env"
        command = ["python3", str(SCRIPT), "--environment", str(source),
                   "--destination", str(destination), "--verified-aws-vpc-id", vpc]
        if confirmation:
            command.append("--confirm-aws-state-identity")
        if ingress_file is not None:
            command.extend(["--ingress-env-file", str(ingress_file)])
        result = subprocess.run(command, input=json.dumps(outputs), text=True, capture_output=True, env=process_env)
        return result, destination

    def test_reads_kubernetes_ingress_from_private_environment(self):
        import os
        environment, outputs = fixture()
        del environment["ccf_bootstrap"]["env"]["INFRA_KUBERNETES_ACCESS_HOSTS"]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / "awc.env"
            source.write_text('INFRA_KUBERNETES_ACCESS_HOSTS="192.0.2.10/24,2001:db8::/32"\n')
            source.chmod(0o600)
            clean_env = {key: value for key, value in os.environ.items()
                         if key not in ("EXTERNAL_CIDRS", "INFRA_KUBERNETES_ACCESS_HOSTS", "BASTION_SSH_ALLOWED_CIDRS")}
            result, destination = self.run_renderer(directory, environment, outputs, ingress_file=source,
                                                    process_env=clean_env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('INFRA_KUBERNETES_ACCESS_HOSTS="192.0.2.0/24,2001:db8::/32"',
                          destination.read_text())
            destination.unlink()
            inherited, destination = self.run_renderer(
                directory, environment, outputs, process_env={**clean_env, "AWC_ENV_FILE": str(source)})
            self.assertEqual(inherited.returncode, 0, inherited.stderr)
            self.assertIn('INFRA_KUBERNETES_ACCESS_HOSTS="192.0.2.0/24,2001:db8::/32"',
                          destination.read_text())
            destination.unlink()
            rejected, destination = self.run_renderer(
                directory, environment, outputs, ingress_file=source,
                process_env={**clean_env, "INFRA_KUBERNETES_ACCESS_HOSTS": "0.0.0.0/0"})
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse(destination.exists())
            self.assertIn("World-open ingress", rejected.stderr)
            environment["ccf_bootstrap"]["env"]["INFRA_KUBERNETES_ACCESS_HOSTS"] = "198.51.100.0/24"
            rejected, destination = self.run_renderer(directory, environment, outputs, ingress_file=source,
                                                      process_env=clean_env)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("conflict", rejected.stderr)
            self.assertFalse(destination.exists())
            source.chmod(0o644)
            rejected, destination = self.run_renderer(directory, environment, outputs, ingress_file=source,
                                                      process_env=clean_env)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse(destination.exists())

    def test_common_ingress_applies_to_kubernetes_and_bounds_overrides(self):
        import os
        environment, outputs = fixture()
        del environment["ccf_bootstrap"]["env"]["INFRA_KUBERNETES_ACCESS_HOSTS"]
        clean_env = {key: value for key, value in os.environ.items()
                     if key not in ("EXTERNAL_CIDRS", "INFRA_KUBERNETES_ACCESS_HOSTS", "BASTION_SSH_ALLOWED_CIDRS")}
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / "awc.env"
            source.write_text('EXTERNAL_CIDRS="192.0.2.0/24"\n')
            source.chmod(0o600)
            result, destination = self.run_renderer(directory, environment, outputs, ingress_file=source,
                                                    process_env=clean_env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('INFRA_KUBERNETES_ACCESS_HOSTS="192.0.2.0/24"', destination.read_text())
            destination.unlink()
            source.write_text('EXTERNAL_CIDRS="192.0.2.0/24"\n'
                              'INFRA_KUBERNETES_ACCESS_HOSTS="192.0.2.10/32"\n')
            result, destination = self.run_renderer(directory, environment, outputs, ingress_file=source,
                                                    process_env=clean_env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('INFRA_KUBERNETES_ACCESS_HOSTS="192.0.2.10/32"', destination.read_text())
            destination.unlink()
            source.write_text('EXTERNAL_CIDRS="192.0.2.0/24"\n'
                              'INFRA_KUBERNETES_ACCESS_HOSTS="198.51.100.0/24"\n')
            result, destination = self.run_renderer(directory, environment, outputs, ingress_file=source,
                                                    process_env=clean_env)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("within EXTERNAL_CIDRS", result.stderr)
            self.assertFalse(destination.exists())

    def test_selected_private_subnet_and_safe_literal_secrets(self):
        environment, outputs = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            result, destination = self.run_renderer(directory, environment, outputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
            self.assertNotIn("secret", result.stdout + result.stderr)
            loaded = subprocess.run(
                ["bash", "-c", 'source "$1"; printf "%s\\n%s\\n%s\\n%s" '
                 '"$REGISTRY_PASSWORD" "$INFRA_AWS_SUBNET_ID" "$INFRA_AWS_AVAILABILITY_ZONE" "$DEPLOY_INFRA"',
                 "bash", str(destination)], text=True, capture_output=True, check=True)
            self.assertEqual(loaded.stdout.splitlines(), [
                environment["ccf_bootstrap"]["env"]["REGISTRY_PASSWORD"], "subnet-green", "us-east-1b", "true"])
            again, _ = self.run_renderer(directory, environment, outputs)
            self.assertNotEqual(again.returncode, 0)
            self.assertEqual(destination.read_text().count("REGISTRY_PASSWORD="), 1)
            self.assertIn('INFRA_KUBERNETES_ACCESS_HOSTS="192.0.2.0/24,2001:db8::/32"',
                          destination.read_text())

    def test_requires_restricted_kubernetes_access_hosts(self):
        for value in (None, "", "0.0.0.0/0", "::/0", "192.0.2.0/24,::/0",
                      "192.0.2.1", "invalid", "192.0.2.0/24,"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                environment, outputs = fixture()
                env = environment["ccf_bootstrap"]["env"]
                if value is None:
                    del env["INFRA_KUBERNETES_ACCESS_HOSTS"]
                else:
                    env["INFRA_KUBERNETES_ACCESS_HOSTS"] = value
                result, destination = self.run_renderer(Path(tmp), environment, outputs)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(destination.exists())

    def test_rejects_unverified_or_unsafe_inputs_without_output(self):
        cases = ("no-approval", "wrong-vpc", "wrong-subnet", "wrong-zone", "unsafe-permissions",
                 "derived-override", "traversal", "template", "invalid-count", "unsupported-provider")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                environment, outputs = fixture()
                boot = environment["ccf_bootstrap"]
                if case == "wrong-subnet":
                    boot["private_subnet"] = "other"
                elif case == "wrong-zone":
                    boot["availability_zone"] = "us-west-2a"
                elif case == "derived-override":
                    boot["env"]["INFRA_AWS_VPC_ID"] = "vpc-other"
                elif case == "traversal":
                    boot["env"]["INFRA_CLOUD_CREDENTIALS_FILE"] = "../cloud.env"
                elif case == "template":
                    boot["env"]["REGISTRY_PASSWORD"] = "{{ lookup('env', 'SECRET') }}"
                elif case == "invalid-count":
                    boot["env"]["INFRA_WORKER_COUNT"] = "0"
                elif case == "unsupported-provider":
                    environment["prerequisites"]["provider"] = "gcp"
                result, destination = self.run_renderer(
                    Path(tmp), environment, outputs, confirmation=case != "no-approval",
                    vpc="vpc-other" if case == "wrong-vpc" else "vpc-abc",
                    mode=0o644 if case == "unsafe-permissions" else 0o600)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(destination.exists())
                self.assertNotIn("secret", result.stdout + result.stderr)

    def test_reference_example_defaults_preserve_explicit_values(self):
        environment, outputs = fixture()
        env = environment["ccf_bootstrap"]["env"]
        for key in ("REGISTRY_SERVER", "INFRA_CONTROL_PLANE_FLAVOR", "INFRA_WORKER_COUNT"):
            del env[key]
        env["INFRA_WORKER_FLAVOR"] = "m7i.large"
        env["CLUSTER_VAR_dns_server_second"] = "10.0.0.2"
        env["FLUX_OCI_URL"] = "oci://container.repository.cloudera.com/awc/cloudera/taikun/ccf"
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = destination.read_text()
            self.assertIn('REGISTRY_SERVER="container.repository.cloudera.com/awc"', data)
            self.assertIn('INFRA_CONTROL_PLANE_FLAVOR="c5.2xlarge"', data)
            self.assertIn('INFRA_WORKER_FLAVOR="m7i.large"', data)
            self.assertIn('INFRA_WORKER_COUNT="3"', data)
            self.assertIn('CLUSTER_VAR_dns_server_first="1.1.1.1"', data)
            self.assertIn('CLUSTER_VAR_dns_server_second="10.0.0.2"', data)

    def test_custom_flux_host_requires_explicit_registry(self):
        environment, outputs = fixture()
        del environment["ccf_bootstrap"]["env"]["REGISTRY_SERVER"]
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(destination.exists())

    def test_shared_contract_accepts_bootstrap_without_copying_secrets(self):
        environment, outputs = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            source = path / "shared.yml"
            source.write_text(yaml.safe_dump(environment))
            destination = path / "awc.json"
            result = subprocess.run(
                ["python3", str(HANDOFF), "--environment", str(source), "--destination", str(destination)],
                input=json.dumps(outputs), text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("REGISTRY_PASSWORD", destination.read_text())
            self.assertNotIn("secret", result.stdout + result.stderr)

    def test_new_vpc_uses_and_checks_deployer_subnet_names(self):
        environment, outputs = fixture()
        del environment["prerequisites"]["vpc_id"]
        environment["terraform"] = {
            "prefix": "demo", "create_vpc": True,
            "private_subnets": [
                {"name": "blue", "cidr": "10.0.1.0/24", "az": "us-east-1a", "tags": {}},
                {"name": "green", "cidr": "10.0.2.0/24", "az": "us-east-1b", "tags": {}},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('INFRA_AWS_SUBNET_ID="subnet-green"', destination.read_text())
        outputs["private_subnets"]["value"][1]["name"] = "different"
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(destination.exists())

    def test_explicit_reference_defaults_and_overrides(self):
        environment, outputs = fixture()
        bootstrap = environment["ccf_bootstrap"]
        bootstrap["defaults"] = {
            "service_hosts": True, "aws_s3_from_outputs": True, "email": True,
            "certificate_from_dns": True, "route53_zone": {"zone": "private", "domain": "example.test"},
        }
        bootstrap["env"].update(EMAIL_SENDER="smtp", EMAIL_FROM="operator@example.test",
                                ACME_EMAIL="operator@example.test",
                                CLUSTER_VAR_taikun_api_host="custom.example.test")
        outputs["s3_bucket_name"] = {"value": "reviewed-bucket"}
        outputs["route53_private_zone"] = {"value": {"name": "example.test", "id": "Z123"}}
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = destination.read_text()
            self.assertIn('CLUSTER_VAR_dns_server_first="1.1.1.1"', data)
            self.assertIn('CLUSTER_VAR_dns_server_second="8.8.8.8"', data)
            for entry in ('CLUSTER_VAR_taikun_ui_host="app.ccf.example.test"',
                          'CLUSTER_VAR_tekton_dashboard_host="tekton.ccf.example.test"',
                          'CLUSTER_VAR_taikun_api_host="custom.example.test"',
                          'CLUSTER_VAR_db_s3_backup_repo_bucket="reviewed-bucket"',
                          'CLUSTER_VAR_db_s3_backup_repo_endpoint="s3.us-east-1.amazonaws.com"',
                          'SMTP_EMAIL_PORT="587"', 'SMTP_EMAIL_FROM="operator@example.test"',
                          'CERT_ISSUER="acme"', 'ROUTE53_PRIVATE_HOSTED_ZONE_ID="Z123"'):
                self.assertIn(entry, data)
        outputs["route53_private_zone"]["value"]["name"] = "other.test"
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(destination.exists())

    def test_defaults_require_explicit_selections_and_keep_cert_independent(self):
        environment, outputs = fixture()
        bootstrap = environment["ccf_bootstrap"]
        bootstrap["defaults"] = {"certificate_from_dns": True}
        bootstrap["env"]["DNS_PROVIDER"] = "none"
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("CERT_ISSUER=", destination.read_text())
        bootstrap["env"]["DNS_PROVIDER"] = "cloudflare"
        bootstrap["env"]["CERT_ISSUER"] = "ca"
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('CERT_ISSUER="ca"', destination.read_text())
        del bootstrap["env"]["CERT_ISSUER"]
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(destination.exists())

    def test_s3_and_dns_defaults_reject_inconsistent_selection(self):
        environment, outputs = fixture()
        bootstrap = environment["ccf_bootstrap"]
        outputs["s3_bucket_name"] = {"value": "reviewed-bucket"}
        bootstrap["defaults"] = {"aws_s3_from_outputs": True}
        bootstrap["env"]["CLUSTER_VAR_db_s3_backup_repo_bucket"] = "different-bucket"
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(destination.exists())
        del bootstrap["env"]["CLUSTER_VAR_db_s3_backup_repo_bucket"]
        bootstrap["env"]["DNS_PROVIDER"] = "cloudflare"
        bootstrap["defaults"]["route53_zone"] = {"zone": "private", "domain": "example.test"}
        with tempfile.TemporaryDirectory() as tmp:
            result, destination = self.run_renderer(Path(tmp), environment, outputs)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
