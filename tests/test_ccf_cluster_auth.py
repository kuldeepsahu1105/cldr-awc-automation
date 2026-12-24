import http.server
import importlib.util
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from urllib.error import URLError


MODULES = (Path(__file__).resolve().parents[1] / "collections/ansible_collections/"
           "cldr/automation/plugins/modules")
ROOT = Path(__file__).resolve().parents[1]


class Finished(Exception):
    def __init__(self, result):
        self.result = result


class FakeModule:
    check_mode = False

    def __init__(self, params):
        self.params = params

    def fail_json(self, **result):
        raise Finished(dict(failed=True, **result))

    def exit_json(self, **result):
        raise Finished(result)


def load(name):
    basic = types.ModuleType("ansible.module_utils.basic")
    basic.AnsibleModule = None
    urls = types.ModuleType("ansible.module_utils.urls")
    urls.open_url = None
    stubs = {"ansible": types.ModuleType("ansible"),
             "ansible.module_utils": types.ModuleType("ansible.module_utils"),
             "ansible.module_utils.basic": basic, "ansible.module_utils.urls": urls}
    spec = importlib.util.spec_from_file_location(name, MODULES / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


class ClusterAuthenticationTest(unittest.TestCase):
    def setUp(self):
        common = {"api_url": "https://ccf.example.com", "ca_path": None,
                  "token": None, "access_key": None, "secret_key": None}
        self.modules = {
            "ccf_project": dict(common, action="list"),
            "ccf_project_app": dict(common, action="list", organization_id=7, project_id=42),
            "ccf_project_quota": dict(common, organization_id=7, project_id=42, server_cpu=8,
                                      server_ram_gib=32, server_disk_gib=100, vm_cpu=None,
                                      vm_ram_gib=None, vm_volume_size_gib=None),
            "ccf_project_flavors": dict(common, organization_id=7, project_id=42,
                                        cloud_credential_id=9, flavors=["small"]),
            "ccf_project_nodes": dict(common, project_id=42, name_prefix="team", worker_count=1,
                                      master_count=1, worker_flavor="small", master_flavor="small",
                                      bastion_flavor="small", worker_disk_gib=100, master_disk_gib=100,
                                      bastion_disk_gib=30),
            "ccf_project_deployment": dict(common, organization_id=7, project_id=42,
                                           project_name="team-awc", pending_changes=False,
                                           retries=1, delay=0),
            "ccf_kubeconfig": dict(common, project_id=42, name="team-kubeconfig", dest="/tmp/kubeconfig"),
        }

    def run_module(self, name, params):
        module = load(name)
        calls = []

        def request(url, **kwargs):
            calls.append(kwargs)
            raise URLError("unavailable")

        with patch.object(module, "AnsibleModule", return_value=FakeModule(params)), \
                patch.object(module, "open_url", side_effect=request), \
                patch.object(module.time, "sleep"), \
                self.assertRaises(Finished) as result:
            module.main()
        return result.exception.result, calls

    def test_domain_admin_token_and_robot_credentials_reach_api(self):
        for name, defaults in self.modules.items():
            for kind, credentials in (
                    ("domain_admin", {"token": "admin-token"}),
                    ("robot", {"access_key": "robot-key", "secret_key": "robot-secret"})):
                with self.subTest(module=name, kind=kind):
                    result, calls = self.run_module(name, dict(defaults, **credentials))
                    self.assertTrue(result["failed"])
                    self.assertIn("connectivity", result["msg"])
                    self.assertTrue(calls)
                    for call in calls:
                        self.assertTrue(call["validate_certs"])
                        self.assertEqual(call["follow_redirects"], "none")
                        self.assertFalse(call["use_netrc"])
                        if kind == "domain_admin":
                            self.assertEqual(call["headers"]["Authorization"], "Bearer admin-token")
                            self.assertFalse(call["force_basic_auth"])
                            self.assertIsNone(call["url_username"])
                            self.assertIsNone(call["url_password"])
                        else:
                            self.assertNotIn("Authorization", call["headers"])
                            self.assertTrue(call["force_basic_auth"])
                            self.assertEqual(call["url_username"], "robot-key")
                            self.assertEqual(call["url_password"], "robot-secret")
                    self.assertNotIn("admin-token", str(result))
                    self.assertNotIn("robot-secret", str(result))

    def test_incomplete_or_mixed_credentials_are_rejected(self):
        for name, defaults in self.modules.items():
            for credentials in ({}, {"access_key": "robot-key"},
                                {"token": "admin-token", "access_key": "robot-key",
                                 "secret_key": "robot-secret"}):
                with self.subTest(module=name, credentials=list(credentials)):
                    result, calls = self.run_module(name, dict(defaults, **credentials))
                    self.assertTrue(result["failed"])
                    self.assertIn("authentication method", result["msg"])
                    self.assertEqual(calls, [])


class ClusterAuthenticationWorkflowTest(unittest.TestCase):
    def test_domain_login_and_robot_project_listing(self):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                body = json.loads(self.rfile.read(length))
                requests.append((self.path, body))
                if self.path != "/api/v1/auth/login":
                    self.send_error(404)
                    return
                self.respond({"token": "admin-token"})

            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization")))
                if not self.path.startswith("/api/v1/projects?"):
                    self.send_error(404)
                    return
                self.respond({"data": [], "totalCount": 0, "offset": 0,
                              "hasMore": False, "nextOffset": None})

            def respond(self, value):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env_file = path / "awc.env"
                base = (f"CCF_API_URL=https://localhost:{server.server_port}\n"
                        f"CCF_CA_FILE={cert}\nCCF_DOMAIN=example\n")
                env = {key: value for key, value in os.environ.items()
                       if not key.startswith("CCF_") and key not in ("PREFIX", "AWC_ENV_FILE")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

                def run():
                    return subprocess.run(
                        ["ansible-playbook", "-i", "inventory/hosts.yml", "playbooks/manage-ccf-project.yml",
                         "-e", '{"ccf_project_action":"list"}'],
                        cwd=ROOT, env=env, text=True, capture_output=True,
                    )

                env_file.write_text(base + "CCF_EMAIL=admin@example.com\nCCF_PASSWORD=admin-password\n")
                admin = run()
                self.assertEqual(admin.returncode, 0, admin.stdout + admin.stderr)
                self.assertEqual(requests[0], ("/api/v1/auth/login",
                                              {"email": "admin@example.com", "password": "admin-password",
                                               "domainName": "example"}))
                self.assertEqual(requests[1][1], "Bearer admin-token")
                requests.clear()
                env_file.write_text(base + "CCF_ACCESS_KEY=robot-key\nCCF_SECRET_KEY=robot-secret\n")
                robot = run()
                self.assertEqual(robot.returncode, 0, robot.stdout + robot.stderr)
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0][1], "Basic cm9ib3Qta2V5OnJvYm90LXNlY3JldA==")
                for result in (admin, robot):
                    for secret in ("admin-password", "admin-token", "robot-secret"):
                        self.assertNotIn(secret, result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
