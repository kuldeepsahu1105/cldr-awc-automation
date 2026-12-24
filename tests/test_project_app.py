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


class ProjectApplicationWorkflowTest(unittest.TestCase):
    def test_install_reuse_autosync_and_list(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"apps": [], "writes": [], "incomplete": False, "verify_write": True,
                     "fail_reads": 1}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(value).encode())

                def authorized(self):
                    if self.headers.get("Authorization") == "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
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
                    elif parsed.path == "/api/v1/projectapp/list":
                        if state["fail_reads"]:
                            state["fail_reads"] -= 1
                            self.send_error(503)
                            return
                        query = urllib.parse.parse_qs(parsed.query)
                        if query.get("OrganizationId") != ["7"] or query.get("ProjectId") != ["42"]:
                            self.send_error(400)
                            return
                        offset = int(query["Offset"][0])
                        data = [] if state["incomplete"] else state["apps"][offset:offset + 1]
                        count = len(state["apps"])
                        more = offset + len(data) < count
                        self.respond({"data": data, "offset": offset, "limit": 1, "totalCount": count,
                                      "hasMore": more, "nextOffset": offset + len(data) if more else None})
                    else:
                        self.send_error(404)

                def do_POST(self):
                    if not self.authorized():
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["writes"].append((self.path, body))
                    if self.path == "/api/v1/projectapp/install":
                        state["apps"].append({
                            "id": 88, "name": body["name"], "namespace": body["namespace"],
                            "projectId": body["projectId"], "catalogAppId": body["catalogAppId"],
                            "autoSync": body["autoSync"], "status": "Installing", "version": "1.0",
                        })
                        self.send_response(201)
                    elif self.path == "/api/v1/projectapp/autosync":
                        if state["verify_write"]:
                            state["apps"][0]["autoSync"] = body["mode"] == "enable"
                        self.send_response(200)
                    else:
                        self.send_error(404)
                        return
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": 201, "isError": False}).encode())

                def log_message(self, *_):
                    pass

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                values = path / "values.yml"
                values.write_text("password: top-secret-value\n")
                env_file = path / "awc.env"
                env_file.write_text(
                    f"CCF_API_URL=https://localhost:{server.server_port}\n"
                    f"CCF_CA_FILE={cert}\nCCF_DOMAIN=example\n"
                    "CCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n"
                    f"CCF_PROJECT_ID=42\nCCF_CATALOG_APP_ID=19\nCCF_APP_VALUES_FILE={values}\n"
                )
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("CCF_") and k not in ("PREFIX", "AWC_ENV_FILE")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

                def run(*args):
                    return subprocess.run(args, cwd=ROOT, env=env, text=True, capture_output=True)

                def direct(**options):
                    params = {"api_url": f"https://localhost:{server.server_port}",
                              "organization_id": 7, "project_id": 42, "catalog_app_id": 19,
                              "name": "anywhere-cloud", "namespace": "awc-core",
                              "access_key": "test-key", "secret_key": "test-secret",
                              "ca_path": str(cert), **options}
                    return run("ansible", "localhost", "-i", "localhost,", "-c", "local",
                               "-m", "cldr.automation.ccf_project_app", "-a", json.dumps(params))

                installed = run("ansible-playbook", "-i", "inventory/hosts.yml", "playbooks/manage-ccf-project-application.yml")
                self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
                self.assertEqual(state["writes"][0][0], "/api/v1/projectapp/install")
                self.assertEqual(state["writes"][0][1]["projectId"], 42)
                self.assertEqual(state["writes"][0][1]["catalogAppId"], 19)
                self.assertEqual(state["writes"][0][1]["autoSync"], False)
                direct_install = direct(extra_values="password: top-secret-value")
                self.assertEqual(direct_install.returncode, 0, direct_install.stdout + direct_install.stderr)
                self.assertEqual(len(state["writes"]), 1)
                self.assertEqual(state["writes"][0][1]["extraValues"],
                                 "cGFzc3dvcmQ6IHRvcC1zZWNyZXQtdmFsdWUK")
                reused = run("bash", "ccf", "project-app")
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                direct_reuse = direct(auto_sync=False)
                self.assertEqual(direct_reuse.returncode, 0, direct_reuse.stdout + direct_reuse.stderr)
                self.assertIn('"changed": false', direct_reuse.stdout)
                env["CCF_APP_AUTO_SYNC"] = "true"
                updated = run("bash", "ccf", "project-app")
                self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
                self.assertIn("changed=1", updated.stdout)
                self.assertEqual(state["writes"][-1], (
                    "/api/v1/projectapp/autosync", {"id": 88, "mode": "enable", "ttl": None}))
                direct_enable = direct(auto_sync=True)
                self.assertEqual(direct_enable.returncode, 0, direct_enable.stdout + direct_enable.stderr)
                direct_disable = direct(auto_sync=False)
                self.assertEqual(direct_disable.returncode, 0, direct_disable.stdout + direct_disable.stderr)
                self.assertIn('"changed": true', direct_disable.stdout)
                direct_match = direct(auto_sync=False)
                self.assertEqual(direct_match.returncode, 0, direct_match.stdout + direct_match.stderr)
                self.assertIn('"changed": false', direct_match.stdout)
                listed = run("bash", "ccf", "project-apps")
                self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
                self.assertIn("Installing", listed.stdout)
                state["apps"][0]["catalogAppId"] = 20
                mismatch = run("bash", "ccf", "project-app")
                self.assertNotEqual(mismatch.returncode, 0)
                self.assertIn("does not match", mismatch.stdout)
                state["apps"][0]["catalogAppId"] = 19
                state["apps"][0]["status"] = "Failure"
                failed = run("bash", "ccf", "project-app")
                self.assertNotEqual(failed.returncode, 0)
                self.assertIn("failed or cancelled", failed.stdout)
                state["apps"][0]["status"] = "Installing"
                state["incomplete"] = True
                incomplete = run("bash", "ccf", "project-app")
                self.assertNotEqual(incomplete.returncode, 0)
                self.assertIn("incomplete or inconsistent", incomplete.stdout)
                state["incomplete"] = False
                original_app = state["apps"][0]
                state["apps"][0] = {**original_app, "name": None, "namespace": None}
                nullable = direct(action="list")
                self.assertEqual(nullable.returncode, 0, nullable.stdout + nullable.stderr)
                self.assertIn('"name": null', nullable.stdout)
                self.assertIn('"namespace": null', nullable.stdout)
                state["apps"][0] = {key: value for key, value in original_app.items() if key != "name"}
                missing_name = direct(action="list")
                self.assertNotEqual(missing_name.returncode, 0)
                self.assertIn("invalid or duplicate project application metadata", missing_name.stdout)
                state["apps"][0] = {key: value for key, value in original_app.items() if key != "namespace"}
                missing_namespace = direct(action="list")
                self.assertNotEqual(missing_namespace.returncode, 0)
                self.assertIn("invalid or duplicate project application metadata", missing_namespace.stdout)
                state["apps"][0] = original_app
                state["verify_write"] = False
                uncertain = direct(auto_sync=True)
                self.assertNotEqual(uncertain.returncode, 0)
                self.assertIn("CCF accepted the auto-sync change", uncertain.stdout)
                self.assertIn('"changed": true', uncertain.stdout)
                self.assertEqual(len(state["writes"]), 4)
                for result in (installed, direct_install, reused, direct_reuse, updated, direct_enable,
                               direct_disable, direct_match, listed, mismatch, failed, incomplete, nullable,
                               missing_name, missing_namespace, uncertain):
                    self.assertNotIn("test-secret", result.stdout + result.stderr)
                    self.assertNotIn("top-secret-value", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
