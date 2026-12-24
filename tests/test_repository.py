import http.server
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


class RepositoryWorkflowTest(unittest.TestCase):
    def test_import_reuse_list_and_reject_unsafe_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"repositories": [], "writes": [], "incomplete": False, "verify_import": True}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(value).encode())

                def authenticated(self):
                    if self.headers.get("Authorization") in (
                        "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=", "Bearer private-token"
                    ):
                        return True
                    self.send_error(401)
                    return False

                def do_GET(self):
                    if not self.authenticated():
                        return
                    parsed = urllib.parse.urlparse(self.path)
                    if parsed.path == "/api/v1/users/userinfo":
                        self.respond({"data": {"domain": {"domainId": 2}}})
                    elif parsed.path == "/api/v1/organizations/list":
                        self.respond([{"id": 7, "name": "org", "domainId": 2}])
                    elif parsed.path == "/api/v1/repository/available":
                        query = urllib.parse.parse_qs(parsed.query)
                        if query.get("OrganizationId") != ["7"]:
                            self.send_error(400)
                            return
                        offset = int(query["Offset"][0])
                        data = [] if state["incomplete"] else state["repositories"][offset:offset + 1]
                        self.respond({"data": data, "totalCount": len(state["repositories"])})
                    else:
                        self.send_error(404)

                def do_POST(self):
                    if self.path == "/api/v1/auth/login":
                        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                        if body.get("email") == "user@example.test" and body.get("password") == "login-secret":
                            self.respond({"token": "private-token"})
                        else:
                            self.send_error(401)
                        return
                    if not self.authenticated():
                        return
                    if self.path != "/api/v1/repository/import":
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["writes"].append(body)
                    state["repositories"].append({
                        "appRepoId": 19, "name": body["name"], "url": body["url"],
                        "isBound": state["verify_import"],
                    })
                    self.respond({"isError": False})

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
                    f"CCF_CA_FILE={cert}\nCCF_DOMAIN=example\n"
                    "CCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n"
                    "CCF_REPOSITORY_NAME=awc-charts\nCCF_REPOSITORY_URL=oci://registry.example/charts\n"
                    "CCF_REPOSITORY_USERNAME=registry-user\nCCF_REPOSITORY_PASSWORD=registry-secret\n"
                )
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("CCF_") and k not in ("PREFIX", "AWC_ENV_FILE")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

                def run(*args):
                    return subprocess.run(args, cwd=ROOT, env=env, text=True, capture_output=True)

                created = run("ansible-playbook", "-i", "inventory/hosts.yml", "playbooks/manage-ccf-repository.yml")
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(state["writes"], [{
                    "organizationId": 7, "name": "awc-charts", "url": "oci://registry.example/charts",
                    "username": "registry-user", "password": "registry-secret",
                }])
                reused = run("bash", "ccf", "repository")
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(len(state["writes"]), 1)
                listed = run("bash", "ccf", "repositories")
                self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
                self.assertIn("awc-charts", listed.stdout)
                state["repositories"].append({
                    "appRepoId": 21, "name": "other", "url": "https://other.example/charts", "isBound": True,
                })
                paginated = run("bash", "ccf", "repositories")
                self.assertEqual(paginated.returncode, 0, paginated.stdout + paginated.stderr)
                self.assertIn("other", paginated.stdout)
                state["repositories"].pop()
                state["repositories"].append({**state["repositories"][0], "appRepoId": 20})
                duplicate = run("bash", "ccf", "repository")
                self.assertNotEqual(duplicate.returncode, 0)
                self.assertIn("Multiple bound repositories", duplicate.stdout)
                state["repositories"].pop()
                state["incomplete"] = True
                incomplete = run("bash", "ccf", "repository")
                self.assertNotEqual(incomplete.returncode, 0)
                self.assertIn("incomplete or inconsistent", incomplete.stdout)
                self.assertEqual(len(state["writes"]), 1)
                state["incomplete"] = False
                env.update(CCF_ACCESS_KEY="", CCF_SECRET_KEY="", CCF_EMAIL="user@example.test",
                           CCF_PASSWORD="login-secret")
                token_auth = run("bash", "ccf", "repository")
                self.assertEqual(token_auth.returncode, 0, token_auth.stdout + token_auth.stderr)
                state["repositories"].clear()
                state["verify_import"] = False
                uncertain = run("bash", "ccf", "repository")
                self.assertNotEqual(uncertain.returncode, 0)
                self.assertIn("may have changed", uncertain.stdout)
                self.assertEqual(len(state["writes"]), 2)
                for result in (created, reused, listed, paginated, duplicate, incomplete, token_auth, uncertain):
                    self.assertNotIn("test-secret", result.stdout + result.stderr)
                    self.assertNotIn("registry-secret", result.stdout + result.stderr)
                    self.assertNotIn("login-secret", result.stdout + result.stderr)
                    self.assertNotIn("private-token", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
