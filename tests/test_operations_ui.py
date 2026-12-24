import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("operations_ui", ROOT / "scripts/operations-ui.py")
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)


class OperationsUiTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / "awc.env"
        self.config.write_text("PREFIX=team\n")
        self.config.chmod(0o600)
        self.server = ui.Server(("127.0.0.1", 0))
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port
        self.origin = self.server.origin
        self.headers = {"X-Operations-Token": self.server.token}

    def request(self, method, path, headers=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(connection.close)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read()

    def test_api_requires_token_and_exact_host(self):
        self.assertEqual(self.request("GET", "/api/operations")[0], 403)
        self.assertEqual(self.request("GET", "/api/operations", self.headers)[0], 200)
        headers = {**self.headers, "Host": "attacker.example:" + str(self.port)}
        self.assertEqual(self.request("GET", "/api/operations", headers)[0], 403)
        self.assertEqual(self.request("GET", "/")[0], 200)

    def test_post_rejects_cross_origin_and_unconfirmed_changes(self):
        data = {"operation": "awc:install-maui", "config": str(self.config), "confirmed": False}
        body = json.dumps(data)
        headers = {**self.headers, "Origin": "https://attacker.example", "Content-Type": "application/json"}
        self.assertEqual(self.request("POST", "/api/run", headers, body)[0], 403)
        headers["Origin"] = self.origin
        status, response = self.request("POST", "/api/run", headers, body)
        self.assertEqual(status, 400)
        self.assertIn(b"Confirm", response)
        self.assertIsNone(self.server.job)

    def test_only_fixed_operations_accept_private_files(self):
        data = {"operation": "awc:install-maui", "config": str(self.config), "confirmed": True}
        command, _ = ui.command_for(data)
        self.assertEqual(command[1:], ["install-maui", "--config", str(self.config)])
        self.config.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "mode 0600"):
            ui.command_for(data)
        self.config.chmod(0o600)
        link = self.config.with_name("link")
        link.symlink_to(self.config)
        with self.assertRaises(ValueError):
            ui.command_for({**data, "config": str(link)})
        with self.assertRaises(ValueError):
            ui.command_for({**data, "operation": "awc:arbitrary-command"})

    def test_run_uses_fixed_arguments_and_rejects_concurrent_requests(self):
        received = []
        block = threading.Event()
        started = threading.Event()

        def fake_run(server, command, env):
            received.append(command)
            started.set()
            block.wait(3)
            with server.lock:
                server.job.update(status="finished", exit_code=0)

        data = {"operation": "awc:install-maui", "config": str(self.config), "confirmed": True}
        headers = {**self.headers, "Origin": self.origin, "Content-Type": "application/json"}
        with mock.patch.object(ui.Server, "run_job", fake_run):
            self.assertEqual(self.request("POST", "/api/run", headers, json.dumps(data))[0], 202)
            self.assertTrue(started.wait(3))
            self.assertEqual(self.request("POST", "/api/run", headers, json.dumps(data))[0], 409)
            block.set()
        self.assertEqual(received[0][1:], ["install-maui", "--config", str(self.config)])


if __name__ == "__main__":
    unittest.main()
