import json
import os
import http.server
import pty
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.parse


ROOT = Path(__file__).resolve().parents[1]


class ClusterCommandsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name)
        self.bin = path / "bin"
        self.bin.mkdir()
        self.config_dir = path / "private config"
        self.config_dir.mkdir()
        (self.config_dir / "bootstrap.env").touch()
        (self.config_dir / "license.txt").touch()
        self.kubeconfig = path / "kubeconfig"
        self.kubeconfig.touch()
        self.config = path / "config.json"
        self.config.write_text(json.dumps({
            "ccf_config_dir": str(self.config_dir),
            "ccf_install_image": "example.invalid/installer:test",
            "ccf_kubeconfig": str(self.kubeconfig),
        }))
        self.record = path / "docker-args"
        self.make_executable("docker", """#!/usr/bin/env python3
import json, os, sys
if sys.argv[1] == "info":
    print("test")
else:
    open(os.environ["RECORD"], "w").write(json.dumps(sys.argv[1:]))
    print("installer output")
""")
        self.env = os.environ.copy()
        for key in ("CCF_API_URL", "CCF_DOMAIN", "CCF_EMAIL", "CCF_PASSWORD",
                    "CCF_ACCESS_KEY", "CCF_SECRET_KEY", "CCF_CA_FILE", "CCF_ORGANIZATION",
                    "AWC_ENV_FILE"):
            self.env.pop(key, None)
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        self.env["RECORD"] = str(self.record)
        self.env["ANSIBLE_LOCAL_TEMP"] = str(path / "ansible-tmp")

    def make_executable(self, name, content):
        path = self.bin / name
        path.write_text(content)
        path.chmod(0o755)

    def run_cluster(self, action, inventory=None):
        args = ["bash", str(ROOT / "bin/cluster"), action, str(self.config)]
        if inventory is not None:
            args.append(str(inventory))
        return subprocess.run(
            args,
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )

    def test_plan_passes_config_and_kubeconfig_to_installer(self):
        result = self.run_cluster("plan")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = json.loads(self.record.read_text())
        self.assertIn(f"type=bind,src={self.config_dir},dst=/config", args)
        self.assertIn(f"type=bind,src={self.kubeconfig},dst=/root/.kube/config,readonly", args)
        self.assertEqual(args[-2:], ["plan", "--non-interactive"])

    def test_apply_requires_terminal(self):
        result = self.run_cluster("apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("interactive terminal", result.stderr)
        self.assertFalse(self.record.exists())

    def test_interactive_menu_and_noninteractive_guard(self):
        master, slave = pty.openpty()
        try:
            process = subprocess.Popen(
                ["bash", str(ROOT / "ccf")], cwd=ROOT, env=self.env,
                stdin=slave, stdout=slave, stderr=slave,
            )
            os.close(slave)
            slave = None
            os.write(master, b"0\n")
            self.assertEqual(process.wait(timeout=10), 0)
        finally:
            if slave is not None:
                os.close(slave)
            os.close(master)
        result = subprocess.run(
            ["bash", str(ROOT / "ccf")], cwd=ROOT, env=self.env,
            text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("needs a terminal", result.stderr)
        result = subprocess.run(
            ["bash", str(ROOT / "awc"), "projects"], cwd=ROOT, env=self.env,
            text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Use ./ccf", result.stderr)

    def test_hosts_requires_explicit_inventory(self):
        result = subprocess.run(
            ["bash", str(ROOT / "bin/cluster"), "hosts", str(ROOT / "inventory/hosts.yml")],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Add the target hosts", result.stdout)
        self.assertFalse(self.record.exists())

    def test_hosts_accepts_ini_and_yaml_inventory(self):
        self.make_executable("uname", "#!/bin/sh\necho Linux\n")
        for suffix, contents in (
            ("ini", "[targets]\nnode ansible_connection=local\n"),
            ("yml", "all:\n  hosts:\n    node:\n      ansible_connection: local\n"),
        ):
            inventory = Path(self.tmp.name) / f"hosts.{suffix}"
            inventory.write_text(contents)
            result = subprocess.run(
                ["bash", str(ROOT / "bin/cluster"), "hosts", str(inventory)],
                cwd=ROOT, env=self.env, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(self.record.exists())

    def test_legacy_and_stage_selection_are_forwarded(self):
        config = json.loads(self.config.read_text())
        config.update(ccf_stack="legacy", ccf_stages=["infra", "k8s"],
                      ccf_docker_platform="linux/amd64")
        self.config.write_text(json.dumps(config))
        result = self.run_cluster("plan")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = json.loads(self.record.read_text())
        self.assertEqual(args[-5:], ["plan", "infra", "k8s", "--non-interactive", "--legacy"])
        self.assertEqual(args[args.index("--platform") + 1], "linux/amd64")

    def test_existing_ccf_project_identity_and_authentication(self):
        path = Path(self.tmp.name)
        cert, key = path / "cert.pem", path / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", str(key), "-out", str(cert), "-days", "1",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.headers.get("Authorization") != "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                    self.send_response(401)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "data": [{"id": 42, "organizationId": 7, "name": "target",
                              "status": "Ready", "health": "Healthy", "isKubernetes": True}],
                    "offset": 0, "limit": 100, "nextOffset": None,
                    "totalCount": 1, "hasMore": False,
                }).encode())

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        self.config.write_text(json.dumps({
            "ccf_api_url": f"https://localhost:{server.server_port}",
            "ccf_api_ca_path": str(cert),
            "ccf_organization_id": 7, "ccf_project_id": 42,
            "ccf_project_name": "target",
        }))
        self.env.update(TAIKUN_ACCESS_KEY="test-key", TAIKUN_SECRET_KEY="test-secret")
        result = self.run_cluster("project")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("target", result.stdout)
        self.assertNotIn("test-secret", result.stdout + result.stderr)

        env_file = path / "robot credentials.env"
        env_file.write_text(
            f'CCF_API_URL=https://localhost:{server.server_port}\n'
            f'CCF_CA_FILE="{cert}"\nCCF_DOMAIN=example\n'
            'CCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n'
            'AWC_REPO_URL=oci://example/awc\n'
        )
        result = subprocess.run(
            ["bash", str(ROOT / "bin/cluster"), "projects", str(env_file)],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("target", result.stdout)
        self.assertNotIn("test-secret", result.stdout + result.stderr)

        for command in (
            ["bash", str(ROOT / "ccf"), "projects", "--env", str(env_file)],
            ["make", "-s", "projects", f"AWC_ENV_FILE={env_file}"],
        ):
            result = subprocess.run(
                command, cwd=ROOT, env=self.env, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("target", result.stdout)
            self.assertNotIn("test-secret", result.stdout + result.stderr)

        data = json.loads(self.config.read_text())
        data["ccf_project_name"] = "different"
        self.config.write_text(json.dumps(data))
        result = self.run_cluster("project")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stdout)

        self.env["TAIKUN_SECRET_KEY"] = "wrong-secret"
        result = self.run_cluster("project")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HTTP status 401", result.stdout)
        self.assertNotIn("wrong-secret", result.stdout + result.stderr)

    def test_dotenv_user_login_overrides_and_pagination(self):
        path = Path(self.tmp.name)
        cert, key = path / "cert.pem", path / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", str(key), "-out", str(cert), "-days", "1",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                body = json.loads(self.rfile.read(length))
                if self.path != "/api/v1/auth/login" or body != {
                    "email": "operator@example.com", "password": "override-secret",
                    "domainName": "example",
                }:
                    self.send_response(401)
                    self.end_headers()
                    return
                self.respond({"token": "private-token"})

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer private-token":
                    self.send_response(401)
                    self.end_headers()
                    return
                query = urllib.parse.urlsplit(self.path)
                if query.path == "/api/v1/users/userinfo":
                    self.respond({"data": {"domain": {"domainId": 10}}})
                    return
                if query.path == "/api/v1/organizations/list":
                    if urllib.parse.parse_qs(query.query) != {"DomainId": ["10"]}:
                        self.send_response(400)
                        self.end_headers()
                        return
                    self.respond([
                        {"id": 7, "name": "team-a", "domainId": 10},
                        {"id": 8, "name": "team-b", "domainId": 10},
                        {"id": 9, "name": "other", "domainId": 11},
                    ])
                    return
                offset = int(urllib.parse.parse_qs(query.query)["Offset"][0])
                if query.path != "/api/v1/projects" or offset not in (0, 1):
                    self.send_response(400)
                    self.end_headers()
                    return
                self.respond({"offset": offset, "limit": 100, "totalCount": 2,
                              "nextOffset": 1 if offset == 0 else None,
                              "hasMore": offset == 0,
                              "data": [{"id": offset + 1, "name": f"project-{offset + 1}",
                                        "organizationId": 7, "status": "Ready"}]})

            def respond(self, obj):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(obj).encode())

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        env_file = path / "operator config.env"
        env_file.write_text(
            f'CCF_API_URL="https://localhost:{server.server_port}"\n'
            f'CCF_CA_FILE="{cert}"\nCCF_DOMAIN=example\n'
            'CCF_EMAIL=operator@example.com\nCCF_PASSWORD=file-secret\n'
        )
        self.env["CCF_PASSWORD"] = "override-secret"
        result = subprocess.run(
            ["bash", str(ROOT / "bin/cluster"), "projects", str(env_file)],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("project-1", result.stdout)
        self.assertIn("project-2", result.stdout)
        for secret in ("file-secret", "override-secret", "private-token"):
            self.assertNotIn(secret, result.stdout + result.stderr)

        env = self.env.copy()
        env["CCF_AUTOMATION_ENV_FILE"] = str(env_file)
        context_command = [
            "ansible-playbook", "-i", str(ROOT / "inventory/hosts.yml"),
            str(ROOT / "playbooks/ccf-context.yml"),
        ]
        result = subprocess.run(context_command, cwd=ROOT, env=env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CCF_ORGANIZATION", result.stdout)
        env["CCF_ORGANIZATION"] = "team-b"
        result = subprocess.run(context_command, cwd=ROOT, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("team-b", result.stdout)
        self.assertNotIn("team-a", result.stdout)
        for secret in ("file-secret", "override-secret", "private-token"):
            self.assertNotIn(secret, result.stdout + result.stderr)
        result = subprocess.run(
            ["bash", str(ROOT / "ccf"), "context", "--env", str(env_file)],
            cwd=ROOT, env=env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("team-b", result.stdout)

    def test_dotenv_does_not_execute_shell(self):
        env_file = Path(self.tmp.name) / "settings.env"
        marker = Path(self.tmp.name) / "injected"
        env_file.write_text(f'CCF_PASSWORD="$(touch {marker})"\n')
        result = subprocess.run(
            ["python3", str(ROOT / "scripts/read-env.py"), str(env_file)],
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(json.loads(result.stdout)["CCF_PASSWORD"], f"$(touch {marker})")

    def test_dotenv_rejects_duplicate_values(self):
        env_file = Path(self.tmp.name) / "settings.env"
        env_file.write_text("CCF_DOMAIN=first\nCCF_DOMAIN=second\n")
        result = subprocess.run(
            ["bash", str(ROOT / "bin/cluster"), "projects", str(env_file)],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid or duplicate settings", result.stdout)

    def test_health_checks_node_readiness(self):
        self.make_executable("kubectl", """#!/usr/bin/env python3
import json, os
print(json.dumps({"items": [{"metadata": {"name": "node-1"}, "status": {"conditions": [{"type": "Ready", "status": os.environ["NODE_READY"]}]}}]}))
""")
        self.env["NODE_READY"] = "True"
        ready = self.run_cluster("health")
        self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
        self.env["NODE_READY"] = "False"
        failed = self.run_cluster("health")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("not Ready", failed.stdout)


if __name__ == "__main__":
    unittest.main()
