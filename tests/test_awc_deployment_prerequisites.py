import http.server
import hashlib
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


class AwcDeploymentPrerequisitesTest(unittest.TestCase):
    def test_collection_requires_existing_hub_before_deployment(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local",
                 str(ROOT / "playbooks/manage-awc-data-service-deployment.yml"),
                 "-e", json.dumps({
                     "awc_collect_workload_kubeconfigs": True,
                     "awc_workload_identity_kubeconfig_path": str(Path(directory) / "missing.yaml"),
                 })],
                cwd=ROOT, text=True, capture_output=True, timeout=30,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Supply an existing regular AWC hub kubeconfig", result.stdout)
            self.assertNotIn("Register or resume AWC platform storage", result.stdout)

    def test_opt_in_vault_waits_for_other_preflights(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"calls": [], "secret": False, "valid": True, "complete": False, "deployed": False,
                     "change": None, "count": 3, "dry_bodies": []}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, status, value):
                    payload = json.dumps(value).encode()
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def do_GET(self):
                    route = urllib.parse.urlsplit(self.path).path
                    state["calls"].append(("GET", route))
                    if self.headers.get("Authorization") != "Bearer private-token":
                        return self.respond(401, {})
                    if route == "/api/v1/auth/idp/status":
                        return self.respond(200, {"configured": True})
                    if route == "/api/v1/auth/idp/search":
                        return self.respond(200, {"query": "admins", "results": [
                            {"member_id": "admins", "member_type": "group", "display_name": "Admins"}]})
                    if route == "/api/v1/auth/me":
                        return self.respond(200, {"username": "admin", "roles": []})
                    if route == "/api/v1/console/clusters":
                        return self.respond(200, {})
                    if route == "/api/v1/console/blueprint-deployments":
                        data = ([{"blueprint_deployment_id": 7, "service_name": "team-cdf",
                                  "blueprint_name": "cdf", "blueprint_version": "1.0", "status": "deployed",
                                  "created_at": "2026-01-01T00:00:00Z"}] if state["deployed"] else [])
                        return self.respond(200, {"data": data, "pagination": {"limit": 100, "offset": 0, "total": len(data)}})
                    if route == "/api/v1/console/blueprints/8":
                        return self.respond(200, {"blueprint_id": 8, "name": "cdf",
                                                  "versions": [{"blueprint_version_id": 10}]})
                    if route == "/api/v1/console/blueprints/8/versions/10":
                        return self.respond(200, {
                            "blueprint_id": 8, "blueprint_version_id": 10,
                            "engines": [{"name": "cdf"}],
                            "hardware_tiers": [{"name": "default", "cluster": {"node_groups": [
                                {"id": "workers", "category": "worker",
                                 "node_count": {"minimum": 1, "default": state["count"]},
                                 "storage": {"disk": {"minimum": "50Gi", "default": "80Gi"}}},
                            ]}}],
                        })
                    if route == "/api/v1/console/engine-deployments":
                        data = [{"engine_deployment_id": 21, "instance_name": "cdf-instance", "engine_type": "cdf",
                                 "role_scope": "team-cdf", "status": "deployed",
                                 "blueprints": [{"blueprint_deployment_id": 7}]}]
                        return self.respond(200, {"data": data, "pagination": {"limit": 100, "offset": 0, "total": 1}})
                    if route == "/api/v1/auth/roles":
                        data = [{"id": "role-1", "name": "cdf-admin", "scope": "team-cdf"}]
                        return self.respond(200, {"data": data, "pagination": {"limit": 100, "offset": 0, "total": 1}})
                    if route == "/api/v1/secret-service/secrets":
                        data = [{"name": "team-vault-secret-test", "owned": True}] if state["secret"] else []
                        return self.respond(200, {"data": data, "pagination": {"limit": 50, "offset": 0, "total": len(data)}})
                    self.respond(404, {})

                def do_PUT(self):
                    state["calls"].append(("PUT", self.path))
                    self.rfile.read(int(self.headers["Content-Length"]))
                    self.respond(200, {})

                def do_POST(self):
                    route = urllib.parse.urlsplit(self.path)
                    state["calls"].append(("POST", self.path))
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    if route.path == "/api/v1/console/blueprint-deployments":
                        if urllib.parse.parse_qs(route.query).get("dry_run") == ["true"]:
                            state["dry_bodies"].append(body)
                            return self.respond(200, {"valid": state["valid"], "errors": [] if state["valid"] else ["invalid"]})
                        state["deployed"] = True
                        return self.respond(202, {"blueprint_deployment_id": 7, "service_name": body["name"],
                                                  "blueprint_name": "cdf", "status": "deployed",
                                                  "created_at": "2026-01-01T00:00:00Z"})
                    if route.path == "/api/v1/secret-service/secrets":
                        state["secret"] = True
                        return self.respond(201, {"name": body["name"]})
                    if route.path == "/api/v1/console/storage-services":
                        if not state["complete"]:
                            return self.respond(422, {"code": "TEST_REJECTED"})
                        if state["change"] == "metadata":
                            state["count"] = 4
                        elif state["change"] == "request":
                            updated = json.loads(deployment.read_text())
                            updated["cluster_config"]["worker_node_groups"][0]["count"] = 9
                            deployment.write_text(json.dumps(updated))
                        elif state["change"] == "secret":
                            updated = json.loads(deployment.read_text())
                            updated["extra_config"]["password"] = "updated-payload-secret"
                            deployment.write_text(json.dumps(updated))
                        elif state["change"] == "disappear":
                            state["deployed"] = False
                        return self.respond(201, {"id": "storage-1", "name": "team-storage",
                                                  "endpoint": "https://s3.example.test", "region": "region-a",
                                                  "phase": "Ready"})
                    if route.path == "/api/v1/auth/roles/role-1/members":
                        return self.respond(201, {"id": "membership-1", **body})
                    self.respond(404, {})

                def log_message(self, *_):
                    pass

            server = QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            journal_dir = path / "journal"
            journal_dir.mkdir(mode=0o700)
            deployment = path / "deployment.json"
            deployment.write_text(json.dumps({"name": "team-cdf", "blueprint_version_id": 10,
                                              "deploy_target": "existing_cluster", "target_cluster_id": "cluster-1"}))
            variables = {
                "awc_deployment_action": "ensure",
                "awc_settings": {"api_url": f"https://localhost:{server.server_port}", "token": "private-token",
                                 "client_id": "", "client_secret": "", "admin_username": "", "admin_password": "",
                                 "ca_file": str(cert), "api_version": "v1", "deployment_file": str(deployment)},
                "awc_vault_test_secret_prefix": "team",
                "awc_identity_probe_member": "admins",
                "awc_identity_probe_type": "group",
                "awc_vault_backend": {"address": "https://vault.example.com:8200",
                                      "admin_token": "private-vault-token", "ca_pem": cert.read_text()},
                "awc_vault_journal_path": str(journal_dir / "state.json"),
                "awc_vault_initial_connect": True,
                "awc_storage_service": {"name": "team-storage", "endpoint": "https://s3.example.test",
                                        "region": "region-a", "access_key": "private-key", "secret_key": "private-secret"},
            }
            variables_path = path / "private.json"
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
            env["ANSIBLE_LOCAL_TEMP"] = str(path / "ansible-tmp")

            def run(*extra, start="Verify existing Vault and identity prerequisites without writes"):
                variables_path.write_text(json.dumps(variables))
                variables_path.chmod(0o600)
                result = subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", "playbooks/manage-awc-data-service-deployment.yml",
                     "--start-at-task", start,
                     "-e", "@" + str(variables_path), *extra],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=60,
                )
                for secret in ("private-token", "private-vault-token", "private-key", "private-secret", "payload-secret"):
                    self.assertNotIn(secret, result.stdout + result.stderr)
                return result

            def writes():
                return [item for item in state["calls"] if item[0] == "PUT"
                        or (item[0] == "POST" and "dry_run=true" not in item[1])]

            try:
                default = run()
                self.assertNotEqual(default.returncode, 0)
                self.assertEqual(writes(), [])

                variables["awc_vault_manage"] = True
                variables["awc_storage_service"]["endpoint"] = "http://insecure.example"
                invalid_storage = run()
                self.assertNotEqual(invalid_storage.returncode, 0)
                self.assertEqual(writes(), [])
                variables["awc_storage_service"]["endpoint"] = "https://s3.example.test"
                variables["awc_application_role_policy"] = {"admin": {"roles": ["INVALID"]}}
                invalid_roles = run()
                self.assertNotEqual(invalid_roles.returncode, 0)
                self.assertEqual(writes(), [])
                del variables["awc_application_role_policy"]
                variables["awc_deployment_poll_interval"] = 0
                invalid_poll_interval = run()
                self.assertNotEqual(invalid_poll_interval.returncode, 0)
                self.assertIn("poll_interval must be positive", invalid_poll_interval.stdout)
                self.assertEqual(writes(), [])
                invalid_final_interval = run(start="List or deploy AWC data services")
                self.assertNotEqual(invalid_final_interval.returncode, 0)
                self.assertIn("poll_interval must be positive", invalid_final_interval.stdout)
                self.assertEqual(writes(), [])
                variables["awc_deployment_poll_interval"] = 1
                variables["awc_deployment_poll_timeout"] = -1
                invalid_poll_timeout = run()
                self.assertNotEqual(invalid_poll_timeout.returncode, 0)
                self.assertIn("poll_timeout cannot be negative", invalid_poll_timeout.stdout)
                self.assertEqual(writes(), [])
                invalid_final_timeout = run(start="List or deploy AWC data services")
                self.assertNotEqual(invalid_final_timeout.returncode, 0)
                self.assertIn("poll_timeout cannot be negative", invalid_final_timeout.stdout)
                self.assertEqual(writes(), [])
                variables["awc_deployment_poll_timeout"] = 2
                state["valid"] = False
                invalid_deployment = run()
                self.assertNotEqual(invalid_deployment.returncode, 0)
                self.assertEqual(writes(), [])
                state["valid"] = True
                variables["awc_vault_backend"]["ca_pem"] = "not-a-certificate"
                invalid_vault = run()
                self.assertNotEqual(invalid_vault.returncode, 0)
                self.assertEqual(writes(), [])
                variables["awc_vault_backend"]["ca_pem"] = cert.read_text()
                variables["awc_vault_initial_connect"] = False
                unapproved_vault = run()
                self.assertNotEqual(unapproved_vault.returncode, 0)
                self.assertEqual(writes(), [])
                variables["awc_vault_initial_connect"] = True

                checked = run("--check")
                self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
                self.assertEqual(writes(), [])
                self.assertFalse((journal_dir / "state.json").exists())

                state["calls"].clear()
                submitted = run()
                self.assertNotEqual(submitted.returncode, 0)
                self.assertIn("storage registration failed", submitted.stdout)
                self.assertEqual(writes(), [
                    ("PUT", "/api/v1/secret-service/config/backend"),
                    ("POST", "/api/v1/secret-service/secrets"),
                    ("POST", "/api/v1/console/storage-services"),
                ])
                dry_run_index = next(i for i, call in enumerate(state["calls"]) if "dry_run=true" in call[1])
                vault_index = next(i for i, call in enumerate(state["calls"]) if call[0] == "PUT")
                self.assertLess(dry_run_index, vault_index)

                state.update(complete=True, calls=[])
                variables["awc_application_role_policy"] = {
                    "admin": {"users": ["admin"], "groups": [], "roles": ["cdf-admin"]},
                    "nonadmin": {"users": [], "groups": [], "roles": []},
                }
                auto_request = {
                    "name": "team-cdf", "blueprint_version_id": 10, "deploy_target": "new_cluster",
                    "hardware_tier": "default", "extra_config": {"password": "payload-secret"},
                    "cluster_config": {"worker_node_groups": [
                        {"name": "workers", "count": "auto", "disk_size": "auto", "flavor": "example.large"},
                    ]},
                }
                variables["awc_sizing_blueprint_id"] = 8
                for change in ("metadata", "request", "secret"):
                    deployment.write_text(json.dumps(auto_request))
                    state.update(change=change, count=3, calls=[], dry_bodies=[])
                    rejected = run("-vv")
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertIn("differs from the validated preflight", rejected.stdout)
                    self.assertIn("example.large", rejected.stdout)
                    self.assertFalse(state["deployed"])
                    self.assertEqual(len([call for call in state["calls"] if "dry_run=true" in call[1]]), 1)
                    self.assertNotIn(("POST", "/api/v1/console/blueprint-deployments"), writes())
                    fingerprint = hashlib.sha256(json.dumps(
                        state["dry_bodies"][0], sort_keys=True, separators=(",", ":"), ensure_ascii=True
                    ).encode("utf-8")).hexdigest()
                    self.assertNotIn(fingerprint, rejected.stdout + rejected.stderr)
                state.update(change="disappear", deployed=True, count=3, calls=[], dry_bodies=[])
                deployment.write_text(json.dumps(auto_request))
                disappeared = run()
                self.assertNotEqual(disappeared.returncode, 0)
                self.assertIn("differs from the validated preflight", disappeared.stdout)
                self.assertNotIn(("POST", "/api/v1/console/blueprint-deployments"), writes())
                state.update(change=None, count=3, calls=[])
                deployment.write_text(json.dumps(auto_request))
                completed = run()
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                self.assertEqual(len([call for call in state["calls"] if "dry_run=true" in call[1]]), 2)
                self.assertEqual(writes(), [
                    ("POST", "/api/v1/console/storage-services"),
                    ("POST", "/api/v1/console/blueprint-deployments"),
                    ("POST", "/api/v1/auth/roles/role-1/members?scope=team-cdf"),
                ])
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_read_only_vault_and_identity_preflight(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"calls": [], "idp_configured": True, "owned": True, "secret_present": True}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value):
                    payload = json.dumps(value).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def authorized(self):
                    if self.headers.get("Authorization") == "Bearer private-token":
                        return True
                    self.send_error(401)
                    return False

                def do_GET(self):
                    if not self.authorized():
                        return
                    parsed = urllib.parse.urlparse(self.path)
                    state["calls"].append(("GET", parsed.path))
                    if parsed.path == "/api/v1/auth/idp/status":
                        self.respond({"configured": state["idp_configured"]})
                    elif parsed.path == "/api/v1/auth/idp/search":
                        query = urllib.parse.parse_qs(parsed.query)
                        self.respond({
                            "query": query.get("q", [""])[0],
                            "results": [{
                                "member_id": "admins",
                                "member_type": "group",
                                "display_name": "Administrators",
                            }] if state["idp_configured"] else [],
                        })
                    elif parsed.path == "/api/v1/secret-service/secrets":
                        query = urllib.parse.parse_qs(parsed.query)
                        if query.get("include_shared") != ["true"]:
                            self.send_error(400)
                            return
                        data = [{
                            "name": "team-vault-secret-test",
                            "owned": state["owned"],
                        }] if state["secret_present"] else []
                        self.respond({
                            "data": data,
                            "pagination": {"limit": 50, "offset": 0, "total": len(data)},
                        })
                    else:
                        self.send_error(404)

                def do_POST(self):
                    state["calls"].append(("POST", self.path))
                    self.send_error(405)

                def log_message(self, *_):
                    pass

            server = QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            playbook = path / "preflight.yml"
            playbook.write_text(
                "---\n"
                "- hosts: localhost\n"
                "  connection: local\n"
                "  gather_facts: false\n"
                "  tasks:\n"
                "    - cldr.automation.awc_deployment_prerequisites:\n"
                f"        api_url: https://localhost:{server.server_port}\n"
                "        token: private-token\n"
                f"        ca_path: {cert}\n"
                "        vault_test_secret_prefix: team\n"
                "        identity_probe: admins\n"
                "        identity_probe_type: group\n"
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
            env["ANSIBLE_LOCAL_TEMP"] = str(path / "ansible-tmp")

            def run():
                return subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", str(playbook)],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=30,
                )

            try:
                passed = run()
                self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
                self.assertIn("changed=0", passed.stdout)
                self.assertEqual(state["calls"], [
                    ("GET", "/api/v1/auth/idp/status"),
                    ("GET", "/api/v1/auth/idp/search"),
                    ("GET", "/api/v1/secret-service/secrets"),
                ])

                state["calls"].clear()
                state["idp_configured"] = False
                missing_idp = run()
                self.assertNotEqual(missing_idp.returncode, 0)
                self.assertIn("no configured default identity provider", missing_idp.stdout)
                self.assertEqual(state["calls"], [("GET", "/api/v1/auth/idp/status")])

                state["calls"].clear()
                state["idp_configured"] = True
                state["owned"] = False
                unowned = run()
                self.assertNotEqual(unowned.returncode, 0)
                self.assertIn("ambiguous or not owned", unowned.stdout)
                self.assertTrue(all(method == "GET" for method, _ in state["calls"]))

                state["calls"].clear()
                state["owned"] = True
                state["secret_present"] = False
                missing_vault = run()
                self.assertNotEqual(missing_vault.returncode, 0)
                self.assertIn("cannot be verified read-only", missing_vault.stdout)
                self.assertTrue(all(method == "GET" for method, _ in state["calls"]))

                for result in (passed, missing_idp, unowned, missing_vault):
                    self.assertNotIn("private-token", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_requires_existing_auth_without_contacting_awc(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            playbook = path / "preflight.yml"
            playbook.write_text(
                "---\n"
                "- hosts: localhost\n"
                "  connection: local\n"
                "  gather_facts: false\n"
                "  tasks:\n"
                "    - cldr.automation.awc_deployment_prerequisites:\n"
                "        api_url: https://127.0.0.1:9\n"
                "        vault_test_secret_prefix: team\n"
                "        identity_probe: admins\n"
                "        identity_probe_type: group\n"
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
            env["ANSIBLE_LOCAL_TEMP"] = str(path / "ansible-tmp")
            result = subprocess.run(
                ["ansible-playbook", "-i", "inventory/hosts.yml", str(playbook)],
                cwd=ROOT, env=env, text=True, capture_output=True, timeout=30,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("require an existing AWC token or client credentials", result.stdout)
            self.assertNotIn("request failed", result.stdout)

    def test_orchestration_stops_before_storage_when_idp_preflight_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            calls = []

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    calls.append(("GET", urllib.parse.urlparse(self.path).path))
                    payload = json.dumps({"configured": False}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def do_POST(self):
                    calls.append(("POST", urllib.parse.urlparse(self.path).path))
                    self.send_error(405)

                def log_message(self, *_):
                    pass

            server = QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            variables = path / "private.yml"
            variables.write_text(json.dumps({
                "awc_deployment_action": "ensure",
                "awc_settings": {
                    "api_url": f"https://localhost:{server.server_port}",
                    "token": "private-token",
                    "client_id": "",
                    "client_secret": "",
                    "admin_username": "",
                    "admin_password": "",
                    "ca_file": str(cert),
                    "api_version": "v1",
                    "deployment_file": "",
                },
                "awc_vault_test_secret_prefix": "team",
                "awc_identity_probe_member": "admins",
                "awc_identity_probe_type": "group",
                "awc_storage_service": {
                    "name": "team-storage",
                    "endpoint": "https://s3.example.test",
                    "region": "region-a",
                    "access_key": "private-storage-key",
                    "secret_key": "private-storage-secret",
                },
                "awc_storage_poll_interval": 1,
                "awc_storage_poll_timeout": 3,
            }))
            variables.chmod(0o600)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
            env["ANSIBLE_LOCAL_TEMP"] = str(path / "ansible-tmp")
            try:
                result = subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", "playbooks/manage-awc-data-service-deployment.yml",
                     "--start-at-task", "Verify existing Vault and identity prerequisites without writes",
                     "-e", "@" + str(variables)],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=30,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("no configured default identity provider", result.stdout)
                self.assertEqual(calls, [("GET", "/api/v1/auth/idp/status")])
                self.assertNotIn("private-token", result.stdout + result.stderr)
                self.assertNotIn("private-storage-key", result.stdout + result.stderr)
                self.assertNotIn("private-storage-secret", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
