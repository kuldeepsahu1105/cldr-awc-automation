import contextlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
UTILITY_PATH = ROOT / "scripts/awc_service_oauth.py"
SPEC = importlib.util.spec_from_file_location("awc_service_oauth", UTILITY_PATH)
UTILITY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UTILITY)


class OAuthHandler(http.server.BaseHTTPRequestHandler):
    requests = []

    def do_GET(self):
        self.requests.append(("GET", self.path, dict(self.headers)))
        if self.path == "/":
            self.send_response(302)
            self.send_header("Location", "/sso")
            self.end_headers()
            return
        self.send_error(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.requests.append(("POST", self.path, dict(self.headers), body))
        if self.path == "/sso":
            if self.headers.get("Authorization") != "Basic YWRtaW46YWRtaW4tcGFzc3dvcmQ=":
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="AWC"')
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Set-Cookie", "hadoop-jwt=test-cookie; Path=/; Secure")
            self.end_headers()
            return
        if self.path == "/api/v0/auth/access-keys/credentials":
            if self.headers.get("Cookie") != "hadoop-jwt=test-cookie":
                self.send_error(401)
                return
            if json.loads(body) != {"description": "AWC test OAuth utility"}:
                self.send_error(400)
                return
            payload = json.dumps({
                "client_id": "test-client",
                "client_secret": "test-secret",
            }).encode()
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.send_error(404)

    def log_message(self, *_):
        pass


class QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


class AwcServiceOAuthTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name)
        self.cert = self.path / "cert.pem"
        self.key = self.path / "key.pem"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(self.key), "-out", str(self.cert), "-days", "1",
                "-subj", "/CN=console.example.test",
                "-addext", "basicConstraints=critical,CA:TRUE",
                "-addext", "subjectAltName=DNS:console.example.test,DNS:broker.example.test",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        OAuthHandler.requests = []
        self.server = QuietThreadingHTTPServer(("127.0.0.1", 0), OAuthHandler)
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(self.cert, self.key)
        self.server.socket = server_context.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.console_url = "https://console.example.test:%d" % self.server.server_port
        self.broker_url = "https://broker.example.test:%d" % self.server.server_port
        self.env_file = self.path / "awc.env"
        self.env_file.write_text(
            'AWC_API_URL="%s"\n'
            'AWC_ADMIN_USERNAME="admin"\n'
            'AWC_ADMIN_PASSWORD="admin-password"\n'
            'AWC_CA_FILE="%s"\n' % (self.console_url, self.cert)
        )
        self.env_file.chmod(0o600)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temporary.cleanup()

    def run_utility(self, *arguments, extra_env=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        original_getaddrinfo = socket.getaddrinfo

        def resolve(host, port, *args, **kwargs):
            if host in ("console.example.test", "broker.example.test"):
                host = "127.0.0.1"
            return original_getaddrinfo(host, port, *args, **kwargs)

        with mock.patch.object(socket, "getaddrinfo", side_effect=resolve):
            with mock.patch.dict(os.environ, extra_env or {}, clear=False):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    try:
                        UTILITY.main(list(arguments))
                        return 0, stdout.getvalue(), stderr.getvalue()
                    except SystemExit as error:
                        return error.code, stdout.getvalue(), stderr.getvalue()

    def service_args(self, command, output):
        return (
            command,
            "--broker", self.broker_url,
            "--env-file", str(self.env_file),
            "--output-dir", str(output),
            "--description", "AWC test OAuth utility",
        )

    def test_info_returns_verified_oauth_metadata(self):
        code, stdout, stderr = self.run_utility(
            "info", "--console-url", self.console_url, "--ca-file", str(self.cert),
        )
        metadata = json.loads(stdout)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            metadata["jwks_url"],
            "https://knox.example.test" + UTILITY.JWKS_PATH,
        )
        self.assertEqual(metadata["issuer"], UTILITY.ISSUER)
        self.assertEqual(metadata["token_url"], self.console_url + UTILITY.TOKEN_PATH)
        self.assertEqual(len(metadata["required_console_settings"]), 2)
        self.assertIn("BEGIN CERTIFICATE", __import__("base64").b64decode(
            metadata["console_ca_certificate_base64"],
        ).decode())
        self.assertFalse(OAuthHandler.requests)

    def test_info_rejects_untrusted_console_certificate(self):
        code, stdout, stderr = self.run_utility(
            "info", "--console-url", self.console_url,
        )
        self.assertEqual(code, 2)
        self.assertIn("certificate verification remains enabled", stderr)
        self.assertNotIn("BEGIN CERTIFICATE", stdout)

    def test_kafka_artifacts_are_protected_and_do_not_print_credentials(self):
        output = self.path / "kafka-output"
        code, stdout, stderr = self.run_utility(*self.service_args("kafka", output))
        self.assertEqual(code, 0, stderr)
        self.assertNotIn("test-secret", stdout + stderr)
        self.assertIn("access key was created", stdout)
        properties = output / "kafka.properties"
        self.assertIn("client.credentials.client.secret=test-secret", properties.read_text())
        self.assertTrue((output / "console.pem").exists())
        self.assertTrue((output / "kafka.pem").exists())
        self.assertEqual(output.stat().st_mode & 0o777, 0o700)
        for artifact in output.iterdir():
            self.assertEqual(artifact.stat().st_mode & 0o777, 0o600)
        created = [
            request for request in OAuthHandler.requests
            if request[0] == "POST" and request[1] == UTILITY.ACCESS_KEY_PATH
        ]
        self.assertEqual(len(created), 1)

    def test_nifi_uses_keytool_environment_password_and_protected_artifacts(self):
        output = self.path / "nifi-output"
        output.mkdir(mode=0o700)
        password_file = self.path / "truststore-password"
        password_file.write_text("long-private-password\n")
        password_file.chmod(0o600)
        fake_bin = self.path / "bin"
        fake_bin.mkdir(mode=0o700)
        keytool = fake_bin / "keytool"
        keytool.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib, sys\n"
            "args = sys.argv\n"
            "if '-storepass:env' not in args or 'AWC_NIFI_TRUSTSTORE_PASSWORD' not in __import__('os').environ:\n"
            "    raise SystemExit(4)\n"
            "pathlib.Path(args[args.index('-keystore') + 1]).write_bytes(b'test-pkcs12')\n"
        )
        keytool.chmod(0o700)
        environment = {"PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", "")}
        code, stdout, stderr = self.run_utility(
            *self.service_args("nifi", output),
            "--truststore-password-file", str(password_file),
            extra_env=environment,
        )
        self.assertEqual(code, 0, stderr)
        self.assertNotIn("test-secret", stdout + stderr)
        params = (output / "nifi_shared_parameter_group.txt").read_text()
        self.assertIn("client_secret=test-secret", params)
        self.assertIn("kafka_truststore_password=long-private-password", params)
        self.assertTrue((output / "console.p12").exists())
        self.assertTrue((output / "kafka.p12").exists())
        for artifact in output.iterdir():
            self.assertEqual(artifact.stat().st_mode & 0o777, 0o600)

    def test_ssb_sql_escapes_secret_and_uses_flink_oauth_classes(self):
        output = self.path / "ssb-output"
        code, stdout, stderr = self.run_utility(*self.service_args("ssb", output))
        self.assertEqual(code, 0, stderr)
        sql = (output / "ssb_flink.sql").read_text()
        self.assertIn("org.apache.flink.kafka.shaded.org.apache.kafka", sql)
        self.assertIn("clientSecret=\"test-secret\"", sql)
        self.assertIn("properties.bootstrap.servers", sql)
        self.assertNotIn("test-secret", stdout + stderr)
        self.assertEqual((output / "ssb_flink.sql").stat().st_mode & 0o777, 0o600)

    def test_existing_artifact_prevents_access_key_creation(self):
        output = self.path / "existing-output"
        output.mkdir(mode=0o700)
        (output / "kafka.properties").write_text("keep")
        code, stdout, stderr = self.run_utility(*self.service_args("kafka", output))
        self.assertEqual(code, 2)
        self.assertIn("Refusing to overwrite", stderr)
        self.assertFalse(any(
            request[0] == "POST" and request[1] == UTILITY.ACCESS_KEY_PATH
            for request in OAuthHandler.requests
        ))

    def test_existing_complete_artifacts_are_reused_and_conflicts_are_rejected(self):
        output = self.path / "reusable-output"
        args = self.service_args("kafka", output)
        code, _, stderr = self.run_utility(*args)
        self.assertEqual(code, 0, stderr)
        original = (output / "awc-client-credentials.json").read_bytes()
        code, stdout, stderr = self.run_utility(*args)
        self.assertEqual(code, 0, stderr)
        self.assertIn("Reusing existing OAuth artifacts", stdout)
        self.assertEqual(sum(r[0] == "POST" and r[1] == UTILITY.ACCESS_KEY_PATH for r in OAuthHandler.requests), 1)

        code, _, stderr = self.run_utility(*args, "--console-url", "https://console.other.test")
        self.assertEqual(code, 2)
        self.assertIn("different settings", stderr)
        self.assertEqual((output / "awc-client-credentials.json").read_bytes(), original)
        properties = output / "kafka.properties"
        original_properties = properties.read_bytes()
        properties.write_bytes(b"modified")
        code, _, stderr = self.run_utility(*args)
        self.assertEqual(code, 2)
        self.assertIn("artifact has changed", stderr)
        properties.write_bytes(original_properties)
        (output / "kafka.properties").chmod(0o644)
        code, _, stderr = self.run_utility(*args)
        self.assertEqual(code, 2)
        self.assertIn("owner-only", stderr)
        self.assertEqual(sum(r[0] == "POST" and r[1] == UTILITY.ACCESS_KEY_PATH for r in OAuthHandler.requests), 1)

    def test_default_paths_isolate_environments_and_are_private(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.path)}):
            base = ("kafka", "--broker", self.broker_url, "--env-file", str(self.env_file),
                    "--description", "AWC test OAuth utility")
            code, _, stderr = self.run_utility(*base)
            self.assertEqual(code, 0, stderr)
            root = self.path / ".cldr-awc-automation" / "oauth"
            directories = [p for p in root.iterdir() if p.is_dir()]
            self.assertEqual(len(directories), 1)
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            self.assertEqual(directories[0].stat().st_mode & 0o777, 0o700)
            self.assertEqual((directories[0] / "awc-client-credentials.json").stat().st_mode & 0o777, 0o600)
            code, _, stderr = self.run_utility(*base)
            self.assertEqual(code, 0, stderr)
            original = (directories[0] / "awc-client-credentials.json").read_bytes()
            second = QuietThreadingHTTPServer(("127.0.0.1", 0), OAuthHandler)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(self.cert, self.key)
            second.socket = tls.wrap_socket(second.socket, server_side=True)
            thread = threading.Thread(target=second.serve_forever, daemon=True)
            thread.start()
            try:
                code, _, stderr = self.run_utility(
                    *base, "--console-url", "https://console.example.test:%d" % second.server_port,
                )
                self.assertEqual(code, 0, stderr)
                self.assertEqual(len([p for p in root.iterdir() if p.is_dir()]), 2)
                self.assertEqual((directories[0] / "awc-client-credentials.json").read_bytes(), original)
                self.assertEqual(sum(r[0] == "POST" and r[1] == UTILITY.ACCESS_KEY_PATH for r in OAuthHandler.requests), 2)
            finally:
                second.shutdown()
                thread.join()
                second.server_close()

    def test_non_private_environment_file_is_rejected(self):
        self.env_file.chmod(0o644)
        output = self.path / "blocked-output"
        code, _, stderr = self.run_utility(*self.service_args("kafka", output))
        self.assertEqual(code, 2)
        self.assertIn("mode 0600", stderr)
        self.assertFalse(OAuthHandler.requests)


if __name__ == "__main__":
    unittest.main()
