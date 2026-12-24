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


class CatalogWorkflowTest(unittest.TestCase):
    def test_create_update_list_and_reject_unsafe_changes(self):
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
                "requests": 0,
                "writes": [],
                "incomplete": False,
                "catalogs": [{"id": 8, "name": "team-catalog", "organizationId": 99,
                              "description": None, "isLocked": False}],
            }

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(value).encode())

                def authorized(self):
                    state["requests"] += 1
                    if self.headers.get("Authorization") in (
                        "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=", "Bearer private-token"
                    ):
                        return True
                    self.send_error(401)
                    return False

                def do_GET(self):
                    if not self.authorized():
                        return
                    parsed = urllib.parse.urlparse(self.path)
                    if parsed.path == "/api/v1/users/userinfo":
                        self.respond({"data": {"domain": {"domainId": 2}}})
                    elif parsed.path == "/api/v1/organizations/list":
                        self.respond([{"id": 7, "name": "org", "domainId": 2}])
                    elif parsed.path == "/api/v1/catalog":
                        offset = int(urllib.parse.parse_qs(parsed.query)["Offset"][0])
                        data = [] if state["incomplete"] else state["catalogs"][offset:offset + 1]
                        self.respond({"data": data,
                                      "totalCount": len(state["catalogs"])})
                    else:
                        self.send_error(404)

                def do_POST(self):
                    if self.path == "/api/v1/auth/login":
                        state["requests"] += 1
                        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                        if body.get("email") == "user@example.test" and body.get("password") == "private-password":
                            self.respond({"token": "private-token"})
                        else:
                            self.send_error(401)
                        return
                    if not self.authorized():
                        return
                    if self.path != "/api/v1/catalog/create":
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["writes"].append(("create", body))
                    state["catalogs"].append({"id": 19, **body, "isLocked": False})
                    self.respond({"id": 19, "isError": False})

                def do_PUT(self):
                    if not self.authorized():
                        return
                    if self.path != "/api/v1/catalog/edit":
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["writes"].append(("edit", body))
                    next(item for item in state["catalogs"] if item["id"] == body["id"]).update(body)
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
                    f"CCF_CA_FILE={cert}\nCCF_DOMAIN=example\nPREFIX=team\n"
                    "CCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n"
                )
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("CCF_") and k not in ("PREFIX", "AWC_ENV_FILE")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

                def run(*args):
                    return subprocess.run(args, cwd=ROOT, env=env, text=True, capture_output=True)

                env["CCF_CATALOG_NAME"] = "bad--catalog"
                invalid = run("bash", "ccf", "catalog")
                self.assertNotEqual(invalid.returncode, 0)
                self.assertEqual(state["requests"], 0)
                del env["CCF_CATALOG_NAME"]

                created = run("ansible-playbook", "-i", "inventory/hosts.yml",
                              "playbooks/manage-ccf-catalog.yml")
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(state["writes"], [
                    ("create", {"name": "team-catalog", "description": None, "organizationId": 7})
                ])
                reused = run("bash", "ccf", "catalog")
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(len(state["writes"]), 1)

                env["CCF_CATALOG_DESCRIPTION"] = "Production catalog"
                updated = run("bash", "ccf", "catalog")
                self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
                self.assertEqual(state["writes"][-1], (
                    "edit", {"id": 19, "name": "team-catalog", "description": "Production catalog"}
                ))
                listed = run("bash", "ccf", "catalogs")
                self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
                self.assertIn("team-catalog", listed.stdout)
                self.assertEqual(len(state["writes"]), 2)

                state["catalogs"][1]["isLocked"] = True
                env["CCF_CATALOG_DESCRIPTION"] = "Changed catalog"
                locked = run("bash", "ccf", "catalog")
                self.assertNotEqual(locked.returncode, 0)
                self.assertIn("locked", locked.stdout)
                self.assertEqual(len(state["writes"]), 2)
                state["catalogs"][1]["isLocked"] = False
                state["catalogs"].append({**state["catalogs"][1], "id": 20})
                duplicate = run("bash", "ccf", "catalog")
                self.assertNotEqual(duplicate.returncode, 0)
                self.assertIn("ambiguous", duplicate.stdout)
                self.assertEqual(len(state["writes"]), 2)

                state["catalogs"].pop()
                state["incomplete"] = True
                incomplete = run("bash", "ccf", "catalog")
                self.assertNotEqual(incomplete.returncode, 0)
                self.assertIn("incomplete or inconsistent", incomplete.stdout)
                self.assertEqual(len(state["writes"]), 2)

                state["incomplete"] = False
                env.update(CCF_ACCESS_KEY="", CCF_SECRET_KEY="", CCF_EMAIL="user@example.test",
                           CCF_PASSWORD="private-password", CCF_CATALOG_DESCRIPTION="Production catalog")
                user_auth = run("bash", "ccf", "catalog")
                self.assertEqual(user_auth.returncode, 0, user_auth.stdout + user_auth.stderr)
                self.assertEqual(len(state["writes"]), 2)
                for result in (invalid, created, reused, updated, listed, locked, duplicate, incomplete, user_auth):
                    self.assertNotIn("test-secret", result.stdout + result.stderr)
                    self.assertNotIn("private-token", result.stdout + result.stderr)
                    self.assertNotIn("private-password", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
