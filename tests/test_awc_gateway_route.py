import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "collections"))
spec = importlib.util.spec_from_file_location(
    "awc_gateway_route_test",
    ROOT / "collections/ansible_collections/cldr/automation/plugins/modules/awc_gateway_route.py",
)
gateway_module = importlib.util.module_from_spec(spec)
basic = types.ModuleType("ansible.module_utils.basic")
basic.AnsibleModule = object
api = types.ModuleType("ansible_collections.cldr.automation.plugins.module_utils.awc_api")
api.AwcApi = object
api.AwcApiError = type("AwcApiError", (Exception,), {})
nlx = types.ModuleType("ansible_collections.cldr.automation.plugins.module_utils.awc_nlx")
nlx.inventory = None
with mock.patch.dict(sys.modules, {basic.__name__: basic, api.__name__: api, nlx.__name__: nlx}):
    spec.loader.exec_module(gateway_module)


class Result(BaseException):
    def __init__(self, data):
        self.data = data


class FakeModule:
    check_mode = False

    def __init__(self, journal):
        self.params = {
            "api_url": "https://console.example.test", "token": "private-token",
            "client_id": None, "client_secret": None, "ca_path": None,
            "deployment_id": 42, "backend_id": "backend-id",
            "provider_type": "EXTERNAL_BACKEND_PROVIDER_AWS_BEDROCK",
            "upstream_model": "us.example.model", "provider_url": "https://bedrock.example.test",
            "endpoint_name": "team-maui", "route_name": "team-chat", "model_name": "team-chat",
            "journal_path": str(journal),
        }

    def exit_json(self, **data):
        raise Result(data)

    def fail_json(self, **data):
        raise Result({"failed": True, **data})


class FakeAPI:
    def __init__(self):
        self.token = "private-token"
        self.namespace = "c002-team-serving-default"
        self.backend = {"id": "backend-id", "namespace": self.namespace, "state": "BACKEND_STATE_RUNNING",
                        "external": {"providerType": "EXTERNAL_BACKEND_PROVIDER_AWS_BEDROCK",
                                     "upstreamModelName": "us.example.model",
                                     "providerEndpoint": {"url": "https://bedrock.example.test"}}}
        self.endpoints, self.routes, self.posts = [], [], []
        self.fail_post = False

    def authenticate(self):
        pass

    def request(self, method, path, body=None, **kwargs):
        path = urlsplit(path).path
        if path.endswith("/ai-chat/readiness"):
            return 200, {"inference_engine_url": "https://gateway.example.test"}
        if method == "GET":
            data = {"/api/v1/ai-gateway/backends": ("backends", [self.backend]),
                    "/api/v1/ai-gateway/endpoints": ("endpoints", self.endpoints),
                    "/api/v1/ai-gateway/model-routes": ("modelRoutes", self.routes)}
            key, value = data[path]
            return 200, {key: value, "nextPageToken": ""}
        self.posts.append(path)
        if self.fail_post:
            raise gateway_module.AwcApiError("unconfirmed write")
        if path.endswith("/endpoints"):
            endpoint = {"id": "endpoint-id", "namespace": self.namespace, "name": body["name"],
                        "state": "ENDPOINT_STATE_RUNNING",
                        "baseUrl": "https://gateway.example.test/namespaces/example/endpoints/team-maui/"}
            self.endpoints.append(endpoint)
            return 201, {"endpoint": endpoint}
        route = {"id": "route-id", "namespace": self.namespace, "name": body["name"],
                 "endpointId": body["endpointId"], "modelName": body["modelName"],
                 "backendIds": body["backendIds"], "state": "MODEL_ROUTE_STATE_RUNNING"}
        self.routes.append(route)
        return 201, {"modelRoute": route}


class GatewayRouteTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.module = FakeModule(Path(self.temp.name) / "gateway.json")
        self.api = FakeAPI()
        self.engines = [{"engine_type": "caii-engine", "status": "deployed",
                         "landing_page_url": "https://gateway.example.test/ui",
                         "blueprints": [{"blueprint_deployment_id": 42}]}]

    def run_module(self):
        with mock.patch.object(gateway_module, "AnsibleModule", return_value=self.module), \
             mock.patch.object(gateway_module, "AwcApi", return_value=self.api), \
             mock.patch.object(gateway_module, "inventory", return_value=self.engines):
            with self.assertRaises(Result) as result:
                gateway_module.main()
        return result.exception.data

    def test_creates_route_and_reuses_without_duplicate_writes(self):
        self.assertTrue(self.run_module()["changed"])
        self.assertEqual(len(self.api.posts), 2)
        self.assertFalse(self.run_module()["changed"])
        self.assertEqual(len(self.api.posts), 2)

    def test_check_mode_does_not_write(self):
        self.module.check_mode = True
        self.assertTrue(self.run_module()["changed"])
        self.assertFalse(self.api.posts)
        self.assertFalse(Path(self.module.params["journal_path"]).exists())

    def test_uncertain_write_blocks_retry(self):
        self.api.fail_post = True
        self.assertTrue(self.run_module()["failed"])
        self.api.fail_post = False
        result = self.run_module()
        self.assertTrue(result["failed"])
        self.assertIn("uncertain", result["msg"])
        self.assertEqual(len(self.api.posts), 1)

    def test_wrong_gateway_or_backend_rejected_before_writes(self):
        self.engines[0]["blueprints"] = [{"blueprint_deployment_id": 43}]
        self.assertTrue(self.run_module()["failed"])
        self.engines[0]["blueprints"] = [{"blueprint_deployment_id": 42}]
        self.api.backend["external"]["providerEndpoint"]["url"] = "https://wrong.example.test"
        self.assertTrue(self.run_module()["failed"])
        self.assertFalse(self.api.posts)


if __name__ == "__main__":
    unittest.main()
