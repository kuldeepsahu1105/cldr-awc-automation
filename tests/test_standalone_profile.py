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


class StandaloneProfileTest(unittest.TestCase):
    def test_create_reuse_and_reject_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"profiles": [], "writes": [], "requests": 0, "invalid_count": False}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(value).encode())

                def do_GET(self):
                    state["requests"] += 1
                    if self.headers.get("Authorization") != "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                        self.send_error(401)
                        return
                    parsed = urllib.parse.urlparse(self.path)
                    if parsed.path == "/api/v1/users/userinfo":
                        self.respond({"data": {"domain": {"domainId": 2}}})
                    elif parsed.path == "/api/v1/organizations/list":
                        self.respond([{"id": 7, "name": "org", "domainId": 2}])
                    elif parsed.path == "/api/v1/standaloneprofile":
                        offset = int(urllib.parse.parse_qs(parsed.query)["Offset"][0])
                        data = state["profiles"][offset:offset + 1]
                        next_offset = offset + len(data)
                        has_more = next_offset < len(state["profiles"])
                        self.respond({"data": data, "offset": offset,
                                      "nextOffset": next_offset if has_more else None,
                                      "totalCount": "invalid" if state["invalid_count"] else len(state["profiles"]),
                                      "hasMore": has_more})
                    else:
                        self.send_error(404)

                def do_POST(self):
                    state["requests"] += 1
                    if self.headers.get("Authorization") != "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                        self.send_error(401)
                        return
                    if self.path != "/api/v1/standaloneprofile/create":
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["writes"].append(body)
                    state["profiles"].append({"id": 19, "name": body["name"],
                                               "organizationId": body["organizationId"],
                                               "publicKey": body["publicKey"], "isLocked": False})
                    self.respond({"id": "19", "isError": False, "status": 200})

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
                    'CCF_SSH_PUBLIC_KEY="ssh-ed25519 AAAA test"\n'
                )
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("CCF_") and k not in ("PREFIX", "AWC_ENV_FILE")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

                def run(direct=False, navigator=None):
                    if navigator:
                        args = [navigator, "run", "playbooks/configure-ccf-standalone-profile.yml",
                                "-i", "inventory/hosts.yml", "--mode", "stdout",
                                "--execution-environment", "false",
                                "--playbook-artifact-enable", "false"]
                    else:
                        args = (["ansible-playbook", "-i", "inventory/hosts.yml",
                                 "playbooks/configure-ccf-standalone-profile.yml"]
                                if direct else ["bash", "ccf", "standalone-profile"])
                    return subprocess.run(args, cwd=ROOT, env=env, text=True, capture_output=True)

                created = run(direct=True)
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(state["writes"], [{"name": "team-shared-vm",
                                                     "publicKey": "ssh-ed25519 AAAA test",
                                                     "organizationId": 7, "securityGroups": []}])
                reused = run()
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(len(state["writes"]), 1)
                navigator = os.environ.get("NAVIGATOR_TEST_BIN")
                if navigator:
                    env["PATH"] = str(Path(navigator).parent) + os.pathsep + env["PATH"]
                    env["ANSIBLE_NAVIGATOR_LOG_FILE"] = str(path / "navigator.log")
                    nav = run(navigator=navigator)
                    self.assertEqual(nav.returncode, 0, nav.stdout + nav.stderr)
                    self.assertEqual(len(state["writes"]), 1)
                state["profiles"][0]["publicKey"] = "ssh-ed25519 BBBB other"
                mismatch = run()
                self.assertNotEqual(mismatch.returncode, 0)
                self.assertIn("different SSH key", mismatch.stdout)
                self.assertEqual(len(state["writes"]), 1)
                state["profiles"][0]["publicKey"] = "ssh-ed25519 AAAA test"
                state["profiles"][0]["isLocked"] = True
                locked = run()
                self.assertNotEqual(locked.returncode, 0)
                self.assertIn("locked", locked.stdout)
                self.assertEqual(len(state["writes"]), 1)
                state["profiles"][0]["isLocked"] = False
                state["profiles"].append({**state["profiles"][0], "id": 20})
                duplicate = run()
                self.assertNotEqual(duplicate.returncode, 0)
                self.assertIn("Multiple standalone profiles", duplicate.stdout)
                self.assertEqual(len(state["writes"]), 1)
                state["profiles"].clear()
                state["invalid_count"] = True
                invalid = run()
                self.assertNotEqual(invalid.returncode, 0)
                self.assertIn("listing failed or was invalid", invalid.stdout)
                self.assertEqual(len(state["writes"]), 1)
                self.assertNotIn("test-secret", created.stdout + reused.stdout + mismatch.stdout)

                state["invalid_count"] = False
                env["CCF_SSH_PUBLIC_KEY"] = ""
                env["CCF_SSH_KEY_DIR"] = str(path / "generated-ssh")
                generated = run()
                self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
                keys = list((path / "generated-ssh").glob("*/id_ed25519"))
                self.assertEqual(len(keys), 1)
                private = keys[0]
                public = private.with_name("id_ed25519.pub")
                self.assertEqual(private.stat().st_mode & 0o777, 0o600)
                self.assertEqual(private.parent.stat().st_mode & 0o777, 0o700)
                self.assertEqual(state["writes"][-1]["publicKey"], public.read_text().strip())
                original_private = private.read_bytes()
                count = len(state["writes"])
                generated_reuse = run()
                self.assertEqual(generated_reuse.returncode, 0, generated_reuse.stdout + generated_reuse.stderr)
                self.assertEqual(private.read_bytes(), original_private)
                self.assertEqual(len(state["writes"]), count)
                public.write_text("ssh-ed25519 AAAA mismatch\n")
                bad_pair = run()
                self.assertNotEqual(bad_pair.returncode, 0)
                self.assertIn("do not match", bad_pair.stdout)
                self.assertEqual(len(state["writes"]), count)
                public.unlink()
                partial_pair = run()
                self.assertNotEqual(partial_pair.returncode, 0)
                self.assertIn("incomplete or unsafe", partial_pair.stdout)
                self.assertEqual(private.read_bytes(), original_private)
                self.assertEqual(len(state["writes"]), count)

                before = state["requests"]
                env["CCF_STANDALONE_PROFILE_NAME"] = "invalid--profile"
                invalid_name = run()
                self.assertNotEqual(invalid_name.returncode, 0)
                self.assertEqual(state["requests"], before)
                self.assertNotIn("test-secret", invalid_name.stdout + invalid_name.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
