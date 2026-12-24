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


class CatalogApplicationWorkflowTest(unittest.TestCase):
    def test_create_reuse_update_and_list(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"apps": [], "writes": [], "incomplete": False, "verify_write": True}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(value).encode())

                def authenticated(self):
                    if self.headers.get("Authorization") == "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                        return True
                    self.send_error(401)
                    return False

                def do_GET(self):
                    if not self.authenticated():
                        return
                    parsed = urllib.parse.urlparse(self.path)
                    query = urllib.parse.parse_qs(parsed.query)
                    if parsed.path == "/api/v1/users/userinfo":
                        self.respond({"data": {"domain": {"domainId": 2}}})
                    elif parsed.path == "/api/v1/organizations/list":
                        self.respond([{"id": 7, "name": "org", "domainId": 2}])
                    elif parsed.path == "/api/v1/catalog":
                        self.respond({"data": [{"id": 9, "name": "team-catalog", "organizationId": 7,
                                                "isLocked": False}], "totalCount": 1})
                    elif parsed.path == "/api/v1/repository/available":
                        self.respond({"data": [{"appRepoId": 11, "name": "awc-charts",
                                                "url": "oci://registry.example/charts", "isBound": True}],
                                      "totalCount": 1})
                    elif parsed.path == "/api/v1/catalog-app/list":
                        if query.get("OrganizationId") != ["7"] or query.get("CatalogId") != ["9"]:
                            self.send_error(400)
                            return
                        offset = int(query["Offset"][0])
                        data = [] if state["incomplete"] else state["apps"][offset:offset + 1]
                        self.respond({"data": data, "totalCount": len(state["apps"])})
                    else:
                        self.send_error(404)

                def do_POST(self):
                    if not self.authenticated():
                        return
                    if self.path != "/api/v1/catalog-app/create":
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["writes"].append(("create", body))
                    state["apps"].append({
                        "catalogAppId": 42, "catalogId": 9, "name": body["packageName"],
                        "repository": {"url": "oci://registry.example/charts"},
                        "version": body["version"] or "1.0", "isLocked": False,
                    })
                    self.respond({"id": 42})

                def do_PUT(self):
                    if not self.authenticated():
                        return
                    if self.path != "/api/v1/catalog-app/edit/version":
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["writes"].append(("update", body))
                    if state["verify_write"]:
                        state["apps"][0]["version"] = body["version"]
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
                    "CCF_REPOSITORY_URL=oci://registry.example/charts\n"
                )
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("CCF_") and k not in ("PREFIX", "AWC_ENV_FILE")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

                def run(*args):
                    return subprocess.run(args, cwd=ROOT, env=env, text=True, capture_output=True)

                created = run("ansible-playbook", "-i", "inventory/hosts.yml", "playbooks/manage-ccf-catalog-application.yml")
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(state["writes"], [("create", {
                    "repoName": "awc-charts", "packageName": "anywhere-cloud", "catalogId": 9,
                    "version": None, "parameters": [],
                })])
                reused = run("bash", "ccf", "catalog-app")
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(len(state["writes"]), 1)
                env["CCF_CATALOG_APP_VERSION"] = "2.0"
                updated = run("bash", "ccf", "catalog-app")
                self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
                self.assertEqual(state["writes"][-1], ("update", {"catalogAppId": 42, "version": "2.0"}))
                listed = run("bash", "ccf", "catalog-apps")
                self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
                self.assertIn("anywhere-cloud", listed.stdout)
                state["apps"][0]["isLocked"] = True
                env["CCF_CATALOG_APP_VERSION"] = "3.0"
                locked = run("bash", "ccf", "catalog-app")
                self.assertNotEqual(locked.returncode, 0)
                self.assertIn("locked", locked.stdout)
                state["apps"].append({**state["apps"][0], "catalogAppId": 43})
                duplicate = run("bash", "ccf", "catalog-app")
                self.assertNotEqual(duplicate.returncode, 0)
                self.assertIn("Multiple catalog applications", duplicate.stdout)
                state["apps"].pop()
                state["incomplete"] = True
                incomplete = run("bash", "ccf", "catalog-app")
                self.assertNotEqual(incomplete.returncode, 0)
                self.assertIn("incomplete or inconsistent", incomplete.stdout)
                self.assertEqual(len(state["writes"]), 2)
                state["incomplete"] = False
                state["apps"][0]["isLocked"] = False
                state["verify_write"] = False
                uncertain = run("bash", "ccf", "catalog-app")
                self.assertNotEqual(uncertain.returncode, 0)
                self.assertIn("may have changed", uncertain.stdout)
                self.assertEqual(len(state["writes"]), 3)
                for result in (created, reused, updated, listed, locked, duplicate, incomplete, uncertain):
                    self.assertNotIn("test-secret", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
