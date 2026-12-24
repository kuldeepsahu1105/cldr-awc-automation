import base64
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
UID = "12345678-1234-1234-1234-123456789abc"


def secret(namespace, name, **values):
    return {"kind": "Secret", "metadata": {"name": name, "namespace": namespace},
            "data": {key: base64.b64encode(value.encode()).decode() for key, value in values.items()}}


class CcfRuntimeCredentialsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(os.path.realpath(self.tmp.name))
        self.bin = self.path / "bin"
        self.bin.mkdir()
        kubectl = self.bin / "kubectl"
        kubectl.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "args=sys.argv[1:]\n"
            "if '--context' not in args or args[args.index('--context')+1] != 'ccf-context': sys.exit(2)\n"
            "i=args.index('get'); kind,name=args[i+1:i+3]\n"
            "if name.startswith('-'): name=''\n"
            "ns=args[args.index('--namespace')+1] if '--namespace' in args else ''\n"
            "objects=json.load(open(os.environ['FAKE_KUBE_OBJECTS']))\n"
            "obj=objects.get(kind+'|'+ns+'|'+name)\n"
            "if obj is not None: print(json.dumps(obj))\n"
        )
        kubectl.chmod(0o700)
        self.fixture = self.path / "objects.json"
        self.objects = {
            "namespace||kube-system": {"kind": "Namespace", "metadata": {"name": "kube-system", "uid": UID}},
            "secret|taikun|taikun-api": secret("taikun", "taikun-api", **{
                "appsettings.json": json.dumps({"BootstrapConfig": {"Email": "admin@example.com",
                                                                   "Password": "ccf-private-password"}}, indent=2)}),
            "secret|monitoring|grafana-admin": secret("monitoring", "grafana-admin",
                                                      **{"admin-user": "admin", "admin-password": "grafana-private-password"}),
            "secret|tekton|tekton-dashboard-basic-auth-cred": secret(
                "tekton", "tekton-dashboard-basic-auth-cred", username="tekton-user", password="tekton-private-password"),
        }
        self.write_fixture()
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        FAKE_KUBE_OBJECTS=str(self.fixture), CLDR_MANIFEST_HOME=str(self.path),
                        ANSIBLE_LOCAL_TEMP=str(self.path / "ansible-tmp"))
        self.args = {"origin": "https://ccf.example", "scope": "management:12", "environment": "cluster:34",
                     "kubeconfig": str(self.path / "kubeconfig"), "context": "ccf-context", "expected_cluster_uid": UID}

    def tearDown(self):
        self.tmp.cleanup()

    def write_fixture(self):
        self.fixture.write_text(json.dumps(self.objects))

    def execute(self, args, check=False):
        command = ["ansible", "localhost", "-i", "localhost,", "-c", "local", "-m",
                   "cldr.automation.ccf_runtime_credentials", "-a", json.dumps(args)]
        if check:
            command.append("--check")
        result = subprocess.run(command, cwd=ROOT, env=self.env, text=True, capture_output=True)
        self.assertNotIn("ccf-private-password", result.stdout + result.stderr)
        self.assertNotIn("grafana-private-password", result.stdout + result.stderr)
        self.assertNotIn("tekton-private-password", result.stdout + result.stderr)
        return result, json.loads(result.stdout.rsplit("=> ", 1)[-1])

    def test_collection_is_private_idempotent_and_target_bound(self):
        result, response = self.execute(self.args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(response["changed"])
        path = Path(response["path"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        captured = json.loads(path.read_text())
        self.assertEqual(captured["services"]["ccf"]["password"], "ccf-private-password")
        self.assertEqual(captured["services"]["ccf"]["verification"], "bootstrap-not-verified")
        self.assertEqual(captured["services"]["grafana"]["password"], "grafana-private-password")
        self.assertEqual(captured["services"]["tekton"]["password"], "tekton-private-password")
        result, response = self.execute(self.args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(response["changed"])
        other, other_response = self.execute({**self.args, "environment": "cluster:35"})
        self.assertEqual(other.returncode, 0, other.stdout + other.stderr)
        self.assertNotEqual(path, Path(other_response["path"]))
        self.objects["namespace||kube-system"]["metadata"]["uid"] = "different-cluster"
        self.write_fixture()
        rejected, _ = self.execute(self.args)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(json.loads(path.read_text()), captured)

    def test_failure_does_not_replace_saved_credentials(self):
        result, response = self.execute(self.args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = Path(response["path"])
        before = path.read_bytes()
        del self.objects["secret|tekton|tekton-dashboard-basic-auth-cred"]
        self.write_fixture()
        result, _ = self.execute(self.args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), before)
        check, _ = self.execute(self.args, check=True)
        self.assertNotEqual(check.returncode, 0)
        self.assertEqual(path.read_bytes(), before)

    def test_optional_vault_initialization_snapshot_is_private_and_target_bound(self):
        source = self.path / "vault-init.json"
        data = {"root_token": "private-vault-token", "unseal_keys_b64": ["private-unseal-key"]}
        source.write_text(json.dumps(data))
        source.chmod(0o600)
        args = {**self.args, "vault_init_file": str(source)}
        result, response = self.execute(args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("private-vault-token", result.stdout + result.stderr)
        self.assertNotIn("private-unseal-key", result.stdout + result.stderr)
        path = Path(response["path"])
        self.assertEqual(json.loads(path.read_text())["services"]["vault_init"]["data"], data)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        before = path.read_bytes()

        result, response = self.execute(args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(response["changed"])
        result, _ = self.execute(self.args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(path.read_bytes(), before)

        source.write_text("{}")
        result, _ = self.execute(args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), before)
        source.write_text(json.dumps(data))
        source.chmod(0o644)
        result, _ = self.execute(args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), before)
        source.chmod(0o600)
        link = self.path / "vault-link"
        link.symlink_to(source)
        result, _ = self.execute({**args, "vault_init_file": str(link)})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), before)

        other, other_response = self.execute({**args, "environment": "cluster:35"})
        self.assertEqual(other.returncode, 0, other.stdout + other.stderr)
        self.assertNotEqual(path, Path(other_response["path"]))
        vault_only, vault_response = self.execute({**args, "environment": "vault-only", "services": []})
        self.assertEqual(vault_only.returncode, 0, vault_only.stdout + vault_only.stderr)
        self.assertEqual(set(json.loads(Path(vault_response["path"]).read_text())["services"]), {"vault_init"})
        empty, _ = self.execute({**self.args, "services": []})
        self.assertNotEqual(empty.returncode, 0)
        data["root_token"] = "rotated-private-vault-token"
        source.write_text(json.dumps(data))
        rotated, response = self.execute(args)
        self.assertEqual(rotated.returncode, 0, rotated.stdout + rotated.stderr)
        self.assertTrue(response["changed"])
        self.assertNotIn("rotated-private-vault-token", rotated.stdout + rotated.stderr)
        self.assertEqual(json.loads(path.read_text())["services"]["vault_init"]["data"], data)
        before = path.read_bytes()
        self.objects["namespace||kube-system"]["metadata"]["uid"] = "different-cluster"
        self.write_fixture()
        rejected, _ = self.execute(args)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(path.read_bytes(), before)

    def test_admin_state_and_helmrelease_secret_reference(self):
        self.objects.pop("secret|taikun|taikun-api")
        self.objects["helmrelease|taikun|taikun-api"] = {
            "kind": "HelmRelease", "metadata": {"name": "taikun-api", "namespace": "taikun"},
            "spec": {"values": {"conf": {"api": {"BootstrapConfig": {"Email": "admin@example.com"}}}},
                     "valuesFrom": [{"kind": "Secret", "name": "bootstrap-password",
                                     "valuesKey": "password", "targetPath": "conf.api.BootstrapConfig.Password"}]},
        }
        self.objects["secret|taikun|bootstrap-password"] = secret("taikun", "bootstrap-password",
                                                                   password="ccf-private-password")
        self.write_fixture()
        result, response = self.execute({**self.args, "services": ["ccf"]})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = Path(response["path"])
        self.assertEqual(json.loads(path.read_text())["services"]["ccf"]["password"], "ccf-private-password")
        state = self.path / "admin.json"
        state.write_text(json.dumps({"email": "new@example.com", "password": "new-private-password",
                                     "pending": "password-change"}))
        state.chmod(0o600)
        before = path.read_bytes()
        result, _ = self.execute({**self.args, "services": ["ccf"], "admin_state_file": str(state)})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("new-private-password", result.stdout + result.stderr)
        self.assertEqual(path.read_bytes(), before)
        state.write_text(json.dumps({"email": "new@example.com", "password": "new-private-password"}))
        result, _ = self.execute({**self.args, "services": ["ccf"], "admin_state_file": str(state)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("new-private-password", result.stdout + result.stderr)
        self.assertEqual(json.loads(path.read_text())["services"]["ccf"]["username"], "new@example.com")

    def test_ambiguous_grafana_and_tampered_output_are_rejected(self):
        self.objects["secret|taikun-monitoring|grafana"] = secret(
            "taikun-monitoring", "grafana", **{"username": "other", "password": "other-secret"})
        self.write_fixture()
        result, _ = self.execute(self.args)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ambiguous", result.stdout)
        result, response = self.execute({**self.args, "grafana_namespace": "monitoring", "grafana_secret": "grafana-admin"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = Path(response["path"])
        path.unlink()
        target = self.path / "target"
        target.write_text("unchanged")
        path.symlink_to(target)
        result, _ = self.execute(self.args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_text(), "unchanged")

    def test_deployment_fallback_and_private_tekton_file(self):
        self.objects["secret|taikun|taikun-api"] = secret(
            "taikun", "taikun-api", **{"appsettings.json": json.dumps({"BootstrapConfig": {"Email": "admin@example.com"}})})
        self.objects["deployments|taikun|"] = {
            "kind": "DeploymentList",
            "items": [{"metadata": {"name": "taikun-api", "namespace": "taikun"},
                       "spec": {"template": {"spec": {"containers": [{
                           "env": [{"name": "BOOTSTRAP_PASSWORD",
                                    "valueFrom": {"secretKeyRef": {"name": "api-env", "key": "password"}}}]}]}}}}],
        }
        self.objects["secret|taikun|api-env"] = secret("taikun", "api-env", password="ccf-private-password")
        self.write_fixture()
        tekton = self.path / "tekton.cred"
        tekton.write_text("username=tekton-user\npass=tekton-private-password\n")
        tekton.chmod(0o600)
        result, response = self.execute({**self.args, "services": ["ccf", "tekton"],
                                         "tekton_credential_file": str(tekton)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        captured = json.loads(Path(response["path"]).read_text())
        self.assertEqual(captured["services"]["ccf"]["source"], "CCF API deployment environment")
        self.assertEqual(captured["services"]["tekton"]["password"], "tekton-private-password")
        tekton.chmod(0o644)
        failed, _ = self.execute({**self.args, "services": ["tekton"], "tekton_credential_file": str(tekton)})
        self.assertNotEqual(failed.returncode, 0)

    def test_independent_collection_playbook_records_reference(self):
        values = {
            "manifest_origin": self.args["origin"], "manifest_scope": self.args["scope"],
            "manifest_environment": self.args["environment"], "ccf_runtime_kubeconfig": self.args["kubeconfig"],
            "ccf_runtime_context": self.args["context"], "ccf_runtime_cluster_uid": UID,
            "manifest_urls": {"ccf_console": "https://ccf.example"},
        }
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "playbooks/collect-ccf-runtime-credentials.yml",
             "-e", json.dumps(values)],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("ccf-private-password", result.stdout + result.stderr)
        self.assertNotIn("grafana-private-password", result.stdout + result.stderr)
        self.assertNotIn("tekton-private-password", result.stdout + result.stderr)
        manifests = list((self.path / ".cldr-awc-automation" / "manifests").glob("*.json"))
        self.assertEqual(len(manifests), 1)
        manifest = json.loads(manifests[0].read_text())
        credentials = Path(manifest["credential_files"]["ccf_runtime"])
        self.assertEqual(json.loads(credentials.read_text())["services"]["grafana"]["username"], "admin")
        self.assertNotIn("private-password", manifests[0].read_text())

    def test_concurrent_partial_collections_merge(self):
        def capture(service):
            return self.execute({**self.args, "services": [service]})
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(capture, ("ccf", "grafana", "tekton")))
        for result, _ in results:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        captured = json.loads(Path(results[0][1]["path"]).read_text())
        self.assertEqual(set(captured["services"]), {"ccf", "grafana", "tekton"})


if __name__ == "__main__":
    unittest.main()
