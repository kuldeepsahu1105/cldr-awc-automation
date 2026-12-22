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
            state = {"projects": [], "writes": [], "association": True}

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
                        self.respond({"data": state["projects"], "offset": 0,
                                      "nextOffset": None, "totalCount": len(state["projects"]),
                                      "hasMore": False})
                    elif endpoint == "/api/v1/accessprofiles":
                        self.respond({"data": [{"id": 13, "name": "team-awc-node-ssh",
                                                "organizationId": 7, "isLocked": False}],
                                      "offset": 0, "nextOffset": None,
                                      "totalCount": 1, "hasMore": False})
                    else:
                        self.send_error(404)

                def do_POST(self):
                    if self.headers.get("Authorization") != "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                        self.send_error(401)
                        return
                    if self.path != "/api/v1/projects":
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["writes"].append(body)
                    state["projects"].append({"id": 42, "name": body["name"], "organizationId": 7})
                    self.respond({"id": "42", "status": 200, "isError": False})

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

                def run():
                    return subprocess.run(
                        ["bash", "ccf", "ensure-project"],
                        cwd=ROOT, env=env, text=True, capture_output=True,
                    )

                created = run()
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(state["writes"], [{"name": "team-awc", "cloudCredentialId": 11,
                                                     "accessProfileId": 13, "isMonitoringEnabled": True}])
                reused = run()
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(len(state["writes"]), 1)
                state["association"] = False
                rejected = run()
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("not associated", rejected.stdout)
                self.assertEqual(len(state["writes"]), 1)
                state["association"] = True
                state["projects"].append({"id": 43, "name": "team-awc", "organizationId": 7})
                duplicate = run()
                self.assertNotEqual(duplicate.returncode, 0)
                self.assertIn("Multiple projects", duplicate.stdout)
                self.assertEqual(len(state["writes"]), 1)
                self.assertNotIn("test-secret", created.stdout + reused.stdout + rejected.stdout)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
