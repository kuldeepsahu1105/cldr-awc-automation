import base64
import http.server
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest


ROOT = Path(__file__).resolve().parents[1]


class AwcAuthReuseTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(os.path.realpath(self.temporary.name))
        cert, key = self.path / "cert.pem", self.path / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
             "-out", str(cert), "-days", "1", "-subj", "/CN=localhost",
             "-addext", "subjectAltName=DNS:localhost"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.state = {"keys": 0, "key_error": False, "token_error": False}
        state = self.state

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self, body, status=200):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def do_GET(self):
                if self.path == "/":
                    self.send_response(302)
                    self.send_header("Location", "/sso")
                    self.end_headers()
                elif self.path in ("/api/v0/console/blueprint-deployments", "/api/v0/console/clusters"):
                    if self.headers.get("Authorization") == "Bearer fixture-token":
                        self.reply([])
                    else:
                        self.send_error(401)
                else:
                    self.send_error(404)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if self.path == "/sso":
                    self.send_response(200)
                    self.send_header("Set-Cookie", "hadoop-jwt=fixture-cookie; Path=/")
                    self.end_headers()
                elif self.path == "/api/v0/auth/access-keys/credentials":
                    state["keys"] += 1
                    if state["key_error"]:
                        self.send_error(500)
                    else:
                        self.reply({"client_id": "fixture-client", "client_secret": "fixture-secret"}, 201)
                elif self.path in ("/api/v0/auth/access-keys/token", "/api/v1/auth/access-keys/token"):
                    expected = "Basic " + base64.b64encode(b"fixture-client:fixture-secret").decode()
                    if self.headers.get("Authorization") != expected:
                        self.send_error(401)
                    elif state["token_error"]:
                        self.send_error(503)
                    else:
                        self.reply({"access_token": "fixture-token"})
                else:
                    self.send_error(404)

            def log_message(self, *_):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.args = {"api_url": f"https://localhost:{self.server.server_port}",
                     "ca_path": str(cert), "admin_username": "admin", "admin_password": "fixture-password"}
        self.home = self.path / "home"
        self.home.mkdir(mode=0o700)

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temporary.cleanup()

    def run_module(self, name, args, check=False):
        env = dict(os.environ, AWC_CREDENTIAL_HOME=str(self.home),
                   ANSIBLE_LOCAL_TEMP=str(self.path / "ansible-tmp"))
        command = ["ansible", "localhost", "-i", "localhost,", "-c", "local",
                   "-m", "cldr.automation." + name, "-a", json.dumps(args)]
        if check:
            command.append("--check")
        return subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True)

    def test_shared_auth_reuse_isolation_and_check_mode(self):
        blueprint = {**self.args, "action": "list", "api_version": "v0"}
        first = self.run_module("awc_blueprint_deployment", blueprint)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        teardown = self.run_module("awc_app_teardown",
                                   {**self.args, "api_url": self.args["api_url"].replace("localhost", "LOCALHOST"),
                                    "cluster_name": "absent"})
        self.assertEqual(teardown.returncode, 0, teardown.stdout + teardown.stderr)
        self.assertEqual(self.state["keys"], 1)
        second_user = self.run_module("awc_blueprint_deployment", {**blueprint, "admin_username": "other-admin"})
        self.assertEqual(second_user.returncode, 0, second_user.stdout + second_user.stderr)
        self.assertEqual(self.state["keys"], 2)
        check = self.run_module("awc_blueprint_deployment", blueprint, check=True)
        self.assertNotEqual(check.returncode, 0)
        self.assertIn("Check mode cannot provision", check.stdout)
        self.assertEqual(self.state["keys"], 2)
        token = self.run_module("awc_blueprint_deployment", {
            "api_url": self.args["api_url"], "ca_path": self.args["ca_path"],
            "token": "fixture-token", "action": "list", "api_version": "v0",
        })
        self.assertEqual(token.returncode, 0, token.stdout + token.stderr)
        client = self.run_module("awc_blueprint_deployment", {
            "api_url": self.args["api_url"], "ca_path": self.args["ca_path"],
            "client_id": "fixture-client", "client_secret": "fixture-secret",
            "action": "list", "api_version": "v0",
        })
        self.assertEqual(client.returncode, 0, client.stdout + client.stderr)
        self.assertEqual(self.state["keys"], 2)
        for result in (first, teardown, second_user, check, token, client):
            self.assertNotIn("fixture-password", result.stdout + result.stderr)
            self.assertNotIn("fixture-secret", result.stdout + result.stderr)

    def test_uncertain_write_blocks_retry_and_token_failure_reuses_saved_key(self):
        args = {**self.args, "action": "list", "api_version": "v0"}
        self.state["key_error"] = True
        first = self.run_module("awc_blueprint_deployment", args)
        self.assertNotEqual(first.returncode, 0)
        self.assertEqual(self.state["keys"], 1)
        self.state["key_error"] = False
        retry = self.run_module("awc_app_teardown", {**self.args, "cluster_name": "absent"})
        self.assertNotEqual(retry.returncode, 0)
        self.assertIn("uncertain", retry.stdout)
        self.assertEqual(self.state["keys"], 1)
        other_home = self.path / "other-home"
        other_home.mkdir(mode=0o700)
        self.home = other_home
        self.state["token_error"] = True
        failed_token = self.run_module("awc_blueprint_deployment", args)
        self.assertNotEqual(failed_token.returncode, 0)
        self.assertEqual(self.state["keys"], 2)
        self.state["token_error"] = False
        retry_token = self.run_module("awc_app_teardown", {**self.args, "cluster_name": "absent"})
        self.assertEqual(retry_token.returncode, 0, retry_token.stdout + retry_token.stderr)
        self.assertEqual(self.state["keys"], 2)
        for result in (first, retry, failed_token, retry_token):
            self.assertNotIn("fixture-password", result.stdout + result.stderr)
            self.assertNotIn("fixture-secret", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
