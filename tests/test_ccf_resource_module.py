import importlib.util
import json
import subprocess
from email import policy
from email.parser import BytesParser
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


MODULE_PATH = (Path(__file__).resolve().parents[1] /
               "collections/ansible_collections/cldr/automation/plugins/module_utils/ccf_resource.py")
spec = importlib.util.spec_from_file_location("ccf_resource_under_test", MODULE_PATH)
ccf_resource = importlib.util.module_from_spec(spec)
basic = types.ModuleType("ansible.module_utils.basic")
basic.AnsibleModule = None
urls = types.ModuleType("ansible.module_utils.urls")
urls.open_url = None
urls.prepare_multipart = None
with patch.dict(sys.modules, {"ansible": types.ModuleType("ansible"),
                              "ansible.module_utils": types.ModuleType("ansible.module_utils"),
                              "ansible.module_utils.basic": basic, "ansible.module_utils.urls": urls}):
    spec.loader.exec_module(ccf_resource)


class ModuleResult(Exception):
    def __init__(self, value):
        self.value = value


class FakeModule:
    check_mode = False

    def __init__(self, params):
        self.params = {key: None for key in (
            "issuer_mode", "acme_email", "acme_server", "trust_bundle", "domain", "zone_type", "use_lets_encrypt",
            "hosted_zone_id", "aws_region", "aws_access_key", "aws_secret_key", "vpc_id", "subnets",
            "private_only", "efs_id", "ip_mode", "az_count", "access_key", "secret_key", "token", "ca_path",
            "provider_config", "gcp_service_account_file", "gcp_service_account_json")}
        self.params.update(api_url="https://ccf.example.test", organization_id=7, access_key="key",
                           secret_key="secret", action="ensure", provider="aws", vpc_mode="Import")
        self.params.update(params)

    def exit_json(self, **kwargs):
        raise ModuleResult(kwargs)

    def fail_json(self, **kwargs):
        raise ModuleResult({"failed": True, **kwargs})

    def warn(self, message):
        pass


class Response:
    def __init__(self, item):
        items = item if isinstance(item, list) else [item]
        self.content = json.dumps({"data": items, "totalCount": len(items), "offset": 0,
                                   "hasMore": False, "nextOffset": None}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def getcode(self):
        return 200

    def read(self, _):
        return self.content


class JsonResponse(Response):
    def __init__(self, value):
        self.content = json.dumps(value).encode()


class ResourceModuleReuseTest(unittest.TestCase):
    def run_module(self, params, item, resource_kind=None):
        module = FakeModule(params)
        with patch.object(ccf_resource, "AnsibleModule", return_value=module) as constructor, \
             patch.object(ccf_resource, "open_url", return_value=Response(item)) as request:
            with self.assertRaises(ModuleResult) as result:
                ccf_resource.main(resource_kind)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.kwargs["method"], "GET")
            self.assertIs(request.call_args.kwargs["validate_certs"], True)
            self.assertEqual(request.call_args.kwargs["ca_path"], module.params["ca_path"])
            if resource_kind:
                options = constructor.call_args.kwargs["argument_spec"]
                self.assertNotIn("resource", options)
                self.assertTrue(options["secret_key"]["no_log"])
                self.assertTrue(options["token"]["no_log"])
                if resource_kind != "certificate":
                    self.assertTrue(options["aws_secret_key"]["no_log"])
                if resource_kind != "dns":
                    self.assertNotIn("hosted_zone_id", options)
        return result.exception.value

    def test_dns_reuse_requires_verifiable_zone(self):
        params = {"resource": "dns", "name": "my-dns", "domain": "example.test", "zone_type": "public",
                  "use_lets_encrypt": True, "hosted_zone_id": "Z123", "aws_region": "us-east-1"}
        item = {"id": 9, "name": "my-dns", "organizationId": 7, "domainFilter": "example.test",
                "providerType": "aws", "awsZoneType": "public", "useLetsEncrypt": True, "isLocked": False,
                "hostedZoneId": "Z123", "region": "us-east-1"}
        self.assertFalse(self.run_module(params, item)["changed"])
        self.assertFalse(self.run_module(params, item, "dns")["changed"])
        del item["hostedZoneId"]
        result = self.run_module(params, item)
        self.assertTrue(result["failed"])
        self.assertIn("cannot be verified", result["msg"])

    def test_cloud_reuse_requires_verifiable_subnets(self):
        subnets = [{"awsSubnetId": "subnet-1", "subnetType": "Private"}]
        params = {"resource": "cloud", "name": "my-aws", "aws_region": "us-east-1", "vpc_id": "vpc-1",
                  "private_only": True, "subnets": subnets, "ip_mode": "Ipv4", "az_count": 1}
        item = {"id": 10, "name": "my-aws", "organizationId": 7, "region": "us-east-1",
                "vpcMode": "Import", "importedVpcId": "vpc-1", "isLocked": False,
                "privateOnly": True, "subnets": subnets, "ipMode": "Ipv4", "availabilityZonesCount": 1}
        self.assertFalse(self.run_module(params, item)["changed"])
        self.assertFalse(self.run_module(params, item, "cloud")["changed"])
        del item["subnets"]
        result = self.run_module(params, item)
        self.assertTrue(result["failed"])
        self.assertIn("cannot be verified", result["msg"])

    def test_certificate_specific_entrypoint(self):
        params = {"resource": "certificate", "name": "my-cert", "issuer_mode": "self-signed"}
        item = {"id": 11, "name": "my-cert", "organizationId": 7, "issuerMode": "self-signed"}
        self.assertFalse(self.run_module(params, item, "certificate")["changed"])

    def test_dns_lookup_is_provider_agnostic_and_checks_domain(self):
        params = {"resource": "dns", "action": "lookup", "name": "my-dns",
                  "domain": "app.example.test"}
        item = {"id": 9, "name": "my-dns", "organizationId": 7, "domainFilter": "example.test",
                "providerType": "cloudflare", "isLocked": False}
        result = self.run_module(params, item, "dns")
        self.assertFalse(result["changed"])
        self.assertEqual(result["resource"]["provider"], "cloudflare")
        item["domainFilter"] = "ample.test"
        result = self.run_module(params, item, "dns")
        self.assertTrue(result["failed"])
        self.assertIn("does not cover", result["msg"])
        item["domainFilter"] = "example.test"
        item["providerType"] = ""
        result = self.run_module(params, item, "dns")
        self.assertTrue(result["failed"])
        self.assertIn("provider", result["msg"])
        item["providerType"] = "other"
        item["isLocked"] = True
        self.assertTrue(self.run_module(params, item, "dns")["failed"])
        item["isLocked"] = False
        duplicate = self.run_module(params, [item, {**item, "id": 10}], "dns")
        self.assertIn("Multiple resources", duplicate["msg"])
        missing = self.run_module(params, [], "dns")
        self.assertIn("not found", missing["msg"])
        module = FakeModule({**params, "aws_region": "us-east-1"})
        with patch.object(ccf_resource, "AnsibleModule", return_value=module), \
             patch.object(ccf_resource, "open_url") as request:
            with self.assertRaises(ModuleResult) as result:
                ccf_resource.main("dns")
            request.assert_not_called()
        self.assertIn("does not accept", result.exception.value["msg"])

    def create_module(self, kind, params, item):
        module = FakeModule(params)
        responses = [Response([]), JsonResponse({"id": "41", "isError": False}), Response(item)]
        multipart_body = b'--test\r\nContent-Disposition: form-data; name="name"\r\n\r\nsample\r\n--test--\r\n'
        with patch.object(ccf_resource, "AnsibleModule", return_value=module), \
             patch.object(ccf_resource, "open_url", side_effect=responses) as requests, \
             patch.object(ccf_resource, "prepare_multipart", return_value=("multipart/form-data; boundary=test", multipart_body)) as multipart:
            with self.assertRaises(ModuleResult) as result:
                ccf_resource.main(kind)
        self.assertTrue(result.exception.value.get("changed"), result.exception.value)
        self.assertFalse(result.exception.value.get("failed"), result.exception.value)
        self.assertEqual(len(requests.call_args_list), 3)
        return requests.call_args_list, multipart

    def test_cloud_provider_creation_and_reuse(self):
        cases = [
            ("azure", {"azureTenantId": "tenant", "azureLocation": "east",
                       "azureSubscriptionId": "subscription", "azureClientId": "client", "azureClientSecret": "secret"},
             {"tenantId": "tenant", "location": "east"}, "azure/create"),
            ("gcp", {"region": "east", "azCount": 2},
             {"region": "east", "availabilityZonesCount": 2}, "googlecloud/create"),
            ("ccc", {"cloudCoreUrl": "https://cloud.example.test/v3", "cloudCoreRegion": "region",
                     "cloudCoreUser": "user", "cloudCorePassword": "secret", "cloudCoreProject": "project",
                     "cloudCoreDomain": "domain", "cloudCorePublicNetwork": "external"},
             {"url": "https://cloud.example.test/v3", "region": "region", "user": "user", "project": "project",
              "domain": "domain", "publicNetwork": "external"}, "cloud-core/create"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            account = Path(directory) / "account.json"
            account.write_text('{"type":"service_account"}')
            for provider, config, fields, path in cases:
                with self.subTest(provider=provider):
                    params = {"name": "cloud-one", "provider": provider, "provider_config": config}
                    if provider == "gcp":
                        params["gcp_service_account_file"] = str(account)
                    item = {"id": 41, "name": "cloud-one", "organizationId": 7, "isLocked": False, **fields}
                    calls, multipart = self.create_module("cloud", params, item)
                    self.assertIn(path, calls[1].args[0])
                    if provider == "gcp":
                        self.assertEqual(multipart.call_args.args[0]["config"]["content"], account.read_text())
                        self.assertIn(b'name="name"', calls[1].kwargs["data"])
                    else:
                        body = json.loads(calls[1].kwargs["data"])
                        self.assertEqual(body["name"], "cloud-one")
                        if provider == "ccc":
                            self.assertIs(body["skipTlsFlag"], False)
                    if provider == "azure":
                        self.assertTrue(self.run_module(params, item, "cloud")["failed"])
                        params["provider_config"] = {"azureTenantId": "tenant", "azureLocation": "east"}
                    self.assertFalse(self.run_module(params, item, "cloud")["changed"])
                    mismatched = dict(item)
                    mismatched["isLocked"] = True
                    self.assertTrue(self.run_module(params, mismatched, "cloud")["failed"])

    def test_dns_provider_creation_and_cross_provider_reuse(self):
        config = {"apiToken": "secret"}
        params = {"name": "dns-one", "provider": "cloudflare", "domain": "example.test",
                  "use_lets_encrypt": False, "provider_config": config}
        item = {"id": 41, "name": "dns-one", "organizationId": 7, "isLocked": False,
                "providerType": "cloudflare", "domainFilter": "example.test", "useLetsEncrypt": False}
        calls, _ = self.create_module("dns", params, item)
        body = json.loads(calls[1].kwargs["data"])
        self.assertEqual(body["providerType"], "cloudflare")
        self.assertEqual(body["apiToken"], "secret")
        self.assertFalse(self.run_module(params, item, "dns")["changed"])
        self.assertTrue(self.run_module(params, {**item, "providerType": "aws"}, "dns")["failed"])
        self.assertTrue(self.run_module(params, {**item, "authMethod": "workload-identity"}, "dns")["failed"])

    def test_certificate_creation_and_unknown_issuer_lookup(self):
        for issuer, config in [
                ("custom-ca", {"customCaCert": "pem", "customCaPrivateKey": "secret"}),
                ("venafi", {"venafiType": "Cloud", "venafiBaseUrl": "https://venafi.example.test",
                            "venafiZoneUuid": "zone", "venafiApiKey": "secret"})]:
            with self.subTest(issuer=issuer):
                params = {"name": "cert-one", "issuer_mode": issuer, "provider_config": config}
                item = {"id": 41, "name": "cert-one", "organizationId": 7, "issuerMode": issuer}
                calls, _ = self.create_module("certificate", params, item)
                self.assertEqual(json.loads(calls[1].kwargs["data"])["issuerMode"], issuer)
                if issuer == "venafi":
                    self.assertTrue(self.run_module(params, item, "certificate")["failed"])
        params = {"name": "cert-one", "issuer_mode": "digicert", "action": "lookup"}
        item = {"id": 41, "name": "cert-one", "organizationId": 7, "issuerMode": "digicert", "isLocked": False}
        self.assertFalse(self.run_module(params, item, "certificate")["changed"])

    def test_existing_certificate_bundle_requires_readable_matching_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            cert, key = Path(directory) / "cert.pem", Path(directory) / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-keyout", str(key), "-out", str(cert), "-days", "1",
                            "-subj", "/CN=test-ca"],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            pem = cert.read_text()
            params = {"name": "cert-one", "issuer_mode": "self-signed",
                      "trust_bundle": [{"name": "approved-root", "pem_bundle": pem}],
                      "ca_path": "/secure/ccf-api-ca.pem"}
            item = {"id": 41, "name": "cert-one", "organizationId": 7, "issuerMode": "self-signed"}
            for response, succeeds in [
                ({"items": [{"name": "approved-root", "pemBundle": pem}]}, True),
                ({}, False),
                ({"items": [{"name": "approved-root", "pemBundle": "invalid"}]}, False),
                ({"items": [{"name": "other", "pemBundle": pem}]}, False),
            ]:
                with self.subTest(succeeds=succeeds, response_keys=list(response)):
                    module = FakeModule(params)
                    with patch.object(ccf_resource, "AnsibleModule", return_value=module), \
                         patch.object(ccf_resource, "open_url", side_effect=[Response(item), JsonResponse(response)]) as request:
                        with self.assertRaises(ModuleResult) as result:
                            ccf_resource.main("certificate")
                    self.assertEqual(not result.exception.value.get("failed", False), succeeds)
                    for call in request.call_args_list:
                        self.assertIs(call.kwargs["validate_certs"], True)
                        self.assertEqual(call.kwargs["ca_path"], "/secure/ccf-api-ca.pem")

    def test_create_aws_vpc_and_verify_mode(self):
        params = {"name": "new-cloud", "provider": "aws", "aws_region": "us-east-1",
                  "vpc_mode": "Create", "private_only": False, "az_count": 2, "ip_mode": "Ipv4",
                  "aws_access_key": "key", "aws_secret_key": "secret"}
        item = {"id": 41, "name": "new-cloud", "organizationId": 7, "isLocked": False,
                "region": "us-east-1", "vpcMode": "Create", "ipMode": "Ipv4",
                "availabilityZonesCount": 2, "privateOnly": False}
        calls, _ = self.create_module("cloud", params, item)
        body = json.loads(calls[1].kwargs["data"])
        self.assertEqual(body["vpcMode"], "Create")
        self.assertIsNone(body["importedVpcId"])
        self.assertFalse(self.run_module(params, item, "cloud")["changed"])
        self.assertTrue(self.run_module(params, {**item, "vpcMode": "Import"}, "cloud")["failed"])

    def test_dns_workload_identity_creation_and_reuse(self):
        params = {"name": "dns-identity", "provider": "aws", "domain": "example.test",
                  "zone_type": "public", "use_lets_encrypt": False, "hosted_zone_id": "ZTEST",
                  "aws_region": "us-east-1", "provider_config": {
                      "authMethod": "workload-identity", "authVariant": "irsa",
                      "awsRoleArn": "arn:aws:iam::123456789012:role/dns"}}
        item = {"id": 41, "name": "dns-identity", "organizationId": 7, "isLocked": False,
                "providerType": "aws", "domainFilter": "example.test", "awsZoneType": "public",
                "useLetsEncrypt": False, "authMethod": "workload-identity", "authVariant": "irsa"}
        calls, _ = self.create_module("dns", params, item)
        body = json.loads(calls[1].kwargs["data"])
        self.assertEqual(body["authMethod"], "workload-identity")
        self.assertEqual(body["awsRoleArn"], params["provider_config"]["awsRoleArn"])
        self.assertIsNone(body["secretAccessKey"])
        self.assertTrue(self.run_module(params, item, "dns")["failed"])
        visible = {**item, "hostedZoneId": "ZTEST", "region": "us-east-1",
                   "awsRoleArn": params["provider_config"]["awsRoleArn"]}
        self.assertFalse(self.run_module(params, visible, "dns")["changed"])
        self.assertTrue(self.run_module(params, {**visible, "authVariant": "pod-identity"}, "dns")["failed"])

    def test_dns_azure_and_gcp_workload_identity(self):
        cases = [
            ("azure", {"authMethod": "workload-identity", "authVariant": "azure-wi",
                       "azureTenantId": "tenant", "azureSubscriptionId": "subscription",
                       "azureResourceGroup": "group", "azureClientId": "client"}),
            ("gcp", {"authMethod": "workload-identity", "authVariant": "gke-wi",
                     "gcpProject": "project", "gcpServiceAccountEmail": "dns@example.test"}),
        ]
        for provider, config in cases:
            with self.subTest(provider=provider):
                params = {"name": "identity-dns", "provider": provider, "domain": "example.test",
                          "use_lets_encrypt": False, "provider_config": config}
                item = {"id": 41, "name": "identity-dns", "organizationId": 7, "isLocked": False,
                        "providerType": provider, "domainFilter": "example.test", "useLetsEncrypt": False,
                        "authMethod": "workload-identity", "authVariant": config["authVariant"]}
                calls, _ = self.create_module("dns", params, item)
                body = json.loads(calls[1].kwargs["data"])
                self.assertEqual(body["authVariant"], config["authVariant"])
                self.assertIsNone(body["azureClientSecret"])
                self.assertIsNone(body["gcpServiceAccountJson"])
                invalid = FakeModule({**params, "provider_config": {**config, "authVariant": "irsa"}})
                with patch.object(ccf_resource, "AnsibleModule", return_value=invalid), \
                     patch.object(ccf_resource, "open_url") as request:
                    with self.assertRaises(ModuleResult) as result:
                        ccf_resource.main("dns")
                    request.assert_not_called()
                self.assertTrue(result.exception.value["failed"])

    def test_cloud_imported_subnet_payloads(self):
        azure_config = {"azureTenantId": "tenant", "azureLocation": "east", "azureSubscriptionId": "sub",
                        "azureClientId": "client", "azureClientSecret": "secret", "vnetMode": "Import",
                        "subnets": [{"subnetName": "subnet-one"}]}
        azure_item = {"id": 41, "name": "azure-one", "organizationId": 7, "isLocked": False,
                      "tenantId": "tenant", "location": "east", "vnetDeploymentMode": "Import"}
        azure_params = {"name": "azure-one", "provider": "azure", "provider_config": azure_config}
        calls, _ = self.create_module("cloud", azure_params, azure_item)
        self.assertEqual(json.loads(calls[1].kwargs["data"])["subnets"], [{"subnetName": "subnet-one"}])
        self.assertTrue(self.run_module(azure_params, azure_item, "cloud")["failed"])
        with tempfile.TemporaryDirectory() as directory:
            account = Path(directory) / "account.json"
            account.write_text("{}")
            gcp_config = {"region": "us-east1", "azCount": 2, "vpcMode": "Import",
                          "subnets": ["subnet-a", "subnet-b"]}
            gcp_item = {"id": 41, "name": "gcp-one", "organizationId": 7, "isLocked": False,
                        "region": "us-east1", "availabilityZonesCount": 2, "vpcMode": "Import"}
            params = {"name": "gcp-one", "provider": "gcp", "provider_config": gcp_config,
                      "gcp_service_account_file": str(account)}
            calls, _ = self.create_module("cloud", params, gcp_item)
            content = calls[1].kwargs["data"]
            message = BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: multipart/form-data; boundary=test\r\n\r\n" + content)
            self.assertEqual([part.get_payload(decode=True) for part in message.iter_parts()
                              if part.get_param("name", header="content-disposition") == "subnets"],
                             [b"subnet-a", b"subnet-b"])
            self.assertTrue(self.run_module(params, gcp_item, "cloud")["failed"])

    def test_gcp_service_account_can_be_passed_without_a_temporary_file(self):
        params = {"name": "gcp-one", "provider": "gcp", "provider_config": {"region": "us-east1", "azCount": 1},
                  "gcp_service_account_json": '{"type":"service_account","private_key":"secret"}'}
        item = {"id": 41, "name": "gcp-one", "organizationId": 7, "isLocked": False,
                "region": "us-east1", "availabilityZonesCount": 1}
        _, multipart = self.create_module("cloud", params, item)
        self.assertEqual(multipart.call_args.args[0]["config"]["content"], params["gcp_service_account_json"])
        invalid = FakeModule({**params, "gcp_service_account_file": "/another-source"})
        with patch.object(ccf_resource, "AnsibleModule", return_value=invalid), \
             patch.object(ccf_resource, "open_url") as request:
            with self.assertRaises(ModuleResult) as result:
                ccf_resource.main("cloud")
            request.assert_not_called()
        self.assertTrue(result.exception.value["failed"])
        self.assertNotIn("secret", result.exception.value["msg"])


if __name__ == "__main__":
    unittest.main()
