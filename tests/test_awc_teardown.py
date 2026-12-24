import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MOCK_MODULE = r'''#!/usr/bin/python3
import json
import os
from ansible.module_utils.basic import AnsibleModule

module = AnsibleModule(argument_spec={
    "api_url": {"type": "str"}, "action": {"type": "str"},
    "organization_id": {"type": "int"}, "project_id": {"type": "int"},
    "project_name": {"type": "str"}, "name": {"type": "str"},
    "namespace": {"type": "str"}, "project_app_id": {"type": "int"},
    "catalog_app_id": {"type": "int"}, "nodes": {"type": "list"},
    "uninstall_retries": {"type": "int"}, "uninstall_delay": {"type": "int"},
    "ownership_confirmed": {"type": "bool"}, "retries": {"type": "int"},
    "delay": {"type": "int"}, "access_key": {"type": "str", "no_log": True},
    "secret_key": {"type": "str", "no_log": True}, "token": {"type": "str", "no_log": True},
    "ca_path": {"type": "str"},
})
path = os.environ["AWC_TEARDOWN_TEST_STATE"]
with open(path) as stream:
    state = json.load(stream)
kind = "KIND"
action = module.params["action"]
state["calls"].append([kind, action])
result = {"changed": False}
if kind == "project":
    if action == "list":
        result["projects"] = state["projects"]
    else:
        assert module.params["project_id"] == 42 and module.params["organization_id"] == 7
        assert module.params["name"] == "team-awc"
        state["projects"] = []
        result["changed"] = True
elif kind == "app":
    if action == "list":
        if state.get("insert_after_uninstall") and ["app", "uninstall"] in state["calls"]:
            state["apps"] = [{"id": 13, "name": "unrelated", "namespace": "other", "catalog_app_id": 88}]
        result["applications"] = state["apps"]
    elif state.get("uninstall_fails"):
        with open(path, "w") as stream:
            json.dump(state, stream)
        module.fail_json(msg="simulated uninstall failure")
    else:
        assert module.params["project_app_id"] == 11 and module.params["catalog_app_id"] == 99
        assert module.params["name"] == "anywhere-cloud" and module.params["namespace"] == "awc-core"
        state["apps"] = []
        result["changed"] = True
elif kind == "nodes":
    if action == "list":
        result["nodes"] = state["nodes"]
    else:
        assert module.params["nodes"] == [{"id": 101, "name": "worker"}]
        assert module.params["ownership_confirmed"] is True
        state["nodes"] = []
        result["changed"] = True
with open(path, "w") as stream:
    json.dump(state, stream)
module.exit_json(**result)
'''


class AwcTeardownTest(unittest.TestCase):
    def test_teardown_safety_and_idempotence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "tasks").mkdir()
            (path / "library").mkdir()
            text = (ROOT / "playbooks/remove-catalog-managed-awc-project.yml").read_text()
            for name, kind in (("ccf_project_nodes_delete", "nodes"), ("ccf_project_app", "app"),
                               ("ccf_project", "project")):
                text = text.replace("cldr.automation." + name + ":", "awc_mock_" + kind + ":")
                (path / "library" / ("awc_mock_" + kind + ".py")).write_text(MOCK_MODULE.replace("KIND", kind))
            (path / "teardown.yml").write_text(text)
            (path / "tasks/awc-load-env.yml").write_text(
                "---\n- ansible.builtin.set_fact:\n"
                "    ccf_settings: {api_url: 'https://ccf.example.com', access_key: key, secret_key: secret, ca_file: ''}\n")
            (path / "tasks/ccf-authenticate.yml").write_text("---\n- ansible.builtin.set_fact: {ccf_login: {}}\n")
            (path / "tasks/ccf-resolve-identity.yml").write_text("---\n- ansible.builtin.set_fact: {ccf_organization_id: 7}\n")
            state_path = path / "state.json"
            env = dict(os.environ, AWC_TEARDOWN_TEST_STATE=str(state_path),
                       ANSIBLE_LIBRARY=str(path / "library"), ANSIBLE_LOCAL_TEMP=str(path / "tmp"))

            def execute(state, *options):
                state.setdefault("calls", [])
                state_path.write_text(json.dumps(state))
                result = subprocess.run(
                    ["ansible-playbook", "-i", "localhost,", str(path / "teardown.yml"),
                     "-e", "ccf_awc_project_name=team-awc", "-e", "awc_teardown_retries=1",
                     "-e", "awc_teardown_poll_interval=1", *options],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=90,
                )
                return result, json.loads(state_path.read_text())

            def initial():
                return {"projects": [{"id": 42, "name": "team-awc", "organization_id": 7, "status": "Ready"}],
                        "apps": [{"id": 11, "name": "anywhere-cloud", "namespace": "awc-core",
                                  "catalog_app_id": 99}],
                        "nodes": [{"id": 101, "name": "worker", "role": "Kubeworker"}]}

            confirm = ("-e", "awc_teardown_confirm_project=team-awc",
                       "-e", '{"awc_teardown_confirm_node_ids":[101]}')
            result, state = execute(initial())
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(state["calls"], [])

            result, state = execute(initial(), "-e", "awc_teardown_confirm_project=team-awc")
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(any(action != "list" for _, action in state["calls"]))
            result, state = execute(initial(), "-e", "awc_teardown_confirm_project=team-awc",
                                    "-e", '{"awc_teardown_confirm_node_ids":[999]}')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(any(action != "list" for _, action in state["calls"]))

            result, state = execute(initial(), *confirm)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(state["projects"], [])
            calls = state["calls"]
            self.assertLess(calls.index(["app", "uninstall"]), calls.index(["nodes", "delete"]))
            self.assertLess(calls.index(["nodes", "delete"]), calls.index(["project", "delete"]))

            result, state = execute({"projects": [], "apps": [], "nodes": []}, *confirm)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(state["calls"], [["project", "list"]])

            other = initial()
            other["apps"].append({"id": 12, "name": "other-app", "namespace": "other", "catalog_app_id": 88})
            result, state = execute(other, *confirm)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(any(action != "list" for _, action in state["calls"]))

            failed = initial()
            failed["uninstall_fails"] = True
            result, state = execute(failed, *confirm)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(["nodes", "delete"], state["calls"])
            result, state = execute(failed, *confirm, "-e", "awc_teardown_continue_on_uninstall_failure=true")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(["project", "delete"], state["calls"])

            raced = initial()
            raced["insert_after_uninstall"] = True
            result, state = execute(raced, *confirm, "-e", "awc_teardown_continue_on_uninstall_failure=true")
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(["nodes", "delete"], state["calls"])

            not_ready = initial()
            not_ready["projects"][0]["status"] = "Deleting"
            result, state = execute(not_ready, *confirm)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(["project", "delete"], state["calls"])

            duplicate = initial()
            duplicate["projects"].append({"id": 43, "name": "team-awc", "organization_id": 7})
            result, state = execute(duplicate, *confirm)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(any(action != "list" for _, action in state["calls"]))


if __name__ == "__main__":
    unittest.main()
