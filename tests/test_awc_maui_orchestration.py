import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible is required")
class MauiOrchestrationTest(unittest.TestCase):
    def test_check_mode_stops_after_each_new_deployment_preflight(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            library = path / "library"
            library.mkdir()
            (library / "awc_mock.py").write_text('''#!/usr/bin/python
import json, os, sys
from ansible.module_utils.basic import _load_params
args = _load_params()
kind = args["mock_kind"]
with open(os.environ["MOCK_LOG"], "a") as log:
    log.write(kind + "\\\\n")
result = {"changed": False}
if kind == "helm":
    result["status"] = {"status": "deployed", "release_values": {"features": {
        "workloadDelegation": True, "childNamespaceDelegation": True, "knoxTrustedIssuer": True}}}
elif kind.startswith("plan-"):
    result.update(request={"name": kind[5:]}, blueprint_names=[kind[5:]])
elif kind == "deploy":
    name = args["deployment"]["name"]
    if os.environ["MOCK_NEW"] == name:
        result.update(planned=True, deployments=[])
    else:
        result["deployments"] = [{"status": "deployed", "blueprint_deployment_id": 5}]
print(json.dumps(result))
sys.exit(0)
'''.replace('\\\\n', '\\n'))
            playbook = yaml.safe_load((ROOT / "playbooks/install-awc-maui.yml").read_text())
            tasks = playbook[0]["tasks"]
            tasks[0]["ansible.builtin.command"]["argv"][1] = str(ROOT / "scripts/read-env.py")
            for task in tasks:
                for module, kind in (
                    ("kubernetes.core.helm_info", "helm"),
                    ("cldr.automation.awc_deployment_prerequisites", "prerequisites"),
                    ("cldr.automation.awc_nlx_plan", None),
                    ("cldr.automation.awc_blueprint_deployment", "deploy"),
                ):
                    if module in task:
                        args = task.pop(module)
                        args["mock_kind"] = kind or "plan-" + args["kind"]
                        task["awc_mock"] = args
            rendered = path / "maui.yml"
            rendered.write_text(yaml.safe_dump(playbook, sort_keys=False))
            config = path / "input.env"
            config.write_text("AWC_API_URL=https://awc.example.test\nAWC_TOKEN=token\n"
                              "PREFIX=team\nCCF_CLOUD_CREDENTIAL_NAME=cloud\n")
            config.chmod(0o600)
            log = path / "log"
            env = dict(os.environ, ANSIBLE_LIBRARY=str(library), AWC_ENV_FILE=str(config),
                       MOCK_LOG=str(log), ANSIBLE_NOCOLOR="1")
            for new, expected in (
                ("workspaces", ["helm", "prerequisites", "plan-workspaces", "deploy"]),
                ("maui", ["helm", "prerequisites", "plan-workspaces", "deploy", "plan-maui", "deploy"]),
            ):
                if log.exists():
                    log.unlink()
                env["MOCK_NEW"] = new
                result = subprocess.run(
                    ["ansible-playbook", "-i", "localhost,", str(rendered), "--check",
                     "-e", '{"awc_nlx_bucket":"bucket","awc_workload_identity_kubeconfig_path":"/tmp/kubeconfig"}'],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=90,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(log.read_text().splitlines(), expected)


if __name__ == "__main__":
    unittest.main()
