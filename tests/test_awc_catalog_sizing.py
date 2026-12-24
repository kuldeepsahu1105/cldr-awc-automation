import copy
import http.server
import importlib.util
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.parse


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "collections/ansible_collections/cldr/automation/plugins/module_utils/awc_sizing.py"
SPEC = importlib.util.spec_from_file_location("awc_sizing", PATH)
SIZING = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SIZING)


def fixture():
    request = {
        "name": "sample", "blueprint_version_id": 10, "deploy_target": "new_cluster",
        "hardware_tier": "default", "cloud_credential_id": 42,
        "cluster_config": {"worker_node_groups": [
            {"name": "workers", "count": "auto", "disk_size": "auto", "flavor": "auto:first,second"},
            {"name": "explicit", "count": 7, "disk_size": 300, "flavor": "custom.type"},
        ]},
    }
    detail = {
        "blueprint_id": 8, "blueprint_version_id": 10,
        "engines": [{"instance_name": "compute", "name": "compute"}],
        "hardware_tiers": [{"name": "default", "cluster": {"node_groups": [
            {"id": "workers", "category": "worker", "node_count": {"minimum": 2, "default": 3},
             "resources": {"minimum": {"cpu": "8", "memory": "48Gi", "hasGPU": False}},
             "storage": {"disk": {"minimum": "50Gi", "default": "80Gi"}}},
            {"id": "explicit", "category": "worker"},
        ]}}],
    }
    flavors = [
        {"name": "first.large", "cpu": 32, "ram": 64, "gpu": False},
        {"name": "first.small", "cpu": 16, "ram": 64, "gpu": False},
        {"name": "first.undersized", "cpu": 8, "ram": 64, "gpu": False},
        {"name": "second.small", "cpu": 16, "ram": 48, "gpu": False},
    ]
    return request, detail, flavors


class SizingTest(unittest.TestCase):
    def test_auto_resolution_preserves_explicit_fields_and_source(self):
        request, detail, flavors = fixture()
        original = copy.deepcopy(request)
        result = SIZING.resolve_workers(request, detail, 8, "compute", flavors)
        self.assertEqual(result["cluster_config"]["worker_node_groups"], [
            {"name": "workers", "count": 3, "disk_size": 80, "flavor": "first.small"},
            {"name": "explicit", "count": 7, "disk_size": 300, "flavor": "custom.type"},
        ])
        self.assertEqual(request, original)

    def test_refuses_unverified_inputs(self):
        request, detail, flavors = fixture()
        cases = []
        bad = copy.deepcopy(detail)
        bad["blueprint_version_id"] = 11
        cases.append((request, bad, "identity"))
        bad = copy.deepcopy(detail)
        bad["engines"][0]["name"] = "udf-plugin"
        cases.append((request, bad, "UDF"))
        bad = copy.deepcopy(request)
        bad["reused_engines"] = [{"instance_name": "compute", "engine_deployment_id": 1}]
        cases.append((bad, detail, "reused engines"))
        bad = copy.deepcopy(request)
        bad["cluster_config"]["worker_node_groups"][0]["flavor"] = "auto"
        cases.append((bad, detail, "explicit ordered families"))
        bad = copy.deepcopy(detail)
        bad["hardware_tiers"][0]["cluster"]["node_groups"][0]["storage"] = {}
        cases.append((request, bad, "disk metadata"))
        for configured, metadata, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(SIZING.SizingError, message):
                    SIZING.resolve_workers(configured, metadata, 8, "compute", flavors)
        with self.assertRaisesRegex(SIZING.SizingError, "No matching flavor"):
            SIZING.resolve_workers(request, detail, 8, "compute", [])

    def test_workspace_minima_and_gpu_family_fallback(self):
        request, detail, flavors = fixture()
        group = detail["hardware_tiers"][0]["cluster"]["node_groups"][0]
        group["resources"]["minimum"]["hasGPU"] = True
        flavors.append({"name": "second.gpu", "cpu": 16, "ram": 48, "gpu": True})
        resolved = SIZING.resolve_workers(request, detail, 8, "awc-workspaces", flavors)
        worker = resolved["cluster_config"]["worker_node_groups"][0]
        self.assertEqual((worker["count"], worker["disk_size"], worker["flavor"]), (2, 50, "second.gpu"))
        del group["resources"]["minimum"]["hasGPU"]
        with self.assertRaisesRegex(SIZING.SizingError, "GPU requirements"):
            SIZING.resolve_workers(request, detail, 8, "compute", flavors)

    def test_lakehouse_and_mistral_workers_require_memory_baseline(self):
        for name in ("cle-nodes", "mistral-workers"):
            with self.subTest(name=name):
                request, detail, flavors = fixture()
                request["cluster_config"]["worker_node_groups"][0]["name"] = name
                group = detail["hardware_tiers"][0]["cluster"]["node_groups"][0]
                group["id"] = name
                group["resources"]["minimum"]["memory"] = "16Gi"
                flavors.append({"name": "first.memory", "cpu": 16, "ram": 128, "gpu": False})
                result = SIZING.resolve_workers(request, detail, 8, "compute", flavors)
                self.assertEqual(result["cluster_config"]["worker_node_groups"][0]["flavor"], "first.memory")

                del group["resources"]["minimum"]["cpu"]
                with self.assertRaises(SIZING.SizingError):
                    SIZING.resolve_workers(request, detail, 8, "compute", flavors)

    def test_new_udf_worker_headroom_and_explicit_counts(self):
        request, detail, flavors = fixture()
        detail["engines"].append({"name": "udf-plugin", "instance_name": "ranger"})
        groups = detail["hardware_tiers"][0]["cluster"]["node_groups"]
        groups[0]["exclusive_for"] = ["ranger"]
        result = SIZING.resolve_workers(request, detail, 8, "compute", flavors)
        self.assertEqual(result["cluster_config"]["worker_node_groups"][0]["count"], 4)
        groups[0]["node_count"]["default"] = 5
        result = SIZING.resolve_workers(request, detail, 8, "compute", flavors)
        self.assertEqual(result["cluster_config"]["worker_node_groups"][0]["count"], 5)
        groups[0]["exclusive_for"] = []
        groups[1]["exclusive_for"] = ["ranger"]
        result = SIZING.resolve_workers(request, detail, 8, "compute", flavors)
        self.assertEqual(result["cluster_config"]["worker_node_groups"][0]["count"], 5)
        self.assertEqual(result["cluster_config"]["worker_node_groups"][1]["count"], 7)

    def test_udf_ambiguous_or_invalid_placement_fails_closed(self):
        request, detail, flavors = fixture()
        detail["engines"].append({"name": "udf-plugin", "instance_name": "ranger"})
        with self.assertRaisesRegex(SIZING.SizingError, "placement is ambiguous"):
            SIZING.resolve_workers(request, detail, 8, "compute", flavors)
        groups = detail["hardware_tiers"][0]["cluster"]["node_groups"]
        groups[0]["exclusive_for"] = "ranger"
        with self.assertRaisesRegex(SIZING.SizingError, "placement metadata"):
            SIZING.resolve_workers(request, detail, 8, "compute", flavors)
        groups[0]["exclusive_for"] = ["ranger"]
        detail["engines"].append({"name": "udf", "instance_name": "ranger"})
        with self.assertRaisesRegex(SIZING.SizingError, "identity"):
            SIZING.resolve_workers(request, detail, 8, "compute", flavors)

    def test_udf_named_and_single_shared_worker_placement(self):
        request, detail, flavors = fixture()
        detail["engines"].append({"name": "udf-plugin", "instance_name": "ranger"})
        groups = detail["hardware_tiers"][0]["cluster"]["node_groups"]
        request["cluster_config"]["worker_node_groups"][0]["name"] = "udf-nodes"
        groups[0]["id"] = "udf-nodes"
        resolved = SIZING.resolve_workers(request, detail, 8, "compute", flavors)
        self.assertEqual(resolved["cluster_config"]["worker_node_groups"][0]["count"], 4)
        request["cluster_config"]["worker_node_groups"] = request["cluster_config"]["worker_node_groups"][:1]
        request["cluster_config"]["worker_node_groups"][0]["name"] = "shared"
        groups[0]["id"] = "shared"
        resolved = SIZING.resolve_workers(request, detail, 8, "compute", flavors)
        self.assertEqual(resolved["cluster_config"]["worker_node_groups"][0]["count"], 4)

    def test_read_only_plan_and_create_use_resolved_request(self):
        request, detail, flavors = fixture()
        calls, dry_runs, creates = [], [], []
        bad_pagination = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def response(self, status, value):
                data = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                calls.append(("GET", url.path))
                if self.headers.get("Authorization") != "Bearer private-token":
                    return self.response(401, {})
                if url.path == "/api/v1/console/blueprint-deployments":
                    data = [{"blueprint_deployment_id": 9, "service_name": body["name"],
                             "blueprint_name": "compute", "status": "deployed",
                             "created_at": "2026-01-01T00:00:00Z"} for body in creates]
                elif url.path == "/api/v1/console/blueprints/8":
                    return self.response(200, {"blueprint_id": 8, "name": "compute",
                                               "versions": [{"blueprint_version_id": 10}]})
                elif url.path == "/api/v1/console/blueprints/8/versions/10":
                    return self.response(200, detail)
                elif url.path == "/api/v1/console/flavors":
                    query = urllib.parse.parse_qs(url.query)
                    if query.get("cloud_credential_id") != ["42"]:
                        return self.response(400, {})
                    offset = int(query["offset"][0])
                    return self.response(200, {
                        "data": flavors[offset:offset + 2],
                        "pagination": {"offset": 0 if bad_pagination else offset, "total": len(flavors)},
                    })
                else:
                    return self.response(404, {})
                return self.response(200, {"data": data, "pagination": {"offset": 0, "total": len(data)}})

            def do_POST(self):
                url = urllib.parse.urlsplit(self.path)
                calls.append(("POST", self.path))
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if urllib.parse.parse_qs(url.query).get("dry_run") == ["true"]:
                    dry_runs.append(body)
                    return self.response(200, {"valid": True, "errors": []})
                creates.append(body)
                return self.response(202, {"blueprint_deployment_id": 9, "service_name": body["name"],
                                           "blueprint_name": "compute", "status": "deployed",
                                           "created_at": "2026-01-01T00:00:00Z"})

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                 "-out", str(cert), "-days", "1", "-subj", "/CN=localhost",
                 "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            source = path / "request.json"
            source.write_text(json.dumps(request))
            playbook = path / "playbook.yml"
            playbook.write_text(
                "- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n"
                "    - cldr.automation.awc_blueprint_deployment:\n"
                f"        api_url: https://localhost:{server.server_port}\n"
                f"        ca_path: {cert}\n        token: private-token\n"
                f"        deployment_file: {source}\n        sizing_blueprint_id: 8\n"
                "      register: result\n"
                "    - debug:\n        var: result.sizing_plan\n"
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AWC_", "CCF_"))}
            env["ANSIBLE_LOCAL_TEMP"] = str(path / "ansible-tmp")

            def run(*extra):
                return subprocess.run(
                    ["ansible-playbook", "-i", "inventory/hosts.yml", str(playbook), *extra],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=40,
                )

            try:
                planned = run("--check")
                self.assertEqual(planned.returncode, 0, planned.stdout + planned.stderr)
                self.assertFalse(creates)
                self.assertEqual(dry_runs[-1]["cluster_config"]["worker_node_groups"][0],
                                 {"name": "workers", "count": 3, "disk_size": 80, "flavor": "first.small"})
                self.assertIn("first.small", planned.stdout)
                self.assertEqual(json.loads(source.read_text()), request)
                created = run()
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(creates, [dry_runs[-1]])
                self.assertNotIn("private-token", planned.stdout + created.stdout)
                detail["blueprint_version_id"] = 11
                source.write_text(json.dumps(dict(request, name="other")))
                rejected = run()
                self.assertNotEqual(rejected.returncode, 0)
                self.assertEqual(len(creates), 1)
                detail["blueprint_version_id"] = 10
                bad_pagination.append(True)
                dry_run_count = len(dry_runs)
                rejected = run()
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("incomplete or inconsistent flavor inventory", rejected.stdout)
                self.assertEqual(len(creates), 1)
                self.assertEqual(len(dry_runs), dry_run_count)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
