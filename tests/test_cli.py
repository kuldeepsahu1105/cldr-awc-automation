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
                    "CCF_ACCESS_PROFILE_NAME", "CCF_ACCESS_ALLOWED_HOSTS", "EXTERNAL_CIDRS", "CCF_SSH_USER", "CCF_SSH_PUBLIC_KEY",
                    "CCF_SSH_PUBLIC_KEY_FILE", "CCF_SSH_KEY_DIR", "CCF_ROBOT_NAME", "CCF_ROBOT_SCOPES",
                    "CCF_ROBOT_CREDENTIAL_DIR", "CCF_PROJECT_NAME", "CCF_PROJECT_MONITORING",
                    "CCF_CLOUD_CREDENTIAL_NAME", "CCF_STANDALONE_PROFILE_NAME",
                    "CCF_CATALOG_NAME", "CCF_CATALOG_DESCRIPTION",
                    "AWC_ENV_FILE", "PREFIX"):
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
        self.assertIn("Installer image: example.invalid/installer:test", result.stdout)
        self.assertIn("Installer version: test", result.stdout)
        args = json.loads(self.record.read_text())
        self.assertIn(f"type=bind,src={self.config_dir},dst=/config", args)
        self.assertIn(f"type=bind,src={self.kubeconfig},dst=/root/.kube/config,readonly", args)
        self.assertEqual(args[-4:], ["--phase", "provision-infra", "--dry-run", "--non-interactive"])
        self.assertIn("not a saved Terraform plan", result.stdout)

    def test_installer_version_handles_registry_port_and_digest(self):
        config = json.loads(self.config.read_text())
        config["ccf_install_image"] = "example.invalid:5000/installer:2.0.0-b.27@sha256:1234"
        self.config.write_text(json.dumps(config))
        result = self.run_cluster("plan")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Installer image: " + config["ccf_install_image"], result.stdout)
        self.assertIn("Installer version: 2.0.0-b.27", result.stdout)

        config["ccf_install_image"] = "example.invalid:5000/installer@sha256:1234"
        self.config.write_text(json.dumps(config))
        result = self.run_cluster("plan")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Installer version: not specified", result.stdout)

    def test_apply_blocks_unverified_security_group_ingress(self):
        result = self.run_cluster("apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("security-group ingress cannot be verified", result.stderr)
        self.assertFalse(self.record.exists())

    def test_direct_installer_apply_blocks_unverified_security_group_ingress(self):
        result = subprocess.run(
            ["ansible-playbook", "-i", "inventory/hosts.yml",
             "-e", f"@{self.config}", "-e", "ccf_operation=apply",
             "playbooks/run-ccf-installer.yml"],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("security-group ingress cannot be verified", result.stdout)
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
        self.assertIn("Usage:", result.stderr)
        result = subprocess.run(
            ["bash", str(ROOT / "ccf"), "projects", "--env", "ignored"],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_interactive_menu_uses_config_without_prompting(self):
        env_file = Path(self.tmp.name) / "awc.env"
        env_file.touch()
        env = self.env.copy()
        env["AWC_ENV_FILE"] = str(env_file)
        self.make_executable("ansible-playbook", """#!/usr/bin/env python3
import os
with open(os.environ["RECORD"], "w") as f:
    f.write(os.environ["CCF_AUTOMATION_ENV_FILE"])
""")
        master, slave = pty.openpty()
        process = None
        try:
            process = subprocess.Popen(
                ["bash", str(ROOT / "ccf")], cwd=ROOT, env=env,
                stdin=slave, stdout=slave, stderr=slave,
            )
            os.close(slave)
            slave = None
            chunks = []

            def read_output():
                try:
                    while True:
                        chunk = os.read(master, 8192)
                        if not chunk:
                            break
                        chunks.append(chunk)
                except OSError:
                    pass

            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            os.write(master, b"1\n0\n")
            self.assertEqual(process.wait(timeout=10), 0)
            reader.join(timeout=2)
            output = b"".join(chunks).decode()
            self.assertNotIn("Configuration file", output)
            self.assertEqual(self.record.read_text(), str(env_file))
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
            if slave is not None:
                os.close(slave)
            os.close(master)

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

    def test_legacy_and_stage_selection_are_rejected(self):
        config = json.loads(self.config.read_text())
        config.update(ccf_stack="legacy", ccf_stages=["infra", "k8s"],
                      ccf_docker_platform="linux/amd64")
        self.config.write_text(json.dumps(config))
        result = self.run_cluster("plan")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported installer operation, stack, stage selection or preview phase", result.stdout)
        self.assertFalse(self.record.exists())

    def test_installer_preview_selects_native_phase(self):
        config = json.loads(self.config.read_text())
        config["ccf_installer_phase"] = "cluster-vars"
        self.config.write_text(json.dumps(config))
        result = self.run_cluster("plan")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = json.loads(self.record.read_text())
        self.assertEqual(args[-4:], ["--phase", "cluster-vars", "--dry-run", "--non-interactive"])
        self.assertIn("not a saved Terraform plan", result.stdout)

        config["ccf_installer_phase"] = "unknown"
        self.config.write_text(json.dumps(config))
        self.record.unlink()
        result = self.run_cluster("plan")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.record.exists())

    def test_unsupported_installer_commands_fail_without_running_image(self):
        for action in ("validate", "status"):
            with self.subTest(action=action):
                result = self.run_cluster(action)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("does not provide a standalone", result.stdout)
                self.assertFalse(self.record.exists())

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

        wrapper_env = self.env.copy()
        wrapper_env["AWC_ENV_FILE"] = str(env_file)
        for command in (
            ["bash", str(ROOT / "ccf"), "projects"],
            ["make", "-s", "projects", f"AWC_ENV_FILE={env_file}"],
        ):
            result = subprocess.run(
                command, cwd=ROOT, env=wrapper_env, text=True, capture_output=True,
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
            str(ROOT / "playbooks/show-ccf-context.yml"),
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
        env["AWC_ENV_FILE"] = str(env_file)
        result = subprocess.run(
            ["bash", str(ROOT / "ccf"), "context"],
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

    def test_access_profile_create_reuse_update_and_ambiguity(self):
        path = Path(self.tmp.name)
        cert, key = path / "cert.pem", path / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", str(key), "-out", str(cert), "-days", "1",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        state = {"profiles": [], "users": [], "hosts": [], "writes": []}

        class Handler(http.server.BaseHTTPRequestHandler):
            def respond(self, obj, status=200):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(obj).encode())

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                body = json.loads(self.rfile.read(length))
                if self.path == "/api/v1/auth/login":
                    if body != {"email": "operator@example.com", "password": "private-password", "domainName": "example"}:
                        self.respond({}, 401)
                    else:
                        self.respond({"token": "private-token"})
                    return
                if self.headers.get("Authorization") != "Bearer private-token":
                    self.respond({}, 401)
                    return
                state["writes"].append((self.path, body))
                if self.path == "/api/v1/accessprofiles/create":
                    state["profiles"].append({"id": 42, "name": body["name"], "organizationId": body["organizationId"], "isLocked": False})
                    state["users"] = [{"id": 21, **body["sshUsers"][0]}]
                    state["hosts"] = [{"id": index + 1, "accessProfileId": 42,
                                       "accessProfileName": body["name"], **host}
                                      for index, host in enumerate(body.get("allowedHosts", []))]
                    self.respond({"id": "42", "status": 200, "isError": False})
                elif self.path == "/api/v1/allowedhost/create":
                    state["hosts"].append({"id": len(state["hosts"]) + 1,
                                           "accessProfileName": "team-awc-node-ssh", **body})
                    self.respond({"id": str(len(state["hosts"])), "status": 200, "isError": False})
                elif self.path == "/api/v1/sshusers/edit":
                    state["users"] = [{"id": body["id"], "name": body["name"], "sshPublicKey": body["sshPublicKey"]}]
                    self.respond({})
                elif self.path == "/api/v1/sshusers/create":
                    state["users"].append({"id": 22, "name": body["name"], "sshPublicKey": body["sshPublicKey"]})
                    self.respond({"id": "22", "status": 200, "isError": False})
                else:
                    self.respond({}, 404)

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer private-token":
                    self.respond({}, 401)
                    return
                query = urllib.parse.urlsplit(self.path)
                if query.path == "/api/v1/users/userinfo":
                    self.respond({"data": {"domain": {"domainId": 10}}})
                elif query.path == "/api/v1/organizations/list":
                    self.respond([{"id": 7, "name": "team", "domainId": 10}])
                elif query.path == "/api/v1/accessprofiles":
                    params = urllib.parse.parse_qs(query.query)
                    if params.get("OrganizationId") != ["7"]:
                        self.respond({}, 400)
                        return
                    offset = int(params["Offset"][0])
                    page = state["profiles"][offset:offset + 1]
                    more = offset + len(page) < len(state["profiles"])
                    self.respond({"data": page, "offset": offset, "limit": 100,
                                  "totalCount": len(state["profiles"]), "hasMore": more,
                                  "nextOffset": offset + len(page) if more else None})
                elif query.path == "/api/v1/sshusers/list/42":
                    self.respond(state["users"])
                elif query.path == "/api/v1/allowedhost/list/42":
                    params = urllib.parse.parse_qs(query.query)
                    offset = int(params["Offset"][0])
                    self.respond({"data": state["hosts"][offset:offset + 1],
                                  "totalCount": len(state["hosts"])})
                else:
                    self.respond({}, 404)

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
        public_key_file = path / "operator public key.pub"
        public_key_file.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeExample test\n")
        env_file = path / "awc.env"
        env_file.write_text(
            f'CCF_API_URL=https://localhost:{server.server_port}\nCCF_CA_FILE="{cert}"\n'
            'CCF_DOMAIN=example\nCCF_EMAIL=operator@example.com\nCCF_PASSWORD=private-password\n'
            'PREFIX=team\n'
            f'CCF_SSH_PUBLIC_KEY_FILE="{public_key_file}"\n'
        )
        env = self.env.copy()
        env.pop("CCF_AUTOMATION_ENV_FILE", None)
        env["AWC_ENV_FILE"] = str(env_file)
        command = ["ansible-playbook", "-i", str(ROOT / "inventory/hosts.yml"),
                   str(ROOT / "playbooks/configure-ccf-access-profile.yml")]

        def run():
            return subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True)

        result = subprocess.run(command + ["--check"], cwd=ROOT, env=env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Check mode is not supported", result.stdout)
        self.assertEqual(state["writes"], [])
        injected = path / "injected"
        env["CCF_ACCESS_ALLOWED_HOSTS"] = f"$(touch {injected})"
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must contain a JSON list", result.stdout)
        self.assertFalse(injected.exists())
        self.assertEqual(state["writes"], [])
        env.pop("CCF_ACCESS_ALLOWED_HOSTS")
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("require explicit restricted", result.stdout)
        self.assertEqual(state["writes"], [])
        initial_env = env_file.read_text()
        env_file.write_text(initial_env + 'EXTERNAL_CIDRS="192.0.2.0/24"\n')
        result = subprocess.run(["bash", str(ROOT / "ccf"), "access-profile"],
                                cwd=ROOT, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([entry[0] for entry in state["writes"]], ["/api/v1/accessprofiles/create"])
        self.assertEqual(state["writes"][0][1]["name"], "team-awc-node-ssh")
        self.assertEqual(state["writes"][0][1]["allowedHosts"],
                         [{"ipAddress": "192.0.2.0", "maskBits": 24, "description": None}])
        self.assertEqual(state["users"][0]["name"], "awcadmin")
        self.assertNotIn("private-password", result.stdout + result.stderr)
        self.assertNotIn("private-token", result.stdout + result.stderr)
        env["EXTERNAL_CIDRS"] = "198.51.100.0/24"
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the common ingress CIDRs", result.stdout)
        self.assertEqual(len(state["writes"]), 1)
        env.pop("EXTERNAL_CIDRS")
        env_file.write_text(initial_env)
        result = run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(state["writes"]), 1)
        env["CCF_ACCESS_ALLOWED_HOSTS"] = "invalid"
        result = subprocess.run(command + ["-e", json.dumps({
            "ccf_access_allowed_hosts": [{"cidr": "192.0.2.0/24"}]})],
            cwd=ROOT, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(state["writes"]), 1)
        env.pop("CCF_ACCESS_ALLOWED_HOSTS")
        state["hosts"][0]["maskBits"] = 0
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unrestricted", result.stdout)
        self.assertEqual(len(state["writes"]), 1)
        state["hosts"][0]["maskBits"] = 24
        state["users"] = []
        result = run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state["writes"][-1][0], "/api/v1/sshusers/create")
        env["CCF_SSH_PUBLIC_KEY_FILE"] = ""
        env["CCF_SSH_PUBLIC_KEY"] = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIChanged test"
        result = run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state["writes"][-1][0], "/api/v1/sshusers/edit")
        self.assertEqual(state["users"][0]["sshPublicKey"], env["CCF_SSH_PUBLIC_KEY"])
        state["profiles"].append({"id": 43, "name": "team-awc-node-ssh", "organizationId": 7, "isLocked": False})
        writes_before = len(state["writes"])
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Multiple matching access profiles", result.stdout)
        self.assertEqual(len(state["writes"]), writes_before)
        state["profiles"].pop()
        state["profiles"][0]["isLocked"] = True
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("locked", result.stdout)
        self.assertEqual(len(state["writes"]), writes_before)
        state["profiles"][0]["isLocked"] = False
        state["users"].append(dict(state["users"][0], id=999))
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Multiple matching SSH users", result.stdout)
        self.assertEqual(len(state["writes"]), writes_before)
        state["users"].pop()
        env["CCF_SSH_PUBLIC_KEY"] = ""
        env["CCF_SSH_KEY_DIR"] = str(path / "scoped-ssh")
        previous_key = state["users"][0]["sshPublicKey"]
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("generated keys never replace an existing key", result.stdout)
        self.assertEqual(state["users"][0]["sshPublicKey"], previous_key)
        self.assertEqual(len(state["writes"]), writes_before)

    def test_robot_creation_persistence_reuse_and_uncertain_failure(self):
        path = Path(self.tmp.name)
        cert, key = path / "cert.pem", path / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", str(key), "-out", str(cert), "-days", "1",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        state = {"robots": [{
            "userId": "other-robot", "domainId": 10, "organizationId": 7,
            "name": "unrelated", "accessKey": "unrelated-access",
            "isActive": True, "scopes": ["catalog", "projects"],
        }], "creates": 0, "fail_create": False}

        class Handler(http.server.BaseHTTPRequestHandler):
            def respond(self, obj, status=200):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(obj).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/v1/auth/login":
                    if body != {"email": "operator@example.com", "password": "login-private", "domainName": "example"}:
                        self.respond({}, 401)
                    else:
                        self.respond({"token": "token-private"})
                    return
                if self.headers.get("Authorization") != "Bearer token-private":
                    self.respond({}, 401)
                    return
                if self.path == "/api/v1/robot/checker":
                    self.respond({})
                elif self.path == "/api/v1/robot/create":
                    state["creates"] += 1
                    if body.get("scopes") != ["catalog", "projects"] or body.get("organizationId") != 7:
                        self.respond({}, 400)
                        return
                    state["robots"].append({
                        "userId": "robot-1", "domainId": body["domainId"],
                        "organizationId": body["organizationId"], "name": body["name"],
                        "accessKey": "robot-access-private", "isActive": True,
                        "scopes": body["scopes"],
                    })
                    if state["fail_create"]:
                        self.respond({}, 500)
                    else:
                        self.respond({"accessKey": "robot-access-private", "secretKey": "robot-secret-private"})
                else:
                    self.respond({}, 404)

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer token-private":
                    self.respond({}, 401)
                    return
                query = urllib.parse.urlsplit(self.path)
                if query.path == "/api/v1/users/userinfo":
                    self.respond({"data": {"domain": {"domainId": 10}}})
                elif query.path == "/api/v1/organizations/list":
                    self.respond([{"id": 7, "name": "team", "domainId": 10}])
                elif query.path == "/api/v1/robot/scope-list":
                    self.respond([{"key": "projects"}, {"key": "catalog"}])
                elif query.path == "/api/v1/robot/list":
                    params = urllib.parse.parse_qs(query.query)
                    if params.get("DomainId") != ["10"] or params.get("OrganizationId") != ["7"]:
                        self.respond({}, 400)
                        return
                    offset = int(params["Offset"][0])
                    page = state["robots"][offset:offset + 1]
                    more = offset + len(page) < len(state["robots"])
                    self.respond({"data": page, "offset": offset, "limit": 100,
                                  "totalCount": len(state["robots"]), "hasMore": more,
                                  "nextOffset": offset + len(page) if more else None})
                else:
                    self.respond({}, 404)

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

        env_file = path / "awc.env"
        env_file.write_text(
            f'CCF_API_URL=https://localhost:{server.server_port}\nCCF_CA_FILE="{cert}"\n'
            'CCF_DOMAIN=example\nCCF_EMAIL=operator@example.com\nCCF_PASSWORD=login-private\n'
            'PREFIX=team\n'
        )
        env = self.env.copy()
        env["AWC_ENV_FILE"] = str(env_file)
        env["CCF_ROBOT_CREDENTIAL_DIR"] = str(path / "private credentials")
        command = ["ansible-playbook", "-i", str(ROOT / "inventory/hosts.yml"),
                   str(ROOT / "playbooks/configure-ccf-robot-user.yml")]

        def run():
            return subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True)

        result = subprocess.run(command + ["--check"], cwd=ROOT, env=env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Check mode is not supported", result.stdout)
        self.assertEqual(state["creates"], 0)
        result = run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        credential_files = list(Path(env["CCF_ROBOT_CREDENTIAL_DIR"]).glob("team-awc-robot-org-7-*.json"))
        self.assertEqual(len(credential_files), 1)
        credentials = credential_files[0]
        pending = credentials.with_name(credentials.name + ".pending")
        self.assertEqual(credentials.stat().st_mode & 0o777, 0o600)
        self.assertEqual(credentials.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(json.loads(credentials.read_text())["secretKey"], "robot-secret-private")
        self.assertFalse(pending.exists())
        self.assertEqual(state["creates"], 1)
        for secret in ("login-private", "token-private", "robot-access-private", "robot-secret-private"):
            self.assertNotIn(secret, result.stdout + result.stderr)
        result = run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state["creates"], 1)
        legacy = credentials.parent / "team-awc-robot-org-7.json"
        credentials.rename(legacy)
        result = run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state["creates"], 1)
        self.assertFalse(credentials.exists())
        legacy.rename(credentials)
        credentials.chmod(0o644)
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("storage is not private", result.stdout)
        self.assertEqual(state["creates"], 1)
        credentials.chmod(0o600)
        remote_robot = state["robots"].pop()
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("only in CCF or only locally", result.stdout)
        self.assertEqual(state["creates"], 1)
        state["robots"].append(remote_robot)
        record = json.loads(credentials.read_text())
        record["accessKey"] = "different"
        credentials.write_text(json.dumps(record))
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("do not match", result.stdout)
        self.assertEqual(state["creates"], 1)
        credentials.unlink()
        unrelated_file = path / "unrelated.txt"
        unrelated_file.write_text("unchanged")
        credentials.symlink_to(unrelated_file)
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("storage is not private", result.stdout)
        self.assertEqual(unrelated_file.read_text(), "unchanged")
        credentials.unlink()
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("only in CCF or only locally", result.stdout)
        self.assertEqual(state["creates"], 1)
        state["robots"].clear()
        env["CCF_ROBOT_SCOPES"] = "not-a-ccf-scope"
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Robot scopes must be", result.stdout)
        self.assertEqual(state["creates"], 1)
        env.pop("CCF_ROBOT_SCOPES")
        state["fail_create"] = True
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(pending.exists())
        self.assertEqual(state["creates"], 2)
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("creation is pending", result.stdout)
        self.assertEqual(state["creates"], 2)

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
