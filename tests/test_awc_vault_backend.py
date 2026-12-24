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


class VaultBackendTest(unittest.TestCase):
    def test_journaled_first_connection_and_uncertain_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"calls": [], "secret": False, "fail_put": False, "fail_post": False,
                     "post_persisted": False, "payload": None}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, code, body):
                    payload = json.dumps(body).encode()
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def do_GET(self):
                    route = urllib.parse.urlsplit(self.path).path
                    state["calls"].append(("GET", route))
                    if self.headers.get("Authorization") != "Bearer private-token":
                        return self.respond(401, {})
                    if route == "/api/v1/auth/me":
                        return self.respond(200, {"username": "admin", "roles": []})
                    if route == "/api/v1/console/clusters":
                        return self.respond(200, {})
                    if route == "/api/v1/secret-service/secrets":
                        data = [{"name": "team-vault-secret-test", "owned": True}] if state["secret"] else []
                        return self.respond(200, {"data": data, "pagination": {"limit": 50, "offset": 0, "total": len(data)}})
                    self.respond(404, {})

                def do_PUT(self):
                    state["calls"].append(("PUT", self.path))
                    state["payload"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    self.respond(503 if state["fail_put"] else 200, {})

                def do_POST(self):
                    state["calls"].append(("POST", self.path))
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["secret"] = not state["fail_post"] or state["post_persisted"]
                    self.respond(503 if state["fail_post"] else 201, {"name": body["name"]})

                def log_message(self, *_):
                    pass

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            journal_dir = path / "private"
            journal_dir.mkdir(mode=0o700)
            journal = journal_dir / "connection.json"
            variables = {
                "awc_api_url": f"https://localhost:{server.server_port}",
                "awc_token": "private-token",
                "awc_ca_path": str(cert),
                "awc_vault_backend": {
                    "address": "https://vault.example.com:8200",
                    "admin_token": "private-vault-token",
                    "ca_pem": cert.read_text(),
                },
                "awc_vault_test_secret_prefix": "team",
                "awc_vault_journal_path": str(journal),
                "awc_vault_initial_connect": False,
            }
            variables_path = path / "vars.json"
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
            env["ANSIBLE_LOCAL_TEMP"] = str(path / "ansible-tmp")

            def run(*extra):
                variables_path.write_text(json.dumps(variables))
                variables_path.chmod(0o600)
                result = subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", "playbooks/connect-awc-vault.yml",
                     "-e", "@" + str(variables_path), *extra],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=40,
                )
                self.assertNotIn("private-token", result.stdout + result.stderr)
                self.assertNotIn("private-vault-token", result.stdout + result.stderr)
                return result

            try:
                refused = run()
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("explicit initial_connect approval", refused.stdout)
                self.assertFalse(any(method in ("POST", "PUT") for method, _ in state["calls"]))

                variables["awc_vault_initial_connect"] = True
                planned = run("--check")
                self.assertEqual(planned.returncode, 0, planned.stdout + planned.stderr)
                self.assertFalse(journal.exists())
                connected = run()
                self.assertEqual(connected.returncode, 0, connected.stdout + connected.stderr)
                self.assertEqual(state["payload"]["type"], "vault")
                self.assertEqual(state["payload"]["quota_max_payload_bytes"], 65536)
                self.assertEqual(state["payload"]["quota_per_owner_limit"], 1000)
                self.assertEqual(state["payload"]["vault"]["jwt_role_token_ttl"], "5m")
                self.assertEqual(state["payload"]["vault"]["admin_token"], "private-vault-token")
                self.assertEqual(json.loads(journal.read_text())["phase"], "verified")
                self.assertEqual(journal.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("private-vault-token", journal.read_text())
                self.assertEqual(sum(m == "PUT" for m, _ in state["calls"]), 1)
                self.assertEqual(sum(m == "POST" for m, _ in state["calls"]), 1)

                reused = run()
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertIn("changed=0", reused.stdout)
                self.assertEqual(sum(m == "PUT" for m, _ in state["calls"]), 1)
                self.assertEqual(sum(m == "POST" for m, _ in state["calls"]), 1)

                variables["awc_vault_backend"]["admin_token"] = "changed-vault-token"
                changed = run()
                self.assertNotEqual(changed.returncode, 0)
                self.assertIn("inputs or AWC identity changed", changed.stdout)
                self.assertEqual(sum(m == "PUT" for m, _ in state["calls"]), 1)

                variables["awc_vault_initial_connect"] = False
                variables["awc_vault_recovery"] = "confirm_existing"
                for extra in ((), ("--check",)):
                    rejected = run(*extra)
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertIn("inputs or AWC identity changed", rejected.stdout)
                self.assertEqual(json.loads(journal.read_text())["phase"], "verified")
                variables.pop("awc_vault_recovery")
                variables["awc_vault_initial_connect"] = True
                variables["awc_vault_backend"]["admin_token"] = "private-vault-token"
                variables["awc_vault_journal_path"] = str(journal_dir / "uncertain.json")
                state["fail_put"] = True
                failed = run()
                self.assertNotEqual(failed.returncode, 0)
                self.assertIn("outcome requires inspection", failed.stdout)
                self.assertEqual(json.loads((journal_dir / "uncertain.json").read_text())["phase"], "in-flight")
                state["fail_put"] = False
                retried = run()
                self.assertNotEqual(retried.returncode, 0)
                self.assertIn("uncertain outcome", retried.stdout)
                self.assertEqual(sum(m == "PUT" for m, _ in state["calls"]), 2)

                variables["awc_vault_initial_connect"] = False
                variables["awc_vault_recovery"] = "confirm_existing"
                state["secret"] = False
                denied_confirmation = run()
                self.assertNotEqual(denied_confirmation.returncode, 0)
                self.assertIn("owned Vault canary is required", denied_confirmation.stdout)
                state["secret"] = True
                confirmed = run()
                self.assertEqual(confirmed.returncode, 0, confirmed.stdout + confirmed.stderr)
                self.assertEqual(json.loads((journal_dir / "uncertain.json").read_text())["phase"], "verified")
                self.assertEqual(sum(m == "PUT" for m, _ in state["calls"]), 2)

                variables["awc_vault_initial_connect"] = True
                variables.pop("awc_vault_recovery")
                variables["awc_vault_journal_path"] = str(journal_dir / "uncertain-secret.json")
                state.update(fail_post=True, post_persisted=False, secret=False)
                failed_secret = run()
                self.assertNotEqual(failed_secret.returncode, 0)
                self.assertEqual(json.loads((journal_dir / "uncertain-secret.json").read_text())["phase"],
                                 "secret-in-flight")
                puts = sum(m == "PUT" for m, _ in state["calls"])
                posts = sum(m == "POST" for m, _ in state["calls"])
                state["fail_post"] = False
                retry_secret = run()
                self.assertNotEqual(retry_secret.returncode, 0)
                self.assertIn("uncertain write", retry_secret.stdout)
                self.assertEqual(sum(m == "PUT" for m, _ in state["calls"]), puts)
                self.assertEqual(sum(m == "POST" for m, _ in state["calls"]), posts)
                variables["awc_vault_initial_connect"] = False
                variables["awc_vault_recovery"] = "retry_secret"
                recovery_check = run("--check")
                self.assertEqual(recovery_check.returncode, 0, recovery_check.stdout + recovery_check.stderr)
                self.assertEqual(sum(m == "POST" for m, _ in state["calls"]), posts)
                recovered = run()
                self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
                self.assertEqual(sum(m == "PUT" for m, _ in state["calls"]), puts)
                self.assertEqual(sum(m == "POST" for m, _ in state["calls"]), posts + 1)
                repeated_recovery = run()
                self.assertNotEqual(repeated_recovery.returncode, 0)
                self.assertIn("requires a matching uncertain test-secret journal", repeated_recovery.stdout)

                variables.pop("awc_vault_recovery")
                variables.pop("awc_vault_journal_path")
                variables["awc_vault_initial_connect"] = True
                env["HOME"] = str(path)
                root = path / ".cldr-awc-automation"
                planned_default = run("--check")
                self.assertEqual(planned_default.returncode, 0, planned_default.stdout + planned_default.stderr)
                self.assertFalse(root.exists())
                first_default = run()
                self.assertEqual(first_default.returncode, 0, first_default.stdout + first_default.stderr)
                journal_files = list((root / "vault").glob("*.json"))
                self.assertEqual(len(journal_files), 1)
                self.assertEqual(root.stat().st_mode & 0o777, 0o700)
                self.assertEqual((root / "vault").stat().st_mode & 0o777, 0o700)
                self.assertEqual(journal_files[0].stat().st_mode & 0o777, 0o600)
                first_content = journal_files[0].read_bytes()
                second = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
                second.socket = context.wrap_socket(second.socket, server_side=True)
                second_thread = threading.Thread(target=second.serve_forever, daemon=True)
                second_thread.start()
                try:
                    variables["awc_api_url"] = f"https://localhost:{second.server_port}"
                    second_default = run()
                    self.assertEqual(second_default.returncode, 0, second_default.stdout + second_default.stderr)
                    self.assertEqual(len(list((root / "vault").glob("*.json"))), 2)
                    self.assertEqual(journal_files[0].read_bytes(), first_content)
                finally:
                    second.shutdown()
                    second_thread.join()
                    second.server_close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
