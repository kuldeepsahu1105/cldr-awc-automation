import http.server
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import urllib.parse
import unittest


ROOT = Path(__file__).resolve().parents[1]


class QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


class AwcServiceModuleTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name)
        self.cert, self.key = self.path / "cert.pem", self.path / "key.pem"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(self.key), "-out", str(self.cert), "-days", "1",
                "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def tearDown(self):
        self.directory.cleanup()

    def run_module(self, module_name, params, server):
        playbook = self.path / "module.yml"
        playbook.write_text(
            "---\n"
            "- hosts: localhost\n"
            "  connection: local\n"
            "  gather_facts: false\n"
            "  tasks:\n"
            f"    - cldr.automation.{module_name}:\n"
            + "".join(f"        {key}: {value!r}\n" for key, value in params.items())
            + "      register: module_result\n"
            + "    - ansible.builtin.debug:\n"
            + "        var: module_result\n"
        )
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("AWC_", "CCF_"))
        }
        env["ANSIBLE_LOCAL_TEMP"] = str(self.path / "ansible-tmp")
        try:
            return subprocess.run(
                ["ansible-playbook", "-i", "inventory/hosts.yml", str(playbook)],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )
        finally:
            server.shutdown()
            server.server_close()

    def run_cli_storage(self, server, service):
        variables = self.path / "private.yml"
        variables.write_text(
            f"awc_api_url: https://localhost:{server.server_port}\n"
            f"awc_token: private-token\n"
            f"awc_ca_path: {self.cert}\n"
            "awc_storage_service:\n"
            f"  name: {service['name']}\n"
            f"  endpoint: {service['endpoint']}\n"
            f"  region: {service['region']}\n"
            f"  access_key: {service['access_key']}\n"
            f"  secret_key: {service['secret_key']}\n"
            "awc_storage_poll_interval: 1\n"
            "awc_storage_poll_timeout: 3\n"
        )
        variables.chmod(0o600)
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("AWC_", "CCF_"))
        }
        env["ANSIBLE_LOCAL_TEMP"] = str(self.path / "ansible-tmp")
        try:
            return subprocess.run(
                ["./awc", "storage", "--vars", str(variables)],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )
        finally:
            server.shutdown()
            server.server_close()

    def start_server(self, handler):
        server = QuietThreadingHTTPServer(("127.0.0.1", 0), handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, self.key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def common_params(self, server):
        return {
            "api_url": f"https://localhost:{server.server_port}",
            "token": "private-token",
            "ca_path": str(self.cert),
        }

    def test_storage_registration_resumes_pending_attempt_and_hides_credentials(self):
        state = {"polls": 0, "body": None}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.assert_path("/api/v1/console/storage-services")
                state["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.respond(202, {"state": "pending", "name": "team-storage"})

            def do_GET(self):
                self.assert_path("/api/v1/console/storage-service-registrations/team-storage")
                state["polls"] += 1
                self.respond(200, {
                    "state": "ready",
                    "id": "storage-1",
                    "name": "team-storage",
                    "endpoint": "https://s3.example.com",
                    "region": "us-east-1",
                    "phase": "Ready",
                })

            def respond(self, status, value):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())

            def assert_path(self, expected):
                if self.path != expected:
                    self.send_error(404)

            def log_message(self, *_):
                pass

        server = self.start_server(Handler)
        service = {
            "name": "team-storage",
            "endpoint": "https://s3.example.com",
            "region": "us-east-1",
            "access_key": "private-access-key",
            "secret_key": "private-secret-key",
        }
        result = self.run_cli_storage(server, service)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state["polls"], 1)
        self.assertEqual(state["body"]["access_key"], "private-access-key")
        self.assertEqual(state["body"]["secret_key"], "private-secret-key")
        self.assertIn("storage-1", result.stdout)
        self.assertNotIn("private-token", result.stdout + result.stderr)
        self.assertNotIn("private-access-key", result.stdout + result.stderr)
        self.assertNotIn("private-secret-key", result.stdout + result.stderr)

    def test_deployment_roles_apply_only_after_rechecking_engine_identity(self):
        state = {"requests": [], "memberships": []}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                state["requests"].append(("GET", parsed.path))
                if parsed.path == "/api/v1/console/blueprint-deployments":
                    items = [{
                        "blueprint_deployment_id": 7,
                        "service_name": "team-cdf",
                        "status": "deployed",
                    }]
                elif parsed.path == "/api/v1/console/engine-deployments":
                    items = [{
                        "engine_deployment_id": 21,
                        "instance_name": "cdf-instance",
                        "engine_type": "cdf",
                        "role_scope": "team-cdf",
                        "status": "deployed",
                        "blueprints": [{"blueprint_deployment_id": 7}],
                    }]
                elif parsed.path == "/api/v1/auth/roles":
                    self.assert_query(parsed.query, {"scope": ["team-cdf"], "limit": ["100"], "offset": ["0"]})
                    items = [{"id": "role-1", "name": "cdf-admin", "scope": "team-cdf"}]
                else:
                    self.send_error(404)
                    return
                self.respond({
                    "data": items,
                    "pagination": {"limit": 100, "offset": 0, "total": len(items)},
                })

            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                state["requests"].append(("POST", parsed.path))
                self.assert_query(parsed.query, {"scope": ["team-cdf"]})
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state["memberships"].append(body)
                self.respond(201, {
                    "id": "membership-1",
                    "member_type": body["member_type"],
                    "member_id": body["member_id"],
                })

            def respond(self, status_or_value, value=None):
                status = status_or_value if value is not None else 200
                payload = value if value is not None else status_or_value
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def assert_query(self, query, expected):
                if urllib.parse.parse_qs(query) != expected:
                    self.send_error(400)

            def log_message(self, *_):
                pass

        server = self.start_server(Handler)
        params = self.common_params(server)
        params.update({
            "deployment_name": "team-cdf",
            "blueprint_key": "cdf",
            "apply": True,
            "role_policy": {
                "admin": {"users": ["admin"], "groups": [], "roles": ["cdf-admin"]},
                "nonadmin": {"users": [], "groups": [], "roles": []},
            },
        })
        result = self.run_module("awc_deployment_roles", params, server)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state["memberships"], [{"member_type": "user", "member_id": "admin"}])
        self.assertGreaterEqual(
            sum(path == "/api/v1/console/blueprint-deployments" for _, path in state["requests"]),
            2,
        )
        self.assertIn('"verified": true', result.stdout)
        self.assertNotIn("private-token", result.stdout + result.stderr)

    def test_storage_cli_rejects_non_private_variable_file(self):
        variables = self.path / "public.yml"
        variables.write_text("awc_api_url: https://console.example.com\n")
        variables.chmod(0o644)
        result = subprocess.run(
            ["./awc", "storage", "--vars", str(variables)],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("owner-only file", result.stderr)


if __name__ == "__main__":
    unittest.main()
