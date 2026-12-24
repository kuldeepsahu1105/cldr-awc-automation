import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InstallWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        bin_dir = self.path / "bin"
        bin_dir.mkdir()
        ansible = bin_dir / "ansible-playbook"
        ansible.write_text("""#!/usr/bin/env python3
import json, os, stat, sys
from pathlib import Path
variables = Path(sys.argv[-1][1:])
environment = Path(os.environ["AWC_ENV_FILE"])
request_path = os.environ.get("AWC_DEPLOYMENT_FILE")
request = json.loads(Path(request_path).read_text()) if request_path else None
with open(os.environ["CAPTURE"], "w") as stream:
    json.dump({"args": sys.argv[1:], "vars": json.loads(variables.read_text()),
               "env": environment.read_text(), "request": request,
               "vars_path": str(variables), "env_path": str(environment),
               "permissions": [stat.S_IMODE(variables.stat().st_mode),
                               stat.S_IMODE(environment.stat().st_mode)],
               "aws_access_key": os.environ.get("AWS_ACCESS_KEY_ID"),
               "credential_home": os.environ.get("AWC_CREDENTIAL_HOME")}, stream)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
""")
        ansible.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("CCF_", "AWC_", "AWS_")) and k != "PREFIX"}
        self.env["PATH"] = str(bin_dir) + os.pathsep + self.env["PATH"]
        self.env["CAPTURE"] = str(self.path / "capture.json")

    def config(self, name, text):
        path = self.path / name
        path.write_text(text)
        path.chmod(0o600)
        return path

    def call(self, operation, path, *extra):
        return subprocess.run(
            [str(ROOT / "awc"), operation, "--config", str(path), *extra],
            cwd=self.path, env=self.env, text=True, capture_output=True, timeout=30,
        )

    def capture(self):
        return json.loads((self.path / "capture.json").read_text())

    def test_ccc_credential_settings_reach_existing_ccf_stage(self):
        path = self.config("ccc.env", """PREFIX=team
CCF_CLOUD_CREDENTIAL_NAME=team-ccc
AWC_CLOUD_CREDENTIAL_ACTION=ensure
CCF_CLOUD_PROVIDER=ccc
JSON_CCF_CLOUD_PROVIDER_CONFIG='{"cloudCoreUser":"user","cloudCorePassword":"secret","cloudCoreUrl":"https://ccc.example.test","cloudCorePublicNetwork":"public","cloudCoreRegion":"region","cloudCoreProject":"project","cloudCoreDomain":"domain"}'
""")
        result = self.call("configure-ccf-prerequisites-for-awc", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("secret", result.stdout + result.stderr)
        variables = self.capture()["vars"]
        self.assertEqual(variables["awc_cloud_credential_action"], "ensure")
        self.assertEqual(variables["ccf_cloud_provider"], "ccc")
        self.assertEqual(variables["ccf_cloud_provider_config"]["cloudCoreRegion"], "region")

    def test_yaml_stages_share_one_private_input_and_force_lookup_for_app(self):
        path = self.config("handoff.yml", """environment:
  CCF_API_URL: "https://ccf.example.test"
  CCF_DOMAIN: "team"
  PREFIX: "team"
  CCF_CLOUD_CREDENTIAL_NAME: "team-cloud"
  CCF_PASSWORD: "private-secret"
  AWS_ACCESS_KEY_ID: "file-key"
awc_deployment_method: helm
ccf_dns_credential_action: ensure
ccf_certificate_action: ensure
awc_cloud_credential_action: ensure
ccf_cluster_kubeconfig_path: /private/awc-kubeconfig
""")
        for operation, stage in (
            ("configure-ccf-prerequisites-for-awc", "resources"),
            ("deploy-ccf-cluster", "cluster"),
            ("install-awc-app", "install-existing"),
            ("install-from-ccf", "install"),
        ):
            result = self.call(operation, path)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("private-secret", result.stdout + result.stderr)
            record = self.capture()
            self.assertEqual(record["vars"]["awc_provision_stage"], stage)
            self.assertEqual(record["vars"]["awc_deployment_method"], "helm")
            self.assertEqual(record["vars"]["awc_release_name"], "team-awc")
            self.assertEqual(record["permissions"], [0o600, 0o600])
            self.assertIn("CCF_PASSWORD=private-secret", record["env"])
            self.assertEqual(record["aws_access_key"], "file-key")
            self.assertFalse(Path(record["vars_path"]).exists())
            self.assertFalse(Path(record["env_path"]).exists())
            self.assertIn(str(self.path / ".artifacts/team/secrets/ccf-robots"), record["env"])
            self.assertEqual((self.path / ".artifacts/team/kubeconfigs").stat().st_mode & 0o777, 0o700)
            if stage == "install-existing":
                self.assertEqual(record["vars"]["ccf_dns_credential_action"], "lookup")
                self.assertEqual(record["vars"]["ccf_certificate_action"], "lookup")
                self.assertEqual(record["vars"]["awc_cloud_credential_action"], "reuse")

    def test_dotenv_types_overrides_and_inline_data_service_request(self):
        path = self.config("single.env", """CCF_API_URL=https://ccf.example.test
CCF_DOMAIN=team
PREFIX=team
CCF_CLUSTER_KUBECONFIG_PATH=/private/hub
CCF_PROJECT_DNS_ENABLED=true
AWC_CATALOG_LDAP_PASSWORD=false
AWC_API_URL=https://console.example.test
JSON_AWC_DEPLOYMENT_REQUEST='{"name":"team-test","blueprint_version_id":7}'
JSON_AWC_STORAGE_SERVICE='{"name":"storage","secret_key":"private-secret"}'
""")
        self.env["CCF_DOMAIN"] = "override"
        result = self.call("deploy-data-service", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        record = self.capture()
        self.assertIn("CCF_DOMAIN=override", record["env"])
        self.assertIs(record["vars"]["ccf_project_dns_enabled"], True)
        self.assertEqual(record["vars"]["awc_catalog_ldap_password"], "false")
        self.assertEqual(record["vars"]["awc_workload_identity_kubeconfig_path"], "/private/hub")
        self.assertEqual(record["vars"]["awc_workload_identity_release_name"], "team-awc")
        self.assertIs(record["vars"]["awc_collect_workload_kubeconfigs"], True)
        self.assertEqual(record["request"]["blueprint_version_id"], 7)
        self.assertEqual(record["vars"]["awc_storage_service"]["secret_key"], "private-secret")
        self.assertTrue(record["args"][2].endswith("manage-awc-data-service-deployment.yml"))
        self.assertNotIn("private-secret", result.stdout + result.stderr)

    def test_private_file_and_input_errors_fail_before_ansible(self):
        path = self.config("private.env", "PREFIX=team\nCCF_PROJECT_DNS_ENABLED=maybe\n")
        result = self.call("install-from-ccf", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be true or false", result.stderr)
        path.write_text("PREFIX=team\nCCF_DOMAIN=team\n")
        path.chmod(0o644)
        result = self.call("install-from-ccf", path)
        self.assertIn("owner-only", result.stderr)
        path.chmod(0o600)
        link = self.path / "linked.env"
        link.symlink_to(path)
        self.assertNotEqual(self.call("install-from-ccf", link).returncode, 0)
        duplicate = self.config("duplicate.yml", "environment: {PREFIX: team}\nawc_deployment_method: helm\nawc_deployment_method: catalog\n")
        self.assertNotEqual(self.call("install-from-ccf", duplicate).returncode, 0)
        self.assertFalse((self.path / "capture.json").exists())

    def test_prefix_required_and_managed_names_are_scoped(self):
        path = self.config("single.env", "PREFIX=team\nCCF_REPOSITORY_NAME=shared\n")
        result = self.call("install-from-ccf", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CCF_REPOSITORY_NAME must start with team-", result.stderr)
        path.write_text("PREFIX=9team\n")
        result = self.call("install-from-ccf", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PREFIX must", result.stderr)
        path.write_text('PREFIX=team\nJSON_AWC_DEPLOYMENT_REQUEST=\'{"name":"other"}\'\n')
        result = self.call("deploy-data-service", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("name must start with team-", result.stderr)

    def test_maui_uses_same_private_input_and_hub_kubeconfig(self):
        path = self.config("awc.env.coepse", """PREFIX=coepse
AWC_API_URL=https://console.example.test
AWC_TOKEN=private-token
AWC_NLX_BUCKET=shared-bucket
CCF_CLUSTER_WORKER_FLAVOR=provider-worker
""")
        result = self.call("install-maui", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        record = self.capture()
        self.assertTrue(record["args"][2].endswith("install-awc-maui.yml"))
        self.assertEqual(record["vars"]["awc_nlx_bucket"], "shared-bucket")
        self.assertEqual(record["vars"]["ccf_cluster_worker_flavor"], "provider-worker")
        self.assertEqual(record["vars"]["awc_workload_identity_kubeconfig_path"],
                         str(self.path.resolve() / ".artifacts/coepse/kubeconfigs/awc.yaml"))
        self.assertIn("AWC_TOKEN=private-token", record["env"])
        self.assertNotIn("private-token", result.stdout + result.stderr)

    def test_failure_is_propagated_and_make_uses_the_same_input(self):
        path = self.config("single.env", "PREFIX=team\nCCF_DOMAIN=team\n")
        self.env["FAKE_EXIT"] = "17"
        result = subprocess.run(
            ["make", "-n", "install", "AWC_ENV_FILE=" + str(path)],
            cwd=ROOT, env=self.env, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("./awc install-from-ccf", result.stdout)
        direct = self.call("install-from-ccf", path)
        self.assertEqual(direct.returncode, 17)
        record = self.capture()
        self.assertEqual(record["vars"]["awc_provision_stage"], "install")
        self.assertFalse(Path(record["vars_path"]).exists())

    def test_make_install_uses_config_input_and_creates_artifacts(self):
        shutil.copy2(ROOT / "awc", self.path / "awc")
        (self.path / "scripts").mkdir()
        (self.path / "scripts/install-awc.py").symlink_to(ROOT / "scripts/install-awc.py")
        (self.path / "config").mkdir()
        config = self.config("config/awc.env", "PREFIX=coepse\nCCF_DOMAIN=example\n")
        self.assertFalse((self.path / ".artifacts").exists())
        result = subprocess.run(
            ["make", "-f", str(ROOT / "Makefile"), "install"],
            cwd=self.path, env=self.env, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.read_text(), "PREFIX=coepse\nCCF_DOMAIN=example\n")
        self.assertEqual(self.capture()["vars"]["ccf_cluster_kubeconfig_path"],
                         str(self.path.resolve() / ".artifacts/coepse/kubeconfigs/awc.yaml"))
        self.assertEqual((self.path / ".artifacts/coepse/secrets").stat().st_mode & 0o777, 0o700)

    def test_prefix_specific_dotenv_file_is_used_and_ignored_by_git(self):
        shutil.copy2(ROOT / "awc", self.path / "awc")
        (self.path / "scripts").mkdir()
        (self.path / "scripts/install-awc.py").symlink_to(ROOT / "scripts/install-awc.py")
        (self.path / "config").mkdir()
        path = self.config("config/awc.env.coepse", "PREFIX=coepse\nCCF_DOMAIN=example\n")
        self.env["AWC_ENV_FILE"] = str(path)
        result = subprocess.run(
            ["make", "-f", str(ROOT / "Makefile"), "install"],
            cwd=self.path, env=self.env, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PREFIX=coepse", self.capture()["env"])
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", "config/awc.env.coepse"],
            cwd=ROOT, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(ignored.returncode, 0, ignored.stderr)

    def test_existing_installation_can_select_legacy_release(self):
        path = self.config("legacy.yml", """environment:
  PREFIX: team
awc_deployment_method: helm
awc_release_name: anywhere-cloud
""")
        result = self.call("install-awc-app", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.capture()["vars"]["awc_release_name"], "anywhere-cloud")
        result = self.call("install-from-ccf", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("awc_release_name must start with team-", result.stderr)

    def test_bundle_path_is_relative_to_invoking_directory(self):
        (self.path / "approved-ca.pem").write_text("example certificate bundle")
        path = self.config("install.yml", """environment:
  PREFIX: coepse
ccf_certificate_trust_bundle_file: approved-ca.pem
""")
        result = self.call("install-from-ccf", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.capture()["vars"]["ccf_certificate_trust_bundle"][0]["pem_bundle"],
                         "example certificate bundle")

    def test_artifacts_base_supports_home_in_yaml_and_dotenv(self):
        home = self.path / "home"
        home.mkdir()
        self.env["HOME"] = str(home)
        for name, text in (
            ("install.yml", 'environment:\n  PREFIX: coepse\n  AWC_ARTIFACTS_BASE: "${HOME}"\n'),
            ("install.env", 'PREFIX=coepse\nAWC_ARTIFACTS_BASE="$HOME"\n'),
        ):
            result = self.call("install-from-ccf", self.config(name, text))
            self.assertEqual(result.returncode, 0, result.stderr)
            record = self.capture()
            target = home / ".artifacts/coepse"
            self.assertEqual(record["vars"]["ccf_cluster_kubeconfig_path"], str(target / "kubeconfigs/awc.yaml"))
            self.assertEqual(record["vars"]["awc_data_service_kubeconfig_dir"], str(target / "kubeconfigs/data-services"))
            self.assertEqual(record["credential_home"], str(target / "secrets"))
            self.assertIn(str(target / "secrets/ccf-robots"), record["env"])
            self.assertIn(str(target / "secrets/ssh"), record["env"])
            self.assertEqual((target / "secrets").stat().st_mode & 0o777, 0o700)

    def test_artifacts_base_environment_override_and_invalid_paths(self):
        path = self.config("install.yml", 'environment:\n  PREFIX: coepse\n  AWC_ARTIFACTS_BASE: "$HOME"\n')
        self.env["AWC_ARTIFACTS_BASE"] = "$PWD"
        result = self.call("install-from-ccf", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.capture()["vars"]["ccf_cluster_kubeconfig_path"],
                         str(self.path.resolve() / ".artifacts/coepse/kubeconfigs/awc.yaml"))
        for invalid in ("", "relative/path", "$OTHER", "$(echo unsafe)", str(self.path / "missing")):
            self.env["AWC_ARTIFACTS_BASE"] = invalid
            result = self.call("install-from-ccf", path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("AWC_ARTIFACTS_BASE", result.stderr)

    def test_explicit_artifact_paths_override_base(self):
        path = self.config("install.yml", f"""environment:
  PREFIX: coepse
  AWC_ARTIFACTS_BASE: "$PWD"
  CCF_ROBOT_CREDENTIAL_DIR: "{self.path}/existing-robots"
  CCF_SSH_KEY_DIR: "{self.path}/existing-ssh"
  AWC_CREDENTIAL_HOME: "{self.path}/existing-access-keys"
ccf_cluster_kubeconfig_path: "{self.path}/existing-hub.yaml"
awc_data_service_kubeconfig_dir: "{self.path}/existing-workloads"
""")
        result = self.call("install-from-ccf", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        record = self.capture()
        self.assertIn(f"CCF_ROBOT_CREDENTIAL_DIR={self.path}/existing-robots", record["env"])
        self.assertIn(f"CCF_SSH_KEY_DIR={self.path}/existing-ssh", record["env"])
        self.assertEqual(record["credential_home"], str(self.path / "existing-access-keys"))
        self.assertEqual(record["vars"]["ccf_cluster_kubeconfig_path"], str(self.path / "existing-hub.yaml"))
        self.assertEqual(record["vars"]["awc_data_service_kubeconfig_dir"], str(self.path / "existing-workloads"))


if __name__ == "__main__":
    unittest.main()
