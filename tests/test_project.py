import http.server
import importlib.util
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import urllib.parse
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class ProjectWorkflowTest(unittest.TestCase):
    def test_create_reuse_and_reject_wrong_credential(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"projects": [], "writes": [], "monitoring_writes": [], "association": True,
                     "invalid_inventory": False, "uncertain_create": False, "omit_creation_detail": False}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(value).encode())

                def do_GET(self):
                    if self.headers.get("Authorization") != "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                        self.send_error(401)
                        return
                    endpoint = urllib.parse.urlparse(self.path).path
                    if endpoint == "/api/v1/users/userinfo":
                        self.respond({"data": {"domain": {"domainId": 2}}})
                    elif endpoint == "/api/v1/organizations/list":
                        self.respond([{"id": 7, "name": "org", "domainId": 2}])
                    elif endpoint == "/api/v1/cloudcredentials":
                        associated = state["projects"] if state["association"] else []
                        self.respond([{"id": 11, "fullName": "existing-onprem",
                                       "organizationId": 7, "cloudType": "CLOUDCORE",
                                       "projects": [{"id": p["id"], "name": p["name"]}
                                                    for p in associated]}])
                    elif endpoint == "/api/v1/projects":
                        self.respond({"data": state["projects"], "offset": 1 if state["invalid_inventory"] else 0,
                                      "nextOffset": None, "totalCount": len(state["projects"]),
                                      "hasMore": False})
                    elif endpoint == "/api/v1/accessprofiles":
                        self.respond({"data": [{"id": 13, "name": "team-awc-node-ssh",
                                                "organizationId": 7, "isLocked": False}],
                                      "offset": 0, "nextOffset": None,
                                      "totalCount": 1, "hasMore": False})
                    elif endpoint == "/api/v1/servers/42":
                        self.respond({"data": [], "project": state["details"]})
                    else:
                        self.send_error(404)

                def do_POST(self):
                    if self.headers.get("Authorization") != "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                        self.send_error(401)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    if self.path == "/api/v1/projects":
                        state["writes"].append(body)
                        state["projects"].append({"id": 42, "name": body["name"], "organizationId": 7,
                                                  "isMonitoringEnabled": body["isMonitoringEnabled"]})
                        state["details"] = {"id": 42, "name": body["name"], "organizationId": 7,
                                            "accessProfileName": "team-awc-node-ssh",
                                            "accessProfileId": body["accessProfileId"]}
                        for key in ("kubernetesVersion", "kubernetesProfileId", "alertingProfileId",
                                    "dnsCredentialId"):
                            if key in body:
                                state["details"][key] = body[key]
                        if "certificateProfileId" in body:
                            state["details"]["ctProfileId"] = body["certificateProfileId"]
                        if state["omit_creation_detail"]:
                            state["details"].pop("kubernetesVersion", None)
                        self.respond({"status": 200, "isError": False} if state["uncertain_create"]
                                     else {"id": "42", "status": 200, "isError": False})
                    elif self.path in ("/api/v1/project-deployment/enable-monitoring",
                                       "/api/v1/project-deployment/disable-monitoring"):
                        state["monitoring_writes"].append((self.path, body))
                        state["projects"][0]["isMonitoringEnabled"] = self.path.endswith("enable-monitoring")
                        self.respond({"isError": False})
                    else:
                        self.send_error(404)

                def log_message(self, *_):
                    pass

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env_file = path / "awc.env"
                env_file.write_text(
                    f"CCF_API_URL=https://localhost:{server.server_port}\n"
                    f"CCF_CA_FILE={cert}\nCCF_DOMAIN=example\nPREFIX=team\n"
                    "CCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n"
                    "CCF_CLOUD_CREDENTIAL_NAME=existing-onprem\n"
                )
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("CCF_") and k not in ("PREFIX", "AWC_ENV_FILE")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

                def run(direct=False, variables=None):
                    return subprocess.run(
                        (["ansible-playbook", "-i", "inventory/hosts.yml",
                          "playbooks/manage-ccf-project.yml"] + (["-e", json.dumps(variables)] if variables else []) if direct
                         else ["bash", "ccf", "ensure-project"]),
                        cwd=ROOT, env=env, text=True, capture_output=True,
                    )

                created = run()
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(state["writes"], [{"name": "team-awc", "cloudCredentialId": 11,
                                                     "accessProfileId": 13, "isMonitoringEnabled": True}])
                reused = run()
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(len(state["writes"]), 1)
                direct = run(direct=True)
                self.assertEqual(direct.returncode, 0, direct.stdout + direct.stderr)
                self.assertEqual(len(state["writes"]), 1)
                state["association"] = False
                rejected = run()
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("not associated", rejected.stdout)
                self.assertEqual(len(state["writes"]), 1)
                state["association"] = True
                state["details"]["accessProfileName"] = "other"
                rejected_profile = run()
                self.assertNotEqual(rejected_profile.returncode, 0)
                self.assertIn("access profile", rejected_profile.stdout)
                state["details"]["accessProfileName"] = "team-awc-node-ssh"
                env["CCF_PROJECT_MONITORING"] = "false"
                updated = run()
                self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
                self.assertEqual(state["monitoring_writes"], [
                    ("/api/v1/project-deployment/disable-monitoring", {"projectId": 42})
                ])
                unchanged = run()
                self.assertEqual(unchanged.returncode, 0, unchanged.stdout + unchanged.stderr)
                self.assertEqual(len(state["monitoring_writes"]), 1)
                env["CCF_PROJECT_MONITORING"] = "true"
                reenabled = run()
                self.assertEqual(reenabled.returncode, 0, reenabled.stdout + reenabled.stderr)
                self.assertEqual(state["monitoring_writes"][-1],
                                 ("/api/v1/project-deployment/enable-monitoring", {"projectId": 42}))
                self.assertEqual(len(state["monitoring_writes"]), 2)
                env["CCF_PROJECT_MONITORING"] = "invalid"
                invalid = run()
                self.assertNotEqual(invalid.returncode, 0)
                self.assertEqual(len(state["monitoring_writes"]), 2)
                del env["CCF_PROJECT_MONITORING"]
                state["invalid_inventory"] = True
                malformed = run()
                self.assertNotEqual(malformed.returncode, 0)
                self.assertIn("incomplete or inconsistent", malformed.stdout)
                self.assertEqual(len(state["writes"]), 1)
                state["invalid_inventory"] = False
                state["projects"].append({"id": 43, "name": "team-awc", "organizationId": 7})
                duplicate = run()
                self.assertNotEqual(duplicate.returncode, 0)
                self.assertIn("Multiple projects", duplicate.stdout)
                self.assertEqual(len(state["writes"]), 1)
                state["projects"].pop()
                self.assertNotIn("test-secret", created.stdout + reused.stdout + rejected.stdout)

                def module_run(**options):
                    params = {"api_url": f"https://localhost:{server.server_port}",
                              "organization_id": 7, "name": "team-awc",
                              "cloud_credential_name": "existing-onprem",
                              "access_profile_name": "team-awc-node-ssh",
                              "access_key": "test-key", "secret_key": "test-secret",
                              "ca_path": str(cert), **options}
                    return subprocess.run(
                        ["ansible", "localhost", "-i", "localhost,", "-c", "local",
                         "-m", "cldr.automation.ccf_project", "-a", json.dumps(params)],
                        cwd=ROOT, env=env, text=True, capture_output=True,
                    )

                options = {"kubernetes_version": "1.30.5", "kubernetes_profile_id": 21,
                           "alerting_profile_id": 22, "dns_credential_id": 23,
                           "certificate_profile_id": 24, "dns_enabled": True, "cert_trust_enabled": False}
                state["projects"].clear()
                direct_create = run(direct=True, variables={
                    "ccf_project_" + key: value for key, value in options.items()
                })
                self.assertEqual(direct_create.returncode, 0, direct_create.stdout + direct_create.stderr)
                self.assertEqual(state["writes"][-1], {
                    "name": "team-awc", "cloudCredentialId": 11, "accessProfileId": 13,
                    "isMonitoringEnabled": True, "kubernetesVersion": "1.30.5",
                    "kubernetesProfileId": 21, "alertingProfileId": 22,
                    "dnsCredentialId": 23, "certificateProfileId": 24,
                    "isDnsEnabled": True, "isCertTrustEnabled": False,
                })
                self.assertIn("cannot be verified", direct_create.stderr + direct_create.stdout)
                configured = module_run(**options)
                self.assertEqual(configured.returncode, 0, configured.stdout + configured.stderr)
                self.assertIn('"cloud_credential_id": 11', configured.stdout)
                self.assertIn("cannot be verified", configured.stderr + configured.stdout)
                direct_options = run(direct=True, variables={
                    "ccf_project_" + key: value for key, value in options.items()
                })
                self.assertEqual(direct_options.returncode, 0, direct_options.stdout + direct_options.stderr)
                reused_options = module_run(**options)
                self.assertEqual(reused_options.returncode, 0, reused_options.stdout + reused_options.stderr)
                self.assertIn('"changed": false', reused_options.stdout)
                for field in ("kubernetesVersion", "kubernetesProfileId", "alertingProfileId",
                              "dnsCredentialId", "ctProfileId"):
                    value = state["details"].pop(field)
                    mismatch = module_run(**options)
                    self.assertNotEqual(mismatch.returncode, 0)
                    self.assertIn("cannot be verified", mismatch.stdout)
                    state["details"][field] = value
                state["details"]["kubernetesVersion"] = "1.29.0"
                mismatch = module_run(**options)
                self.assertNotEqual(mismatch.returncode, 0)
                self.assertIn("kubernetes_version", mismatch.stdout)
                mismatch_playbook = run(direct=True, variables={"ccf_project_kubernetes_version": "1.30.5"})
                self.assertNotEqual(mismatch_playbook.returncode, 0)
                self.assertIn("kubernetes_version", mismatch_playbook.stdout)
                state["details"]["kubernetesVersion"] = "1.30.5"
                invalid_id = module_run(kubernetes_profile_id=2147483648)
                self.assertNotEqual(invalid_id.returncode, 0)
                self.assertIn("positive int32", invalid_id.stdout)
                invalid_version = module_run(kubernetes_version=" ")
                self.assertNotEqual(invalid_version.returncode, 0)
                self.assertIn("Kubernetes version", invalid_version.stdout)
                flags = module_run(dns_enabled=True, cert_trust_enabled=False)
                self.assertEqual(flags.returncode, 0, flags.stdout + flags.stderr)
                self.assertIn("cannot be verified", flags.stdout + flags.stderr)
                state["projects"].clear()
                state["uncertain_create"] = True
                uncertain = module_run()
                self.assertNotEqual(uncertain.returncode, 0)
                self.assertIn("may have changed", uncertain.stdout)
                self.assertEqual(len(state["writes"]), 3)
                state["projects"].clear()
                state["uncertain_create"] = False
                state["omit_creation_detail"] = True
                unverified = module_run(kubernetes_version="1.30.5")
                self.assertNotEqual(unverified.returncode, 0)
                self.assertIn("cannot be verified", unverified.stdout)
                self.assertIn("may have changed", unverified.stdout)
                self.assertEqual(len(state["writes"]), 4)
                state["projects"].clear()
                state["omit_creation_detail"] = False
                selectors = {"cloud_credential_name": None, "cloud_credential_id": 11,
                             "access_profile_name": None, "access_profile_id": 13}
                created_ids = module_run(**selectors)
                self.assertEqual(created_ids.returncode, 0, created_ids.stdout + created_ids.stderr)
                self.assertEqual(state["writes"][-1]["cloudCredentialId"], 11)
                self.assertEqual(state["writes"][-1]["accessProfileId"], 13)
                reused_ids = module_run(**selectors)
                self.assertEqual(reused_ids.returncode, 0, reused_ids.stdout + reused_ids.stderr)
                self.assertIn('"changed": false', reused_ids.stdout)
                self.assertEqual(len(state["writes"]), 5)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


class ProjectSelectorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        basic = types.ModuleType("ansible.module_utils.basic")
        basic.AnsibleModule = None
        urls = types.ModuleType("ansible.module_utils.urls")
        urls.open_url = None
        modules = {"ansible": types.ModuleType("ansible"),
                   "ansible.module_utils": types.ModuleType("ansible.module_utils"),
                   "ansible.module_utils.basic": basic, "ansible.module_utils.urls": urls}
        path = ROOT / "collections/ansible_collections/cldr/automation/plugins/modules/ccf_project.py"
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location("ccf_project_selectors", path)
            cls.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.module)

    def test_scoped_name_and_id_selectors_across_providers(self):
        class Exit(Exception):
            def __init__(self, value):
                self.value = value

        class Failure(Exit):
            pass

        class Response:
            def __init__(self, value):
                self.value = value

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def getcode(self):
                return 200

            def read(self, _):
                return json.dumps(self.value).encode()

        for provider in ("AWS", "GOOGLE", "AZURE", "CLOUDCORE"):
            with self.subTest(provider=provider):
                state = {"projects": [], "writes": [], "locked": False, "detail_id": 13, "association": True}
                credentials = [
                    {"id": 11, "fullName": "cloud", "organizationId": 7, "cloudType": provider},
                    {"id": 12, "fullName": "other", "organizationId": 7, "cloudType": provider},
                    {"id": 99, "fullName": "elsewhere", "organizationId": 8, "cloudType": provider},
                ]
                dns_credential = {"id": 23, "providerType": "aws"}
                certificate_profile_id = 24

                def open_url(url, data=None, method=None, **_):
                    endpoint = urllib.parse.urlsplit(url).path
                    if endpoint == "/api/v1/cloudcredentials":
                        return Response([dict(item, projects=[
                            {"id": p["id"]} for p in state["projects"] if item["id"] == 11 and state["association"]
                        ]) for item in credentials])
                    if endpoint == "/api/v1/accessprofiles":
                        entries = [{"id": 13, "name": "access", "organizationId": 7,
                                    "isLocked": state["locked"]},
                                   {"id": 14, "name": "other", "organizationId": 7, "isLocked": False},
                                   {"id": 98, "name": "elsewhere", "organizationId": 8, "isLocked": False}]
                        return Response({"data": entries, "offset": 0, "totalCount": len(entries),
                                         "hasMore": False})
                    if endpoint == "/api/v1/projects" and method == "GET":
                        return Response({"data": state["projects"], "offset": 0,
                                         "totalCount": len(state["projects"]), "hasMore": False})
                    if endpoint == "/api/v1/projects" and method == "POST":
                        body = json.loads(data)
                        state["writes"].append(body)
                        state["projects"].append({"id": 42, "name": body["name"], "organizationId": 7,
                                                  "isMonitoringEnabled": body["isMonitoringEnabled"]})
                        return Response({"id": "42", "isError": False})
                    if endpoint == "/api/v1/servers/42":
                        return Response({"project": {"id": 42, "name": "team-awc", "organizationId": 7,
                                                     "accessProfileId": state["detail_id"],
                                                     "accessProfileName": "access",
                                                     "dnsCredentialId": dns_credential["id"],
                                                     "ctProfileId": certificate_profile_id}})
                    raise AssertionError((method, endpoint))

                defaults = {"api_url": "https://ccf.example.test", "action": "ensure", "organization_id": 7,
                            "name": "team-awc", "cloud_credential_name": None, "cloud_credential_id": None,
                            "access_profile_name": None, "access_profile_id": None, "monitoring": None,
                            "kubernetes_version": None, "kubernetes_profile_id": None, "alerting_profile_id": None,
                            "dns_credential_id": None, "certificate_profile_id": None, "dns_enabled": None,
                            "cert_trust_enabled": None, "access_key": "key", "secret_key": "secret",
                            "token": None, "ca_path": None}

                def run(**selectors):
                    class FakeModule:
                        params = dict(defaults, **selectors)

                        def fail_json(self, **value):
                            raise Failure(value)

                        def exit_json(self, **value):
                            raise Exit(value)

                        def warn(self, message):
                            pass

                    with patch.object(self.module, "AnsibleModule", return_value=FakeModule()), \
                         patch.object(self.module, "open_url", side_effect=open_url):
                        try:
                            self.module.main()
                        except Failure as error:
                            return False, error.value
                        except Exit as result:
                            return True, result.value
                    self.fail("module did not exit")

                ids = {"cloud_credential_id": 11, "access_profile_id": 13,
                       "dns_credential_id": dns_credential["id"], "certificate_profile_id": certificate_profile_id}
                ok, result = run(action="inspect", **ids)
                self.assertFalse(ok)
                self.assertIn("does not exist", result["msg"])
                self.assertEqual(state["writes"], [])
                for bad, message in (
                    ({"cloud_credential_id": 99}, "Cloud credential ID"),
                    ({"cloud_credential_name": "cloud", "cloud_credential_id": 12}, "name and ID do not match"),
                    ({"access_profile_id": 98}, "Access profile ID"),
                    ({"access_profile_name": "access", "access_profile_id": 14}, "name and ID do not match"),
                    ({"cloud_credential_id": 0}, "positive int32"),
                    ({"access_profile_id": 2147483648}, "positive int32"),
                    ({"cloud_credential_id": None}, "credential name or ID"),
                    ({"access_profile_id": None}, "profile name or ID"),
                ):
                    ok, result = run(**dict(ids, **bad))
                    self.assertFalse(ok, result)
                    self.assertIn(message, result["msg"])
                    self.assertEqual(state["writes"], [])
                state["locked"] = True
                ok, result = run(**ids)
                self.assertFalse(ok)
                self.assertIn("unlocked", result["msg"])
                self.assertEqual(state["writes"], [])
                state["locked"] = False
                ok, result = run(**ids)
                self.assertTrue(ok, result)
                self.assertTrue(result["changed"])
                self.assertEqual(result["cloud_credential_id"], 11)
                self.assertEqual(state["writes"][0]["cloudCredentialId"], 11)
                self.assertEqual(state["writes"][0]["accessProfileId"], 13)
                self.assertEqual(state["writes"][0]["dnsCredentialId"], dns_credential["id"])
                self.assertEqual(state["writes"][0]["certificateProfileId"], certificate_profile_id)
                ok, result = run(**ids)
                self.assertTrue(ok, result)
                self.assertFalse(result["changed"])
                ok, result = run(action="inspect", **ids)
                self.assertTrue(ok, result)
                self.assertFalse(result["changed"])
                ok, result = run(action="inspect", monitoring=False, **ids)
                self.assertFalse(ok)
                self.assertIn("monitoring does not match", result["msg"])
                self.assertEqual(len(state["writes"]), 1)
                ok, result = run(**ids, cloud_credential_name="cloud", access_profile_name="access")
                self.assertTrue(ok, result)
                self.assertFalse(result["changed"])
                state["locked"] = True
                ok, result = run(**ids)
                self.assertTrue(ok, result)
                state["detail_id"] = 14
                ok, result = run(**ids)
                self.assertFalse(ok)
                self.assertIn("access profile ID", result["msg"])
                state["detail_id"] = 13
                state["association"] = False
                ok, result = run(**ids)
                self.assertFalse(ok)
                self.assertIn("not associated", result["msg"])
                self.assertEqual(len(state["writes"]), 1)


if __name__ == "__main__":
    unittest.main()
