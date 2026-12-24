import http.server
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("ansible-playbook") and shutil.which("openssl"), "Ansible and openssl are required")
class KubesprayPostInstallTest(unittest.TestCase):
    def test_create_reuse_approval_and_version_overrides(self):
        state = {"entries": [], "writes": []}

        class Handler(http.server.BaseHTTPRequestHandler):
            def response(self, data):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def do_GET(self):
                if self.path != "/api/v1/kubespray/list":
                    self.send_error(404)
                    return
                self.response({"data": state["entries"] or None, "totalCount": len(state["entries"])})

            def do_POST(self):
                if self.path != "/api/v1/kubespray":
                    self.send_error(404)
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state["writes"].append(body)
                state["entries"].append({"id": len(state["entries"]) + 1, **body, "isDeprecated": False})
                self.response({"isError": False})

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-keyout", str(key), "-out", str(cert), "-days", "1",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env_file = path / "awc.env"
                env_file.write_text(f"CCF_API_URL=https://localhost:{server.server_port}\nCCF_CA_FILE={cert}\n"
                                    "CCF_DOMAIN=example\nCCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n")
                env = {key: value for key, value in os.environ.items()
                       if not key.startswith(("CCF_", "TAIKUN_", "ANSIBLE_")) and key != "AWC_ENV_FILE"}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible"))

                def run(**variables):
                    return subprocess.run(
                        ["ansible-playbook", "-i", "localhost,", "playbooks/configure-ccf-kubernetes-version.yml",
                         "-e", json.dumps(variables)],
                        cwd=ROOT, env=env, text=True, capture_output=True, timeout=90)

                denied = run()
                self.assertNotEqual(denied.returncode, 0)
                self.assertEqual(state["writes"], [])
                created = run(ccf_kubespray_apply_approved=True)
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(state["writes"], [{"version": "v2.30.0", "kubernetesVersion": "v1.36.2"}])
                reused = run()
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(len(state["writes"]), 1)
                env_file.write_text(env_file.read_text() + "CCF_KUBESPRAY_VERSION=v2.29.0\n"
                                    "CCF_KUBESPRAY_KUBERNETES_VERSION=v1.35.1\n")
                override = run(ccf_kubespray_apply_approved=True)
                self.assertEqual(override.returncode, 0, override.stdout + override.stderr)
                self.assertEqual(state["writes"][-1], {"version": "v2.29.0", "kubernetesVersion": "v1.35.1"})
                state["entries"][-1]["isDeprecated"] = True
                deprecated = run(ccf_kubespray_apply_approved=True)
                self.assertNotEqual(deprecated.returncode, 0)
                self.assertEqual(len(state["writes"]), 2)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
