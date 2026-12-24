import base64
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]

MOCK_MODULE = r'''
import json
import os
from ansible.module_utils.basic import _load_params

args = _load_params()
kind = args.pop("mock_kind")
path = os.environ["AWC_MOCK_STATE"]
with open(path) as stream:
    state = json.load(stream)
state["calls"].append({"kind": kind, "args": args})
result = {"changed": False}
if kind == "uri":
    url = args["url"]
    if "/tags/list" in url:
        result.update(status=200, json={"tags": ["1.0", "2.0", "sha256-unused"]})
    elif "oci_type=charts" in url:
        result.update(status=200, json={"anywhere-cloud": {"images": {"dev": {
            "helm_oci_url": "oci://nightly.example/charts/anywhere-cloud:9.1"
        }}}})
    else:
        result.update(status=200)
elif kind == "project":
    result["projects"] = [{"name": "team-awc", "id": 42}]
elif kind == "k8s":
    definition = args["definition"]
    key = definition["kind"] + "/" + definition["metadata"].get("namespace", "") + "/" + definition["metadata"]["name"]
    if args.get("state") == "patched":
        result["changed"] = True
    elif state["resources"].get(key) != definition:
        state["resources"][key] = definition
        result["changed"] = True
with open(path, "w") as stream:
    json.dump(state, stream)
print(json.dumps(result))
raise SystemExit(0)
'''

MOCK_LOOKUP = r'''
from ansible.plugins.lookup import LookupBase
class LookupModule(LookupBase):
    def run(self, terms, variables=None, **kwargs):
        return ["192.0.2.1"]
'''


class HelmInstallTest(unittest.TestCase):
    def test_public_and_nightly_workflows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            library = path / "library"
            library.mkdir()
            (library / "awc_mock.py").write_text(MOCK_MODULE)
            templates = path / "templates"
            templates.mkdir()
            shutil.copy(ROOT / "playbooks/templates/awc-helm-credential-helper.py",
                        templates / "awc-helm-credential-helper.py")
            lookup = path / "lookup"
            lookup.mkdir()
            (lookup / "awc_mock_dns.py").write_text(MOCK_LOOKUP)
            playbook = (ROOT / "playbooks/install-awc-app-with-helm.yml").read_text()
            replacements = {
                "cldr.automation.ccf_project:": "project",
                "kubernetes.core.k8s:": "k8s",
                "kubernetes.core.helm_registry_auth:": "auth",
                "kubernetes.core.helm:": "helm",
                "ansible.builtin.uri:": "uri",
            }
            for original, kind in replacements.items():
                playbook = playbook.replace(original, "awc_mock:\n" + " " * 8 + "mock_kind: " + kind if kind not in ("auth", "helm") else
                                            "awc_mock:\n" + " " * 12 + "mock_kind: " + kind)
            playbook = playbook.replace("community.general.dig", "awc_mock_dns")
            playbook_path = path / "install.yml"
            playbook_path.write_text(playbook)
            kubeconfig = path / "kubeconfig"
            kubeconfig.write_text("test")
            settings = {
                "ccf_awc_kubeconfig_path": str(kubeconfig),
                "ccf_awc_project_name": "team-awc",
                "awc_taikun_api_host": "https://ccf.example.com",
                "awc_taikun_account_name": "account",
                "awc_taikun_robot_access_key": "test-key",
                "awc_taikun_robot_secret_key": "test-secret",
                "awc_oci_repo_username": "user",
                "awc_oci_repo_password": "registry-secret",
                "awc_image_registry": "container.repository.cloudera.com",
                "awc_chart_registry_username": "chart-user",
                "awc_chart_registry_password": "chart-secret",
                "awc_dns_base_domain": "example.com",
                "awc_dns_cluster_domain": "cluster.example.com",
                "awc_pdns_server_url": "https://dns.example.com",
                "awc_pdns_api_key": "dns-secret",
                "awc_ldap_password": "ldap-secret",
                "awc_marketplace_registry": "registry.example/marketplace",
            }
            config = path / "vars.yml"
            state_file = path / "state.json"
            state_file.write_text(json.dumps({"calls": [], "resources": {}}))
            env = dict(os.environ, ANSIBLE_LIBRARY=str(library),
                       ANSIBLE_LOOKUP_PLUGINS=str(lookup), AWC_MOCK_STATE=str(state_file),
                       ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

            def run():
                config.write_text(yaml.safe_dump(settings))
                result = subprocess.run(
                    ["ansible-playbook", "-i", "localhost,", str(playbook_path), "-e", "@" + str(config)],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=180,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("ldap-secret", result.stdout + result.stderr)
                return json.loads(state_file.read_text())

            state = run()
            helm = [call["args"] for call in state["calls"] if call["kind"] == "helm"][-1]
            self.assertEqual(helm["chart_ref"],
                             "oci://container.repository.cloudera.com/awc/cloudera-helm/awc-core/anywhere-cloud")
            self.assertEqual(helm["chart_version"], "2.0")
            self.assertEqual(helm["values"]["externalDns"]["apiKey"], "dns-secret")
            self.assertEqual(helm["values"]["features"], {
                "workloadDelegation": True,
                "childNamespaceDelegation": True,
                "knoxTrustedIssuer": True,
            })
            self.assertEqual(helm["values"]["imagePullSecrets"][0]["name"], "awc-console-registry-creds")
            self.assertEqual(helm["values"]["global"]["registries"]["default"],
                             "container.repository.cloudera.com/awc")
            pull = state["resources"]["Secret/awc-core/awc-console-registry-creds"]["data"][".dockerconfigjson"]
            auths = json.loads(base64.b64decode(pull))["auths"]
            self.assertEqual(base64.b64decode(auths["container.repository.cloudera.com"]["auth"]),
                             b"user:registry-secret")
            tags_request = next(call["args"] for call in state["calls"] if call["kind"] == "uri"
                                and "/tags/list" in call["args"]["url"])
            self.assertEqual(tags_request["url_username"], "chart-user")
            self.assertEqual(tags_request["url"],
                             "https://container.repository.cloudera.com/v2/awc/cloudera-helm/awc-core/anywhere-cloud/tags/list")
            self.assertIn("Secret/awc-core/awc-taikun-secrets", state["resources"])
            self.assertEqual(sum(call["kind"] == "k8s" and call["args"].get("state") == "patched"
                                 for call in state["calls"]), 1)

            state = run()
            self.assertEqual(sum(call["kind"] == "k8s" and call["args"].get("state") == "patched"
                                 for call in state["calls"]), 1)

            settings["awc_ldap_password"] = "rotated-secret"
            state = run()
            self.assertEqual(sum(call["kind"] == "k8s" and call["args"].get("state") == "patched"
                                 for call in state["calls"]), 2)

            settings["awc_image_registry"] = "docker-dev.repository.cloudera.com"
            state = run()
            helm = [call["args"] for call in state["calls"] if call["kind"] == "helm"][-1]
            self.assertEqual(helm["values"]["global"]["registries"]["default"],
                             "docker-dev.repository.cloudera.com/awc-int")
            self.assertEqual(helm["chart_ref"],
                             "oci://docker-dev.repository.cloudera.com/awc-int/cloudera-helm/awc-core/anywhere-cloud")
            pull = state["resources"]["Secret/awc-core/awc-console-registry-creds"]["data"][".dockerconfigjson"]
            auths = json.loads(base64.b64decode(pull))["auths"]
            self.assertEqual(base64.b64decode(auths["docker-dev.repository.cloudera.com"]["auth"]),
                             b"user:registry-secret")

            settings["awc_oci_repo_url"] = "oci://custom.example/custom/chart"
            state = run()
            helm = [call["args"] for call in state["calls"] if call["kind"] == "helm"][-1]
            self.assertEqual(helm["chart_ref"], "oci://custom.example/custom/chart")
            self.assertEqual(helm["values"]["global"]["registries"]["default"],
                             "docker-dev.repository.cloudera.com/awc-int")
            del settings["awc_oci_repo_url"]

            settings["awc_image_registry"] = "docker-private.infra.cloudera.com"
            settings["awc_dns_resolver"] = "10.0.0.53"
            state = run()
            helm = [call["args"] for call in state["calls"] if call["kind"] == "helm"][-1]
            self.assertEqual(helm["chart_ref"],
                             "oci://docker-private.infra.cloudera.com/awc/cloudera-helm/awc-core/anywhere-cloud")
            self.assertEqual(helm["values"]["global"]["registries"]["default"],
                             "docker-private.infra.cloudera.com")
            pull = state["resources"]["Secret/awc-core/awc-console-registry-creds"]["data"][".dockerconfigjson"]
            auths = json.loads(base64.b64decode(pull))["auths"]
            self.assertEqual(base64.b64decode(auths["docker-private.infra.cloudera.com"]["auth"]),
                             b"user:registry-secret")

            settings.update({"awc_install_mode": "nightly", "awc_gbn": "1234",
                             "ccf_awc_project_id": 42,
                             "awc_route53_access_key": "aws-key", "awc_route53_secret_key": "aws-secret",
                             "awc_route53_region": "us-east-1"})
            del settings["awc_chart_registry_username"]
            del settings["awc_chart_registry_password"]
            del settings["awc_image_registry"]
            del settings["awc_pdns_server_url"]
            del settings["awc_pdns_api_key"]
            state = run()
            helm = [call["args"] for call in state["calls"] if call["kind"] == "helm"][-1]
            self.assertEqual(helm["chart_ref"], "oci://nightly.example/charts/anywhere-cloud")
            self.assertEqual(helm["chart_version"], "9.1")
            self.assertEqual(helm["values"]["externalDns"]["chartValues"]["provider"]["name"], "aws")
            self.assertIn("Secret/awc-core/external-dns-route53", state["resources"])
            self.assertEqual(helm["values"]["global"]["registries"]["internal"],
                             "docker-private.infra.cloudera.com")
            self.assertFalse(any(call["kind"] == "auth" for call in state["calls"]))

            settings["awc_pdns_api_key"] = "unexpected"
            config.write_text(yaml.safe_dump(settings))
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(playbook_path), "-e", "@" + str(config)],
                cwd=ROOT, env=env, text=True, capture_output=True, timeout=30,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("rotated-secret", result.stdout + result.stderr)

    def test_helm_reads_runtime_credential_helper_without_saving_secret(self):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.headers.get("Authorization"))
                if self.headers.get("Authorization") != "Basic dXNlcjpyZWdpc3RyeS1zZWNyZXQ=":
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="test"')
                else:
                    self.send_response(404)
                self.end_headers()

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                host = "127.0.0.1:" + str(server.server_port)
                helper = path / "docker-credential-awc"
                shutil.copy(ROOT / "playbooks/templates/awc-helm-credential-helper.py", helper)
                helper.chmod(0o700)
                config = path / "registry.json"
                config.write_text(json.dumps({"credHelpers": {host: "awc"}}))
                env = dict(os.environ, PATH=str(path) + os.pathsep + os.environ["PATH"],
                           AWC_HELM_REGISTRY_HOST=host, AWC_HELM_REGISTRY_USERNAME="user",
                           AWC_HELM_REGISTRY_PASSWORD="registry-secret")
                subprocess.run(
                    ["helm", "show", "chart", "oci://" + host + "/chart", "--version", "1.0.0",
                     "--plain-http", "--registry-config", str(config)],
                    env=env, text=True, capture_output=True, timeout=30,
                )
                self.assertIn("Basic dXNlcjpyZWdpc3RyeS1zZWNyZXQ=", requests)
                self.assertNotIn("registry-secret", config.read_text())
                self.assertNotIn("registry-secret", helper.read_text())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
