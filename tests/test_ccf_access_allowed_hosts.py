import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


MODULE = (Path(__file__).resolve().parents[1] /
          "collections/ansible_collections/cldr/automation/plugins/modules/ccf_access_allowed_hosts.py")
spec = importlib.util.spec_from_file_location("access_hosts", MODULE)
access_hosts = importlib.util.module_from_spec(spec)
basic = types.ModuleType("ansible.module_utils.basic")
basic.AnsibleModule = None
urls = types.ModuleType("ansible.module_utils.urls")
urls.open_url = None
with patch.dict(sys.modules, {"ansible": types.ModuleType("ansible"),
                              "ansible.module_utils": types.ModuleType("ansible.module_utils"),
                              "ansible.module_utils.basic": basic, "ansible.module_utils.urls": urls}):
    spec.loader.exec_module(access_hosts)


class Result(Exception):
    def __init__(self, value):
        self.value = value


class FakeModule:
    def __init__(self, **params):
        self.params = dict(action="ensure", hosts=[{"cidr": "192.0.2.0/24", "description": None}],
                           permitted_cidrs=None,
                           api_url="https://ccf.example.test", profile_id=42, profile_name="profile",
                           token="token", access_key=None, secret_key=None, ca_path=None)
        self.params.update(params)

    def fail_json(self, **kwargs):
        raise Result(dict(failed=True, **kwargs))

    def exit_json(self, **kwargs):
        raise Result(kwargs)


class Response:
    def __init__(self, value):
        self.value = value

    def read(self, _):
        return json.dumps(self.value).encode()


def host(row_id, ip, mask, **updates):
    return dict(id=row_id, accessProfileId=42, accessProfileName="profile",
                ipAddress=ip, maskBits=mask, description=None, **updates)


class AllowedHostsTest(unittest.TestCase):
    def run_module(self, module, request):
        with patch.object(access_hosts, "AnsibleModule", return_value=module), \
             patch.object(access_hosts, "open_url", side_effect=request):
            with self.assertRaises(Result) as result:
                access_hosts.main()
        return result.exception.value

    def test_create_preserves_unrelated_and_reuses_paginated_inventory(self):
        rows = [host(1, "198.51.100.0", 24)]
        writes = []

        def request(url, **kwargs):
            self.assertTrue(kwargs["validate_certs"])
            self.assertEqual(kwargs["follow_redirects"], "none")
            if kwargs["method"] == "POST":
                body = json.loads(kwargs["data"])
                writes.append(body)
                rows.append(host(2, body["ipAddress"], body["maskBits"]))
                return Response({"status": 200, "isError": False, "id": "2"})
            offset = int(parse_qs(urlsplit(url).query)["Offset"][0])
            return Response({"data": rows[offset:offset + 1], "totalCount": len(rows)})

        result = self.run_module(FakeModule(), request)
        self.assertTrue(result["changed"])
        self.assertEqual(writes, [{"ipAddress": "192.0.2.0", "maskBits": 24,
                                   "description": None, "accessProfileId": 42}])
        self.assertEqual(len(rows), 2)
        result = self.run_module(FakeModule(), request)
        self.assertFalse(result["changed"])
        self.assertEqual(len(writes), 1)

    def test_rejects_unrestricted_invalid_ipv6_and_duplicate_inputs_without_api(self):
        for cidrs in ([], ["0.0.0.0/0"], ["1.2.3.4/0"], ["::/0"], ["2001:db8::/32"],
                      ["192.0.2.1"], ["192.0.2.1/24", "192.0.2.0/24"]):
            with self.subTest(cidrs=cidrs):
                module = FakeModule(action="validate", hosts=[{"cidr": c, "description": None} for c in cidrs])
                with patch.object(access_hosts, "open_url") as request:
                    with patch.object(access_hosts, "AnsibleModule", return_value=module):
                        with self.assertRaises(Result) as result:
                            access_hosts.main()
                    request.assert_not_called()
                self.assertTrue(result.exception.value["failed"])
        result = self.run_module(FakeModule(action="validate", hosts=[
            {"cidr": "192.0.2.12/24", "description": "Office"}]), None)
        self.assertEqual(result["hosts"][0]["ipAddress"], "192.0.2.0")

    def test_invalid_or_unrestricted_inventory_never_writes(self):
        cases = [
            {"data": [], "totalCount": 1},
            {"data": [host(1, "0.0.0.0", 0)], "totalCount": 1},
            {"data": [host(1, "192.0.2.0", 24), host(2, "192.0.2.1", 24)], "totalCount": 2},
            {"data": [dict(host(1, "192.0.2.0", 24), accessProfileId=43)], "totalCount": 1},
        ]
        for page in cases:
            with self.subTest(page=page):
                def request(_, **kwargs):
                    self.assertEqual(kwargs["method"], "GET")
                    return Response(page)
                result = self.run_module(FakeModule(), request)
                self.assertTrue(result["failed"])
                self.assertFalse(result["changed"])

    def test_common_ingress_boundary_rejects_requested_and_existing_outside_sources(self):
        boundary = ["192.0.2.0/24", "2001:db8::/32"]
        result = self.run_module(FakeModule(action="validate", permitted_cidrs=boundary,
                                           hosts=[{"cidr": "198.51.100.0/24", "description": None}]), None)
        self.assertTrue(result["failed"])
        requests = []

        def request(url, **kwargs):
            requests.append(kwargs["method"])
            return Response({"data": [host(1, "198.51.100.0", 24)], "totalCount": 1})

        result = self.run_module(FakeModule(permitted_cidrs=boundary), request)
        self.assertTrue(result["failed"])
        self.assertEqual(requests, ["GET"])

    def test_common_ingress_boundary_allows_narrower_ipv4(self):
        result = self.run_module(FakeModule(action="validate", permitted_cidrs=["192.0.2.0/24"],
                                           hosts=[{"cidr": "192.0.2.10/32", "description": None}]), None)
        self.assertFalse(result.get("failed", False))

    def test_omitted_hosts_requires_nonempty_restricted_existing_inventory(self):
        for inventory, failed in (([], True), ([host(1, "0.0.0.0", 0)], True),
                                  ([host(1, "192.0.2.0", 24)], False)):
            with self.subTest(inventory=inventory):
                result = self.run_module(FakeModule(hosts=[]), lambda *args, **kwargs:
                                         Response({"data": inventory, "totalCount": len(inventory)}))
                self.assertEqual(result.get("failed", False), failed)
                self.assertFalse(result["changed"])

    def test_uncertain_write_fails_changed(self):
        responses = iter([Response({"data": [], "totalCount": 0}),
                          Response({"status": 200, "isError": False}),
                          Response({"data": [], "totalCount": 0})])
        result = self.run_module(FakeModule(), lambda *args, **kwargs: next(responses))
        self.assertTrue(result["failed"])
        self.assertTrue(result["changed"])
        self.assertIn("inspect CCF", result["msg"])


if __name__ == "__main__":
    unittest.main()
