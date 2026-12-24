import copy
from email.message import Message
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import mock_open, patch


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "collections/ansible_collections/cldr/automation/plugins/modules/awc_sso_configuration.py"
spec = importlib.util.spec_from_file_location("awc_sso_configuration", MODULE)
sso = importlib.util.module_from_spec(spec)
try:
    import ansible.module_utils.basic  # noqa: F401
except ModuleNotFoundError:
    modules = {name: types.ModuleType(name) for name in (
        "ansible", "ansible.module_utils", "ansible.module_utils.basic", "ansible.module_utils.urls"
    )}
    modules["ansible.module_utils.basic"].AnsibleModule = object
    modules["ansible.module_utils.urls"].open_url = None
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(sso)
else:
    spec.loader.exec_module(sso)


def headers(**values):
    result = Message()
    for key, value in values.items():
        result[key.replace("_", "-")] = value
    return result


class SsoConfigurationTest(unittest.TestCase):
    def setUp(self):
        self.args = {
            "api_url": "https://console.example.com",
            "admin_username": "admin",
            "admin_password": "admin-secret",
            "ca_path": "/ca.pem",
            "ldap_ca_path": "/ldap.pem",
            "metadata_xml": "<EntityDescriptor/>",
            "metadata_url": "",
            "configuration": {
                "name": "team-ldap",
                "saml_config": {
                    "gateway_url": "https://example.com",
                    "authn_requests_signed": False,
                    "want_assertions_signed": True,
                    "max_auth_lifetime": 3600,
                    "username_attribute": "NameID",
                    "groups_attribute": "groups",
                },
                "ldap_config": {
                    "ldap_url": "ldap://identity.example.com:389",
                    "ldap_bind_dn": "cn=admin,dc=example",
                    "ldap_bind_password": "bind-secret",
                    "user_search_base": "ou=users,dc=example",
                    "user_search_filter": "(uid={0})",
                    "group_search_base": "ou=groups,dc=example",
                    "group_search_filter": "(member={0})",
                    "email_attribute": "mail",
                },
            },
        }
        self.requests = []
        self.listing = []
        self.test_success = True
        self.cert = "-----BEGIN CERTIFICATE-----\ncert\n-----END CERTIFICATE-----"

    def request(self, url, method="GET", body=None, headers=None, ca_path=None):
        self.requests.append((url, method, copy.deepcopy(body), headers, ca_path))
        if url.endswith("/"):
            return 302, globals()["headers"](Location="/login"), b""
        if url.endswith("/login"):
            return 200, globals()["headers"](Set_Cookie="hadoop-jwt=cookie-secret; Path=/"), b""
        if url == "https://metadata.example.com/descriptor":
            return 200, globals()["headers"](), b"<fetched/>"
        if method == "GET":
            return 200, globals()["headers"](), json.dumps(self.listing).encode()
        if url.endswith(("test-ldap", "test-saml")):
            return 200, globals()["headers"](), json.dumps({"success": self.test_success}).encode()
        return 201, globals()["headers"](), b'{"id":"sso-1","name":"team-ldap"}'

    def run_workflow(self, check=False):
        with patch.object(sso, "request", side_effect=self.request), \
                patch("builtins.open", mock_open(read_data=self.cert)):
            return sso.run(self.args, check)

    def test_create_and_repeat_are_idempotent(self):
        changed, _ = self.run_workflow()
        self.assertTrue(changed)
        calls = self.requests
        self.assertEqual([call[0].split("/")[-1] for call in calls],
                         ["", "login", "sso-configurations", "test-ldap", "test-saml", "sso-configurations"])
        self.assertEqual(calls[3][2], {
            "ldap_url": "ldap://identity.example.com:389", "ca_cert": self.cert,
            "ldap_bind_dn": "cn=admin,dc=example", "ldap_bind_password": "bind-secret",
        })
        self.assertEqual(calls[4][2], {"idp_metadata_xml": "<EntityDescriptor/>"})
        self.assertEqual(calls[5][2]["saml_config"]["want_assertions_signed"], True)
        self.assertEqual(calls[5][2]["ldap_config"]["ca_cert"], self.cert)
        self.assertTrue(calls[5][2]["enabled"] and calls[5][2]["is_default"])
        self.assertTrue(all(call[4] == "/ca.pem" for call in calls))
        self.requests = []
        self.listing = [{"id": "sso-1", "name": "team-ldap"}]
        changed, message = self.run_workflow()
        self.assertFalse(changed)
        self.assertIn("not verified", message)
        self.assertFalse(any(call[1] == "POST" and call[0].endswith("sso-configurations") for call in self.requests))

    def test_metadata_fetch_and_validation_failure_stop_creation(self):
        self.args["metadata_xml"] = ""
        self.args["metadata_url"] = "https://metadata.example.com/descriptor"
        self.test_success = False
        with self.assertRaisesRegex(sso.SsoError, "test-ldap validation failed"):
            self.run_workflow()
        self.assertTrue(any(call[0] == self.args["metadata_url"] for call in self.requests))
        self.assertFalse(any(call[0].endswith("test-saml") for call in self.requests))
        self.assertFalse(any(call[0].endswith("sso-configurations") and call[1] == "POST" for call in self.requests))

    def test_metadata_is_fetched_and_used_for_saml(self):
        self.args["metadata_xml"] = ""
        self.args["metadata_url"] = "https://metadata.example.com/descriptor"
        self.assertTrue(self.run_workflow()[0])
        saml_test = next(call[2] for call in self.requests if call[0].endswith("test-saml"))
        create = next(call[2] for call in self.requests if call[0].endswith("sso-configurations") and call[1] == "POST")
        self.assertEqual(saml_test, {"idp_metadata_xml": "<fetched/>"})
        self.assertEqual(create["saml_config"]["idp_metadata_xml"], "<fetched/>")

    def test_check_mode_does_not_test_or_create(self):
        self.assertTrue(self.run_workflow(check=True)[0])
        self.assertEqual([call[1] for call in self.requests], ["GET", "POST", "GET"])

    def test_rejects_unrecognized_incomplete_or_duplicate_listing(self):
        for listing in ({"items": []}, {"data": [], "pagination": {"total": 2}},
                        [{"name": "team-ldap"}, {"name": "team-ldap"}]):
            with self.subTest(listing=listing):
                self.requests = []
                self.listing = listing
                with self.assertRaises(sso.SsoError):
                    self.run_workflow()
                self.assertFalse(any(call[0].endswith("sso-configurations") and call[1] == "POST" for call in self.requests))

    def test_refuses_cross_origin_login_redirect(self):
        with patch.object(sso, "request", return_value=(302, headers(Location="https://evil.example/login"), b"")) as req:
            with self.assertRaisesRegex(sso.SsoError, "same|origin"):
                sso.login("https://console.example.com", "admin", "secret", None)
            self.assertEqual(req.call_count, 1)

    def test_explicitly_trusted_https_redirect_receives_credentials(self):
        with patch.object(sso, "request", side_effect=[
            (302, headers(Location="https://identity.example.com:8443/login"), b""),
            (200, headers(Set_Cookie="hadoop-jwt=cookie-secret; Path=/"), b""),
        ]) as req:
            cookie = sso.login("https://console.example.com", "admin", "secret", "/ca.pem",
                               ["https://identity.example.com:8443"])
            self.assertEqual(cookie, "cookie-secret")
            self.assertEqual(req.call_args_list[1].args[0], "https://identity.example.com:8443/login")
            self.assertTrue(req.call_args_list[1].kwargs["headers"]["Authorization"].startswith("Basic "))

    def test_allowlist_rejects_untrusted_ports_and_invalid_origins(self):
        for redirect in ("https://identity.example.com:8444/login", "http://identity.example.com/login",
                         "https://identity.example.com.evil.example/login"):
            with self.subTest(redirect=redirect):
                with patch.object(sso, "request", return_value=(302, headers(Location=redirect), b"")) as req:
                    with self.assertRaises(sso.SsoError):
                        sso.login("https://console.example.com", "admin", "secret", None,
                                  ["https://identity.example.com:8443"])
                    self.assertEqual(req.call_count, 1)
        for invalid in ("http://identity.example.com", "https://identity.example.com/path",
                        "https://user@identity.example.com", "https://identity.example.com?key=value"):
            with self.subTest(origin=invalid):
                with patch.object(sso, "request") as req:
                    with self.assertRaises(sso.SsoError):
                        sso.login("https://console.example.com", "admin", "secret", None, [invalid])
                    req.assert_not_called()

    def test_uncertain_create_fails_changed_and_guides_inspection(self):
        class ModuleFailure(Exception):
            pass

        class FakeModule:
            params = self.args
            check_mode = False

            def fail_json(self, **kwargs):
                self.result = kwargs
                raise ModuleFailure()

            def exit_json(self, **kwargs):
                raise AssertionError("Unexpected success")

        for outcome in ("connection", "server_error", "invalid_json", "invalid_identity"):
            with self.subTest(outcome=outcome):
                self.requests = []
                instance = FakeModule()

                def request(url, method="GET", body=None, headers=None, ca_path=None):
                    if url.endswith("sso-configurations") and method == "POST":
                        self.requests.append((url, method, body, headers, ca_path))
                        if outcome == "connection":
                            raise sso.SsoError("untrusted response containing bind-secret")
                        if outcome == "server_error":
                            return 503, globals()["headers"](), b"private server error"
                        if outcome == "invalid_json":
                            return 201, globals()["headers"](), b"{"
                        return 201, globals()["headers"](), b'{"id":"sso-1","name":"other"}'
                    return self.request(url, method, body, headers, ca_path)

                with patch.object(sso, "AnsibleModule", return_value=instance), \
                        patch.object(sso, "request", side_effect=request), \
                        patch("builtins.open", mock_open(read_data=self.cert)):
                    with self.assertRaises(ModuleFailure):
                        sso.main()
                self.assertIs(instance.result["changed"], True)
                self.assertIn("Inspect the Console before retrying", instance.result["msg"])
                self.assertNotIn("bind-secret", instance.result["msg"])
                self.assertEqual(sum(call[0].endswith("sso-configurations") and call[1] == "POST"
                                     for call in self.requests), 1)

    def test_missing_cookie_and_invalid_inputs_fail_safely(self):
        with patch.object(sso, "request", side_effect=[
            (302, headers(Location="/login"), b""), (200, headers(), b"")
        ]):
            with self.assertRaisesRegex(sso.SsoError, "session cookie"):
                sso.login("https://console.example.com", "admin", "secret", None)
        self.args["configuration"]["ldap_config"]["ldap_url"] = "ldap://:389"
        with self.assertRaisesRegex(sso.SsoError, "ldap_url"):
            self.run_workflow()
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
