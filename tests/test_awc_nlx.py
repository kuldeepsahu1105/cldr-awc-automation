import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "collections"))
api_stub = types.ModuleType("ansible_collections.cldr.automation.plugins.module_utils.awc_api")
api_stub.AwcApiError = type("AwcApiError", (Exception,), {})
class ApiStatusError(api_stub.AwcApiError):
    def __init__(self, status):
        self.status = status


api_stub.AwcApiStatusError = ApiStatusError
with mock.patch.dict(sys.modules, {api_stub.__name__: api_stub}):
    spec = importlib.util.spec_from_file_location(
        "awc_nlx_test", ROOT / "collections/ansible_collections/cldr/automation/plugins/module_utils/awc_nlx.py"
    )
    nlx = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(nlx)


def detail():
    def group(name, category, count, owners=None):
        return {"id": name, "category": category, "node_count": {"minimum": count, "default": count},
                "storage": {"disk": {"minimum": "50Gi"}}, "exclusive_for": owners or []}
    return {
        "blueprint_id": 20, "blueprint_version_id": 21,
        "engines": [{"instance_name": "workspaces"}, {"instance_name": "cair"}, {"instance_name": "asf"}],
        "hardware_tiers": [{"name": "default", "cluster": {"node_groups": [
            group("control", "master", 1), group("workers", "worker", 2),
            group("old", "worker", 1, ["workspaces"]),
        ]}}],
    }


class API:
    def __init__(self):
        self.engines = [
            {"engine_deployment_id": 10, "engine_type": "awc-workspaces",
             "blueprints": [{"blueprint_deployment_id": 5}]},
            {"engine_deployment_id": 11, "engine_type": "other",
             "blueprints": [{"blueprint_deployment_id": 6}]},
        ]
        self.slots = [{"instance_name": "workspaces", "candidates": [
            {"engine_deployment_id": 10, "eligible": True, "status": "deployed",
             "wired_dependencies": [{"instance_name": "udf", "engine_deployment_id": 11}]},
        ]}, {"instance_name": "udf", "candidates": [
            {"engine_deployment_id": 11, "eligible": True, "status": "deployed"},
        ]}]
        self.incomplete = False

    def request(self, method, path, **kwargs):
        url = urlsplit(path)
        if url.path.endswith("/engine-deployments"):
            offset = int(parse_qs(url.query)["offset"][0])
            data = self.engines[offset:offset + 1]
            return 200, {"data": [] if self.incomplete else data,
                         "pagination": {"offset": offset, "total": len(self.engines)}}
        if url.path.endswith("/reuse-candidates"):
            return 200, {"instances": self.slots}
        raise AssertionError(path)


class NlxPlanningTest(unittest.TestCase):
    def test_platform_falls_back_only_on_first_page_not_found(self):
        class Catalog:
            def __init__(self, status):
                self.status, self.paths = status, []

            def request(self, method, path, **kwargs):
                url = urlsplit(path)
                self.paths.append(url.path)
                if url.path.endswith("/platform-blueprints"):
                    raise ApiStatusError(self.status)
                if url.path.endswith("/blueprints"):
                    return 200, {"data": [{"name": "maui", "blueprint_id": 20}],
                                 "pagination": {"offset": 0, "total": 1}}
                if url.path.endswith("/blueprints/20"):
                    return 200, {"name": "maui", "blueprint_id": 20, "latest_version": "new",
                                 "versions": [{"blueprint_version_id": 19, "version": "old"},
                                              {"blueprint_version_id": 21, "version": "new"}]}
                if url.path.endswith("/versions/21"):
                    return 200, detail()
                raise AssertionError(path)

        missing = Catalog(404)
        self.assertEqual(nlx.platform_blueprint(missing, "maui")[0]["blueprint_id"], 20)
        self.assertIn("/api/v1/console/blueprints", missing.paths)
        for status in (401, 403, 500):
            api = Catalog(status)
            with self.assertRaises(ApiStatusError):
                nlx.platform_blueprint(api, "maui")
            self.assertNotIn("/api/v1/console/blueprints", api.paths)

    def test_no_fallback_after_partial_platform_inventory(self):
        class Catalog:
            def request(self, method, path, **kwargs):
                offset = int(parse_qs(urlsplit(path).query)["offset"][0])
                if offset:
                    raise ApiStatusError(404)
                return 200, {"data": [{"name": "maui", "blueprint_id": 20}],
                             "pagination": {"offset": 0, "total": 2}}

        with self.assertRaises(ApiStatusError):
            nlx.platform_blueprint(Catalog(), "maui")

    def test_selects_workspace_engine_and_its_wired_dependency(self):
        api = API()
        self.assertEqual(nlx.workspace_reuse(api, detail(), 5), [
            {"instance_name": "udf", "engine_deployment_id": 11},
            {"instance_name": "workspaces", "engine_deployment_id": 10},
        ])

    def test_incomplete_ambiguous_or_unready_inventory_fails(self):
        api = API()
        api.incomplete = True
        with self.assertRaisesRegex(api_stub.AwcApiError, "incomplete"):
            nlx.workspace_reuse(api, detail(), 5)
        api.incomplete = False
        api.slots[0]["candidates"][0]["eligible"] = False
        with self.assertRaisesRegex(api_stub.AwcApiError, "No compatible"):
            nlx.workspace_reuse(api, detail(), 5)
        api.slots[0]["candidates"][0]["eligible"] = True
        api.engines.append({"engine_deployment_id": 12, "engine_type": "awc-workspaces",
                            "blueprints": [{"blueprint_deployment_id": 5}]})
        api.slots[0]["candidates"].append({"engine_deployment_id": 12, "eligible": True, "status": "deployed"})
        with self.assertRaisesRegex(api_stub.AwcApiError, "Multiple"):
            nlx.workspace_reuse(api, detail(), 5)

    def test_defaults_are_catalog_driven_and_skip_reused_exclusive_groups(self):
        refs = [{"instance_name": "workspaces", "engine_deployment_id": 10}]
        config = nlx.make_topology(detail(), "default", "master", "worker", "bastion", refs, "maui")
        self.assertEqual(config["master_node_groups"][0]["count"], 1)
        self.assertEqual(config["worker_node_groups"], [
            {"name": "workers", "flavor": "worker", "count": 2, "disk_size": 50},
        ])
        storage = nlx.storage_bindings("maui", detail(), "shared-bucket", refs)
        self.assertEqual(set(storage), {"cair", "asf"})
        self.assertNotIn("delete", storage["asf"][0]["permissions"])

    def test_workspace_uses_tier_minima_and_accepts_workspaces_slot(self):
        config = detail()
        group = config["hardware_tiers"][0]["cluster"]["node_groups"][1]
        group["node_count"]["default"] = 8
        group["storage"]["disk"]["default"] = "200Gi"
        topology = nlx.make_topology(config, "default", "master", "worker", "bastion", [], "workspaces")
        worker = topology["worker_node_groups"][0]
        self.assertEqual((worker["count"], worker["disk_size"]), (2, 50))
        storage = nlx.storage_bindings("workspaces", config, "shared-bucket", [])
        self.assertEqual(storage["workspaces"][0]["names"], ["artifacts"])

    def test_missing_topology_and_unknown_tier_fail(self):
        with self.assertRaisesRegex(api_stub.AwcApiError, "unavailable"):
            nlx.make_topology(detail(), "unknown", "master", "worker", "bastion", [], "maui")
        config = detail()
        config["hardware_tiers"][0]["cluster"]["node_groups"][0]["storage"] = []
        with self.assertRaisesRegex(api_stub.AwcApiError, "disk requirements"):
            nlx.make_topology(config, "default", "master", "worker", "bastion", [], "maui")


if __name__ == "__main__":
    unittest.main()
