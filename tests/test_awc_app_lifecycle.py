import importlib.util
import base64
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "collections/ansible_collections/cldr/automation/plugins/modules"


class ApiError(Exception):
    pass


def load_teardown():
    basic = types.ModuleType("ansible.module_utils.basic")
    basic.AnsibleModule = object
    api = types.ModuleType("ansible_collections.cldr.automation.plugins.module_utils.awc_api")
    api.AwcApi = object
    api.AwcApiError = ApiError
    with patch.dict(sys.modules, {"ansible.module_utils.basic": basic, api.__name__: api}):
        spec = importlib.util.spec_from_file_location("app_teardown", MODULES / "awc_app_teardown.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


teardown = load_teardown()


def load_certificate():
    basic = types.ModuleType("ansible.module_utils.basic")
    basic.AnsibleModule = object
    with patch.dict(sys.modules, {"ansible.module_utils.basic": basic}):
        spec = importlib.util.spec_from_file_location("app_cert", MODULES / "awc_app_console_certificate.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class FakeApi:
    def __init__(self, inventories, delete_status=202):
        self.inventories = iter(inventories)
        self.delete_status = delete_status
        self.deletes = []

    def request(self, method, path, **kwargs):
        assert (method, path) == ("GET", "/api/v0/console/clusters")
        return 200, next(self.inventories)

    def _raw_request(self, method, path):
        self.deletes.append((method, path))
        return self.delete_status, {}, b""


def cluster(name="demo", id="abc-123", experiences=None, status="running"):
    return {"name": name, "clusterId": id, "experiences": experiences or ["demo-app"], "status": status}


class TeardownTests(unittest.TestCase):
    def run_remove(self, inventories, *, experience="demo-app", check=False, delete_status=202):
        api = FakeApi(inventories, delete_status)
        state = {"delete_attempted": False}
        result = teardown.remove_cluster(api, "demo", experience, check, 1, 0, state)
        return api, state, result

    def test_absent_is_idempotent_and_names_are_exact(self):
        api, state, result = self.run_remove([[cluster(name="demo-other")]])
        self.assertFalse(result[0])
        self.assertEqual(api.deletes, [])
        self.assertFalse(state["delete_attempted"])

    def test_deletes_once_then_waits_for_absence(self):
        api, state, result = self.run_remove([[cluster()], []])
        self.assertTrue(result[0])
        self.assertEqual(api.deletes, [("DELETE", "/api/v0/console/clusters/abc-123")])
        self.assertTrue(state["delete_attempted"])

    def test_resumes_deletion_and_handles_already_deleted_race(self):
        api, _, result = self.run_remove([[cluster(status="deleting")], []])
        self.assertFalse(result[0])
        self.assertEqual(api.deletes, [])
        api, _, result = self.run_remove([[cluster()], []], delete_status=404)
        self.assertFalse(result[0])
        self.assertEqual(len(api.deletes), 1)

    def test_check_mode_does_not_delete_or_poll(self):
        api, _, result = self.run_remove([[cluster()]], check=True)
        self.assertTrue(result[0])
        self.assertEqual(api.deletes, [])

    def test_ambiguity_and_experience_mismatch_never_delete(self):
        for inventory in ([cluster(), cluster()], [cluster(experiences=["other"])],
                          [cluster(experiences=["demo-app", "other"])],
                          [cluster(id="../unexpected")], [{"name": "demo"}], {"items": []}):
            with self.subTest(inventory=inventory):
                api = FakeApi([inventory])
                with self.assertRaises(ApiError):
                    teardown.remove_cluster(api, "demo", "demo-app", False, 1, 0, {})
                self.assertEqual(api.deletes, [])

    def test_timeout_failed_and_replacement_are_reported(self):
        for followup in ([cluster()], [cluster(status="delete_failed")],
                         [cluster(id="replacement")]):
            with self.subTest(followup=followup):
                api = FakeApi([[cluster()], followup])
                state = {"delete_attempted": False}
                with self.assertRaises(ApiError):
                    teardown.remove_cluster(api, "demo", "demo-app", False, 1, 0, state)
                self.assertTrue(state["delete_attempted"])
                self.assertEqual(len(api.deletes), 1)

    def test_delete_error_is_not_silently_ignored(self):
        api = FakeApi([[cluster()]], 403)
        state = {"delete_attempted": False}
        with self.assertRaisesRegex(ApiError, "403"):
            teardown.remove_cluster(api, "demo", None, False, 1, 0, state)
        self.assertTrue(state["delete_attempted"])

    def test_existing_client_credentials_use_v0_token_endpoint(self):
        class Exit(Exception):
            pass

        class Module:
            check_mode = False
            params = {
                "api_url": "https://console.example", "token": None,
                "client_id": "id", "client_secret": "secret", "cluster_name": "demo",
                "experience_name": None, "poll_interval": 1, "poll_timeout": 0,
            }

            def exit_json(self, **kwargs):
                raise Exit(kwargs)

            def fail_json(self, **kwargs):
                raise AssertionError(kwargs)

        class Client(FakeApi):
            token = ""
            access_key_created = False

            def __init__(self, module):
                super().__init__([[]])
                self.token_path = None

            def _get_access_token(self, client_id, client_secret, path):
                self.token_path = path

        client = Client(None)
        with patch.object(teardown, "AnsibleModule", return_value=Module()), \
             patch.object(teardown, "AwcApi", return_value=client):
            with self.assertRaises(Exit):
                teardown.main()
        self.assertEqual(client.token_path, "/api/v0/auth/access-keys/token")


class CertificateTests(unittest.TestCase):
    def test_verified_connection_uses_console_hostname_and_ca(self):
        module = load_certificate()

        class Exit(Exception):
            pass

        class Module:
            params = {"api_url": "https://console.example:8443", "ca_path": "/ca.pem"}

            def exit_json(self, **kwargs):
                raise Exit(kwargs)

            def fail_json(self, **kwargs):
                raise AssertionError(kwargs)

        class Socket:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def getpeercert(self, binary_form):
                return b"certificate"

        with patch.object(module, "AnsibleModule", return_value=Module()), \
             patch.object(module.socket, "create_connection", return_value=Socket()) as connect, \
             patch.object(module.ssl, "create_default_context") as context:
            context.return_value.wrap_socket.return_value = Socket()
            with self.assertRaises(Exit) as result:
                module.main()
        connect.assert_called_once_with(("console.example", 8443), timeout=30)
        context.assert_called_once_with(cafile="/ca.pem")
        self.assertEqual(context.return_value.wrap_socket.call_args.kwargs["server_hostname"], "console.example")
        pem = base64.b64decode(result.exception.args[0]["certificate_base64"]).decode("ascii")
        self.assertTrue(pem.startswith("-----BEGIN CERTIFICATE-----"))

    def test_rejects_non_origin_url_before_connecting(self):
        module = load_certificate()

        class Invalid(Exception):
            pass

        class Module:
            params = {"api_url": "http://console.example/path", "ca_path": None}

            def fail_json(self, **kwargs):
                raise Invalid(kwargs)

        with patch.object(module, "AnsibleModule", return_value=Module()), \
             patch.object(module.socket, "create_connection") as connect:
            with self.assertRaises(Invalid):
                module.main()
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
