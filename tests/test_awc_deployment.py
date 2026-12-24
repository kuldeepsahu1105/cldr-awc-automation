import http.server
import base64
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.parse


ROOT = Path(__file__).resolve().parents[1]


class QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


class AwcDeploymentTest(unittest.TestCase):
    def test_api_defaults_to_v1_for_admin_auth_and_honors_legacy_override(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            env_file = path / "awc.env"
            env_file.write_text(
                "AWC_API_URL=https://localhost:9\n"
                "AWC_ADMIN_USERNAME=admin\nAWC_ADMIN_PASSWORD=private-password\n"
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
            env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

            def run():
                return subprocess.run(
                    ["./awc", "deploy"], cwd=ROOT, env=env, text=True, capture_output=True, timeout=40,
                )

            default = run()
            self.assertNotEqual(default.returncode, 0)
            self.assertIn("Provide AWC_DEPLOYMENT_FILE for v1 requests", default.stdout)
            env["AWC_CONSOLE_API_VERSION"] = "v0"
            alias = run()
            self.assertNotEqual(alias.returncode, 0)
            self.assertIn("Deployment preflight requires an existing AWC token or client credentials", alias.stdout)
            env["AWC_API_VERSION"] = "v1"
            override = run()
            self.assertNotEqual(override.returncode, 0)
            self.assertIn("Provide AWC_DEPLOYMENT_FILE for v1 requests", override.stdout)
            env["AWC_API_VERSION"] = "v0"
            legacy = run()
            self.assertNotEqual(legacy.returncode, 0)
            self.assertIn("Deployment preflight requires an existing AWC token or client credentials", legacy.stdout)
            env_file.write_text(env_file.read_text() + "AWC_API_VERSION=v0\n")
            env["AWC_API_VERSION"] = ""
            empty_override = run()
            self.assertNotEqual(empty_override.returncode, 0)
            self.assertIn("Provide AWC_DEPLOYMENT_FILE for v1 requests", empty_override.stdout)
            self.assertNotIn("Deployment preflight requires", empty_override.stdout)
            del env["AWC_API_VERSION"]
            env["AWC_CONSOLE_API_VERSION"] = ""
            empty_alias = run()
            self.assertNotEqual(empty_alias.returncode, 0)
            self.assertIn("Provide AWC_DEPLOYMENT_FILE for v1 requests", empty_alias.stdout)
            self.assertNotIn("Deployment preflight requires", empty_alias.stdout)
            for result in (default, alias, override, legacy, empty_override, empty_alias):
                self.assertNotIn("private-password", result.stdout + result.stderr)

    def test_deploy_rejects_non_private_variable_files(self):
        with tempfile.TemporaryDirectory() as directory:
            variables = Path(directory) / "public.yml"
            variables.write_text("awc_storage_service:\n  secret_key: private-secret\n")
            variables.chmod(0o644)
            result = subprocess.run(
                ["./awc", "deploy", "--vars", str(variables)],
                cwd=ROOT, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("owner-only file", result.stderr)
            self.assertNotIn("private-secret", result.stdout + result.stderr)

    def test_module_requires_version_specific_deployment_input(self):
        with tempfile.TemporaryDirectory() as directory:
            playbook = Path(directory) / "module-ensure.yml"
            playbook.write_text(
                "---\n"
                "- hosts: localhost\n"
                "  gather_facts: false\n"
                "  tasks:\n"
                "    - cldr.automation.awc_blueprint_deployment:\n"
                "        api_url: https://127.0.0.1:9\n"
                "        action: ensure\n"
                "        api_version: v1\n"
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
            env["ANSIBLE_LOCAL_TEMP"] = str(Path(directory) / "ansible-tmp")
            result = subprocess.run(
                ["ansible-playbook", "-i", "inventory/hosts.yml", str(playbook)],
                cwd=ROOT, env=env, text=True, capture_output=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Provide a JSON v1 deployment request file", result.stdout)
            self.assertNotIn("request failed", result.stdout)

    def test_v1_list_create_reuse_preflight_and_check_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {
                "deployments": [{"blueprint_deployment_id": 17, "service_name": "team-cdf",
                                 "blueprint_name": "cdf", "blueprint_version": "1.0", "status": "deployed",
                                 "created_at": "2026-01-01T00:00:00Z"}],
                "requests": [], "writes": [], "incomplete": False,
                "preflight_valid": True, "preflights": 0, "create_posts": 0,
                "invalid_acceptance": False,
            }

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value, status=200):
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(value).encode())

                def authorized(self):
                    if self.headers.get("Authorization") == "Bearer private-token":
                        return True
                    self.send_error(401)
                    return False

                def do_GET(self):
                    if not self.authorized():
                        return
                    parsed = urllib.parse.urlparse(self.path)
                    state["requests"].append(("GET", parsed.path))
                    query = urllib.parse.parse_qs(parsed.query)
                    offset = int(query["offset"][0])
                    if parsed.path == "/api/v1/console/blueprints":
                        items = [{"blueprint_id": 8, "name": "cdf",
                                  "versions": [{"blueprint_version_id": 10, "version": "1.0"}]}]
                    elif parsed.path == "/api/v1/console/blueprint-deployments":
                        items = state["deployments"]
                    else:
                        self.send_error(404)
                        return
                    data = [] if state["incomplete"] else items[offset:offset + 1]
                    self.respond({"data": data, "pagination": {"offset": offset, "limit": 100, "total": len(items)}})

                def do_POST(self):
                    if not self.authorized():
                        return
                    parsed = urllib.parse.urlparse(self.path)
                    state["requests"].append(("POST", parsed.path))
                    if parsed.path != "/api/v1/console/blueprint-deployments":
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    if urllib.parse.parse_qs(parsed.query).get("dry_run") == ["true"]:
                        state["preflights"] += 1
                        self.respond({"valid": state["preflight_valid"], "errors": [] if state["preflight_valid"]
                                      else ["Insufficient capacity"]})
                        return
                    state["create_posts"] += 1
                    state["writes"].append(body)
                    item = {"blueprint_deployment_id": 18, "service_name": body["name"],
                            "blueprint_name": "cdf", "blueprint_version": "1.0", "status": "deployed",
                            "created_at": "2026-01-01T00:00:00Z"}
                    state["deployments"].append(item)
                    self.respond({"message": "accepted"} if state["invalid_acceptance"] else item, 202)

                def log_message(self, *_):
                    pass

            server = QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                deployment_file = path / "deployment.json"
                desired = {"name": "integration-cdf", "blueprint_version_id": 10,
                           "deploy_target": "existing_cluster", "target_cluster_id": "cluster-001"}
                deployment_file.write_text(json.dumps(desired))
                env_file = path / "awc.env"
                env_file.write_text(
                    f"AWC_API_URL=https://localhost:{server.server_port}\n"
                    f"AWC_CA_FILE={cert}\nAWC_TOKEN=private-token\nAWC_DEPLOYMENT_FILE={deployment_file}\n"
                )
                env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
                module_playbook = path / "deploy-module.yml"
                module_playbook.write_text(
                    "---\n"
                    "- hosts: localhost\n"
                    "  connection: local\n"
                    "  gather_facts: false\n"
                    "  tasks:\n"
                    "    - cldr.automation.awc_blueprint_deployment:\n"
                    f"        api_url: https://localhost:{server.server_port}\n"
                    "        token: private-token\n"
                    "        api_version: v1\n"
                    f"        ca_path: {cert}\n"
                    f"        deployment_file: {deployment_file}\n"
                    "        poll_interval: 1\n"
                    "        poll_timeout: 2\n"
                )

                def run(*args):
                    return subprocess.run(args, cwd=ROOT, env=env, text=True, capture_output=True)

                module_command = ("ansible-playbook", "-i", "inventory/hosts.yml", str(module_playbook))
                listed = run("./awc", "services")
                self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
                self.assertIn("team-cdf", listed.stdout)
                listed_alias = run("./awc", "list")
                self.assertEqual(listed_alias.returncode, 0, listed_alias.stdout + listed_alias.stderr)
                self.assertIn("team-cdf", listed_alias.stdout)
                env_file.write_text(
                    f"AWC_API_URL=https://localhost:{server.server_port}\n"
                    f"AWC_CA_FILE={cert}\nAWC_DEPLOYMENT_FILE={deployment_file}\n"
                )
                env["AWC_TOKEN"] = "private-token"
                listed_with_environment_token = run("./awc", "services")
                self.assertEqual(
                    listed_with_environment_token.returncode, 0,
                    listed_with_environment_token.stdout + listed_with_environment_token.stderr,
                )
                self.assertIn("team-cdf", listed_with_environment_token.stdout)
                deployed = run(*module_command)
                self.assertEqual(deployed.returncode, 0, deployed.stdout + deployed.stderr)
                self.assertEqual(len(state["writes"]), 1)
                self.assertEqual(state["writes"][0], desired)
                self.assertEqual(state["preflights"], 1)
                self.assertEqual(state["create_posts"], 1)
                reused = run(*module_command)
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(len(state["writes"]), 1)
                self.assertEqual(state["preflights"], 1)

                inline = module_playbook.read_text().replace(
                    f"        deployment_file: {deployment_file}\n",
                    "        deployment:\n"
                    "          name: integration-cdf\n"
                    "          blueprint_version_id: 10\n"
                    "          deploy_target: existing_cluster\n"
                    "          target_cluster_id: cluster-001\n"
                    "        expected_blueprint_name: cdf\n",
                )
                module_playbook.write_text(inline)
                inline_reuse = run(*module_command)
                self.assertEqual(inline_reuse.returncode, 0, inline_reuse.stdout + inline_reuse.stderr)
                self.assertEqual(len(state["writes"]), 1)
                module_playbook.write_text(inline.replace("expected_blueprint_name: cdf",
                                                          "expected_blueprint_name: other"))
                mismatch = run(*module_command)
                self.assertNotEqual(mismatch.returncode, 0)
                self.assertIn("different blueprint", mismatch.stdout)
                self.assertEqual(len(state["writes"]), 1)
                module_playbook.write_text(inline.replace(
                    "        expected_blueprint_name: cdf\n",
                    "        expected_blueprint_name: cdf\n        expected_deployment_id: 17\n",
                ))
                wrong_id = run(*module_command)
                self.assertNotEqual(wrong_id.returncode, 0)
                self.assertIn("platform registry ID", wrong_id.stdout)
                self.assertEqual(len(state["writes"]), 1)
                module_playbook.write_text(inline.replace(
                    "        expected_blueprint_name: cdf\n",
                    "        expected_blueprint_name: cdf\n        expected_deployment_id: 18\n",
                ))
                right_id = run(*module_command)
                self.assertEqual(right_id.returncode, 0, right_id.stdout + right_id.stderr)
                self.assertEqual(len(state["writes"]), 1)
                module_playbook.write_text(inline.replace(
                    "        deployment:\n",
                    f"        deployment_file: {deployment_file}\n        deployment:\n",
                ))
                conflict = run(*module_command)
                self.assertNotEqual(conflict.returncode, 0)
                self.assertIn("not both", conflict.stdout)
                module_playbook.write_text(inline.replace(
                    "        deployment:\n"
                    "          name: integration-cdf\n"
                    "          blueprint_version_id: 10\n"
                    "          deploy_target: existing_cluster\n"
                    "          target_cluster_id: cluster-001\n"
                    "        expected_blueprint_name: cdf\n",
                    f"        deployment_file: {deployment_file}\n",
                ))

                check_request = dict(desired, name="check-cdf")
                deployment_file.write_text(json.dumps(check_request))
                check_mode = run(*module_command, "--check")
                self.assertEqual(check_mode.returncode, 0, check_mode.stdout + check_mode.stderr)
                self.assertIn("changed=1", check_mode.stdout)
                self.assertEqual(len(state["writes"]), 1)

                state["preflight_valid"] = False
                invalid_request = dict(desired, name="invalid-cdf")
                deployment_file.write_text(json.dumps(invalid_request))
                invalid = run(*module_command)
                self.assertNotEqual(invalid.returncode, 0)
                self.assertIn("1 validation error", invalid.stdout)
                self.assertEqual(len(state["writes"]), 1)
                self.assertEqual(state["create_posts"], 1)

                state["preflight_valid"] = True
                state["invalid_acceptance"] = True
                malformed_request = dict(desired, name="malformed-response-cdf")
                deployment_file.write_text(json.dumps(malformed_request))
                malformed = run(*module_command)
                self.assertNotEqual(malformed.returncode, 0)
                self.assertIn("invalid v1 deployment acceptance", malformed.stdout)
                self.assertIn("inspect deployments before retrying", malformed.stdout)
                self.assertEqual(len(state["writes"]), 2)
                for result in (listed, listed_alias, listed_with_environment_token, deployed, reused, check_mode, invalid, malformed):
                    self.assertNotIn("private-token", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_default_deploy_blocks_missing_read_only_prerequisites_before_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            deployment_file = path / "deployment.json"
            deployment_file.write_text(json.dumps({
                "name": "integration-cdf",
                "blueprint_version_id": 10,
                "deploy_target": "existing_cluster",
                "target_cluster_id": "cluster-1",
            }))
            env_file = path / "awc.env"
            env_file.write_text(
                "AWC_API_URL=https://127.0.0.1:9\n"
                "AWC_API_VERSION=v1\nAWC_TOKEN=private-token\n"
                f"AWC_DEPLOYMENT_FILE={deployment_file}\n"
            )
            variables = path / "storage.yml"
            variables.write_text(
                "awc_workload_identity_kubeconfig_path: /path/does/not/exist\n"
                "awc_storage_service:\n"
                "  name: team-storage\n"
                "  endpoint: https://s3.example.test\n"
                "  region: region-a\n"
                "  access_key: private-storage-key\n"
                "  secret_key: private-storage-secret\n"
            )
            variables.chmod(0o600)
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("AWC_", "CCF_"))}
            env.update(
                AWC_ENV_FILE=str(env_file),
                ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"),
            )
            result = subprocess.run(
                ["./awc", "deploy", "--vars", str(variables)],
                cwd=ROOT, env=env, text=True, capture_output=True, timeout=60,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("readable regular file", result.stdout)
            self.assertNotIn("request failed", result.stdout)
            self.assertNotIn("private-token", result.stdout + result.stderr)
            self.assertNotIn("private-storage-key", result.stdout + result.stderr)
            self.assertNotIn("private-storage-secret", result.stdout + result.stderr)

    def test_v0_admin_auth_deploys_from_marketplace_and_reuses_exact_name(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"calls": [], "deployments": [], "deployed": False, "request": None,
                     "key_failure": False, "token_failure": False}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value, status=200):
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(value).encode())

                def authorized(self):
                    if self.headers.get("Authorization") == "Bearer access-token":
                        return True
                    self.send_error(401)
                    return False

                def do_GET(self):
                    parsed = urllib.parse.urlparse(self.path)
                    state["calls"].append(("GET", parsed.path))
                    if parsed.path == "/":
                        self.send_response(302)
                        self.send_header("Location", "/sso")
                        self.end_headers()
                    elif parsed.path == "/api/v0/console/blueprints":
                        if self.authorized():
                            self.respond([{"blueprintId": 7, "name": "cai"}])
                    elif parsed.path == "/api/v0/console/blueprints/7":
                        if self.authorized():
                            self.respond({"latestBlueprintVersionId": 71,
                                          "versions": [{"blueprintVersionId": 71, "version": "1.57.0"}]})
                    elif parsed.path == "/api/v0/console/blueprint-deployments":
                        if self.authorized():
                            self.respond(state["deployments"])
                    elif parsed.path == "/api/v0/console/clusters":
                        if self.authorized():
                            self.respond([])
                    else:
                        self.send_error(404)

                def do_POST(self):
                    parsed = urllib.parse.urlparse(self.path)
                    state["calls"].append(("POST", parsed.path))
                    body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                    if parsed.path == "/sso":
                        expected = "Basic " + base64.b64encode(b"admin:private-password").decode()
                        if self.headers.get("Authorization") != expected:
                            self.send_error(401)
                            return
                        self.send_response(302)
                        self.send_header("Location", "/home")
                        self.send_header("Set-Cookie", "hadoop-jwt=session-cookie; Path=/; HttpOnly")
                        self.end_headers()
                    elif parsed.path == "/api/v0/auth/access-keys/credentials":
                        if self.headers.get("Cookie") != "hadoop-jwt=session-cookie":
                            self.send_error(401)
                            return
                        state["access_key_description"] = json.loads(body).get("description")
                        if state["key_failure"]:
                            self.send_error(500)
                            return
                        self.respond({"client_id": "client-id", "client_secret": "client-secret"}, 201)
                    elif parsed.path == "/api/v0/auth/access-keys/token":
                        expected = "Basic " + base64.b64encode(b"client-id:client-secret").decode()
                        if (self.headers.get("Authorization") != expected
                                or urllib.parse.parse_qs(body.decode()) != {"grant_type": ["client_credentials"]}):
                            self.send_error(401)
                            return
                        if state["token_failure"]:
                            self.send_error(503)
                            return
                        self.respond({"access_token": "access-token"})
                    elif parsed.path == "/api/v0/console/deployApp":
                        if not self.authorized():
                            return
                        request = json.loads(body)
                        state["request"] = request
                        state["deployed"] = True
                        state["deployments"] = [{
                            "serviceName": request["experienceName"],
                            "clusterName": request["clusterName"],
                            "appId": request["appId"],
                            "version": request.get("version"),
                            "status": "deployed",
                        }]
                        self.respond({
                            "clusterId": "cluster-001",
                            "deployments": [{"instanceName": "cai", "deploymentId": "deployment-001"}],
                            "status": "Pending",
                            "message": "Deployment initiated successfully",
                        }, 202)
                    else:
                        self.send_error(404)

                def log_message(self, *_):
                    pass

            server = QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env_file = path / "awc.env"
                env_file.write_text(
                    f"AWC_API_URL=https://localhost:{server.server_port}\n"
                    f"AWC_API_VERSION=v0\nAWC_CA_FILE={cert}\n"
                    "AWC_ADMIN_USERNAME=admin\nAWC_ADMIN_PASSWORD=private-password\n"
                )
                env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"),
                           AWC_CREDENTIAL_HOME=os.path.realpath(path))
                module_playbook = path / "deploy-v0-module.yml"
                module_playbook.write_text(
                    "---\n"
                    "- hosts: localhost\n"
                    "  connection: local\n"
                    "  gather_facts: false\n"
                    "  tasks:\n"
                    "    - cldr.automation.awc_blueprint_deployment:\n"
                    f"        api_url: https://localhost:{server.server_port}\n"
                    "        api_version: v0\n"
                    "        admin_username: admin\n"
                    "        admin_password: private-password\n"
                    f"        ca_path: {cert}\n"
                    "        app_name: cai\n"
                    "        access_key_description: Ansible automation key\n"
                    "        deployment:\n"
                    "          cloudCredentialName: 'AWS : team-aws'\n"
                    "          experienceName: integration-cai\n"
                    "          clusterName: integration-cai-cluster\n"
                    "          cidr: ''\n"
                    "          hardwareTier: default\n"
                    "          aceInstanceInfo:\n"
                    "            cai:\n"
                    "              oauth2CaCrtBase64: dGVzdC1jZXJ0\n"
                    "          engineVersions: {cai: '1.6.0'}\n"
                    "          clusterConfig:\n"
                    "            kubernetesVersion: ''\n"
                    "            bastionNode: {flavor: t3.medium, diskSize: 30}\n"
                    "            masterNodeGroups:\n"
                    "              - {name: master, flavor: m6i.large, count: 1, diskSize: 50}\n"
                    "            workerNodeGroups:\n"
                    "              - {name: workers, flavor: m6i.large, count: 2, diskSize: 100}\n"
                )
                def run_module():
                    return subprocess.run(
                        ["ansible-playbook", "-i", "inventory/hosts.yml", str(module_playbook)],
                        cwd=ROOT, env=env, text=True, capture_output=True,
                    )

                deployed = run_module()
                self.assertEqual(deployed.returncode, 0, deployed.stdout + deployed.stderr)
                self.assertTrue(state["deployed"])
                self.assertEqual(state["request"]["cloudCredentialName"], "AWS : team-aws")
                self.assertEqual(state["request"]["appId"], 71)
                self.assertEqual(state["request"]["version"], "1.57.0")
                self.assertEqual(state["request"]["experienceName"], "integration-cai")
                self.assertEqual(state["request"]["clusterName"], "integration-cai-cluster")
                self.assertEqual(state["request"]["clusterConfig"]["workerNodeGroups"], [
                    {"name": "workers", "flavor": "m6i.large", "count": 2, "diskSize": 100},
                ])
                self.assertTrue(state["request"]["aceInstanceInfo"]["cai"]["oauth2CaCrtBase64"])
                deploy_count = sum(path == "/api/v0/console/deployApp" for _, path in state["calls"])
                self.assertEqual(deploy_count, 1)

                listed = subprocess.run(
                    ["./awc", "services"], cwd=ROOT, env=env, text=True, capture_output=True,
                )
                self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
                self.assertIn("integration-cai", listed.stdout)
                self.assertIn(("POST", "/api/v0/auth/access-keys/credentials"), state["calls"])
                self.assertIn(("POST", "/api/v0/auth/access-keys/token"), state["calls"])
                self.assertIn(("GET", "/api/v0/console/blueprint-deployments"), state["calls"])
                self.assertEqual(state["access_key_description"], "Ansible automation key")
                reused = run_module()
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(
                    sum(path == "/api/v0/console/deployApp" for _, path in state["calls"]), 1,
                )
                self.assertEqual(
                    sum(path == "/api/v0/console/blueprints" for _, path in state["calls"]), 1,
                )
                teardown_args = json.dumps({
                    "api_url": f"https://LOCALHOST:{server.server_port}", "ca_path": str(cert),
                    "admin_username": "admin", "admin_password": "private-password", "cluster_name": "absent",
                })
                shared = subprocess.run(
                    ["ansible", "localhost", "-i", "localhost,", "-c", "local",
                     "-m", "cldr.automation.awc_app_teardown", "-a", teardown_args],
                    cwd=ROOT, env=env, text=True, capture_output=True,
                )
                self.assertEqual(shared.returncode, 0, shared.stdout + shared.stderr)
                self.assertEqual(sum(call == ("POST", "/api/v0/auth/access-keys/credentials")
                                     for call in state["calls"]), 1)
                stored = list((path / ".cldr-awc-automation" / "access-keys").glob("*.json"))
                self.assertEqual(len(stored), 1)
                self.assertEqual(stored[0].stat().st_mode & 0o777, 0o600)
                check = subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", str(module_playbook), "--check"],
                    cwd=ROOT, env=env, text=True, capture_output=True,
                )
                self.assertNotEqual(check.returncode, 0)
                self.assertIn("Check mode cannot provision", check.stdout)
                uncertain_home = path / "uncertain-home"
                uncertain_home.mkdir(mode=0o700)
                failed_env = dict(env, AWC_CREDENTIAL_HOME=os.path.realpath(uncertain_home))
                state["key_failure"] = True
                first_failure = subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", str(module_playbook)],
                    cwd=ROOT, env=failed_env, text=True, capture_output=True,
                )
                self.assertNotEqual(first_failure.returncode, 0)
                calls_after_failure = sum(call == ("POST", "/api/v0/auth/access-keys/credentials")
                                          for call in state["calls"])
                state["key_failure"] = False
                retried = subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", str(module_playbook)],
                    cwd=ROOT, env=failed_env, text=True, capture_output=True,
                )
                self.assertNotEqual(retried.returncode, 0)
                self.assertIn("uncertain", retried.stdout)
                self.assertEqual(sum(call == ("POST", "/api/v0/auth/access-keys/credentials")
                                     for call in state["calls"]), calls_after_failure)
                token_home = path / "token-home"
                token_home.mkdir(mode=0o700)
                token_env = dict(env, AWC_CREDENTIAL_HOME=os.path.realpath(token_home))
                state["token_failure"] = True
                token_failure = subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", str(module_playbook)],
                    cwd=ROOT, env=token_env, text=True, capture_output=True,
                )
                self.assertNotEqual(token_failure.returncode, 0)
                calls_after_token_failure = sum(call == ("POST", "/api/v0/auth/access-keys/credentials")
                                                for call in state["calls"])
                state["token_failure"] = False
                token_retry = subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", str(module_playbook)],
                    cwd=ROOT, env=token_env, text=True, capture_output=True,
                )
                self.assertEqual(token_retry.returncode, 0, token_retry.stdout + token_retry.stderr)
                self.assertEqual(sum(call == ("POST", "/api/v0/auth/access-keys/credentials")
                                     for call in state["calls"]), calls_after_token_failure)
                for result in (deployed, listed, reused, shared, check, first_failure, retried,
                               token_failure, token_retry):
                    self.assertNotIn("private-password", result.stdout + result.stderr)
                    self.assertNotIn("client-secret", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
