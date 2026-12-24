#!/usr/bin/python
"""List or delete explicitly identified CCF project servers."""

DOCUMENTATION = r"""
---
module: ccf_project_nodes_delete
short_description: List or delete CCF project nodes
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Lists node IDs, names, and roles for an exactly identified project.
  - Deletes only the explicitly supplied server IDs after verifying their names
    and project and organization identities against the CCF server inventory.
  - The caller must independently establish ownership and explicitly confirm it.
  - Already absent IDs are unchanged unless a node with the expected name has
    a different ID, in which case the operation fails closed.
  - Confirms that the IDs disappear from the inventory; this does not establish
    that underlying cloud resources have finished deleting.
  - A request or verification failure after a write reports changed and an
    uncertain outcome. Inspect CCF before retrying.
  - Does not force-delete virtual clusters or include autoscaling servers.
  - Check mode is not supported.
options:
  action:
    type: str
    choices: [list, delete]
    default: delete
    description: List project nodes or delete explicitly owned nodes.
  api_url:
    type: str
    required: true
    description: HTTPS URL of the CCF API.
  organization_id:
    type: int
    required: true
    description: Expected CCF organization ID.
  project_id:
    type: int
    required: true
    description: Expected CCF project ID.
  project_name:
    type: str
    required: true
    description: Exact CCF project name.
  nodes:
    type: list
    elements: dict
    description: Nonempty list of independently owned node identities. Required for C(action=delete).
    suboptions:
      id:
        type: int
        required: true
        description: Server ID.
      name:
        type: str
        required: true
        description: Exact server name.
  ownership_confirmed:
    type: bool
    description: Must be true for C(action=delete), confirming every requested node is owned by this teardown.
  retries:
    type: int
    default: 5
    description: Maximum inventory checks after requesting deletion.
  delay:
    type: int
    default: 2
    description: Seconds between inventory checks.
  access_key:
    type: str
    description: CCF robot access key.
  secret_key:
    type: str
    description: CCF robot secret key.
  token:
    type: str
    description: CCF user token, mutually exclusive with robot credentials.
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
"""

EXAMPLES = r"""
- name: List project nodes
  cldr.automation.ccf_project_nodes_delete:
    action: list
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    project_name: team-awc
    token: "{{ ccf_token }}"

- name: Delete owned project nodes
  cldr.automation.ccf_project_nodes_delete:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    project_name: team-awc
    nodes:
      - {id: 123, name: team-worker-1}
    ownership_confirmed: true
    token: "{{ ccf_token }}"
"""

RETURN = r"""
nodes:
  description: Project node identities and roles.
  returned: success with action=list
  type: list
  elements: dict
  contains:
    id:
      description: Server ID.
      type: int
    name:
      description: Server name.
      type: str
    role:
      description: CCF server role.
      type: str
deleted:
  description: IDs requested for deletion and verified absent from inventory.
  returned: success with action=delete
  type: list
  elements: int
already_absent:
  description: Requested IDs already absent from inventory.
  returned: success with action=delete
  type: list
  elements: int
"""

import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


MAX_RESPONSE = 8 * 1024 * 1024
MAX_ID = 2 ** 31 - 1


def main():
    module = AnsibleModule(
        argument_spec={
            "action": {"type": "str", "choices": ["list", "delete"], "default": "delete"},
            "api_url": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "project_id": {"type": "int", "required": True},
            "project_name": {"type": "str", "required": True},
            "nodes": {"type": "list", "elements": "dict",
                      "options": {"id": {"type": "int", "required": True},
                                  "name": {"type": "str", "required": True}}},
            "ownership_confirmed": {"type": "bool"},
            "retries": {"type": "int", "default": 5},
            "delay": {"type": "int", "default": 2},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "token": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_together=[["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=False,
    )
    args = module.params
    try:
        url = urlsplit(args["api_url"])
        valid_url = (url.scheme == "https" and url.hostname and not url.username
                     and not url.password and url.path in ("", "/")
                     and not url.query and not url.fragment and url.port != 0)
    except ValueError:
        valid_url = False
    valid_id = lambda value: type(value) is int and 0 < value <= MAX_ID
    valid_name = lambda value: isinstance(value, str) and bool(value) and value.strip() == value
    action = args["action"]
    nodes = args["nodes"] or []
    if (not valid_url or not valid_id(args["organization_id"]) or not valid_id(args["project_id"])
            or not valid_name(args["project_name"])
            or not 1 <= args["retries"] <= 1000 or not 0 <= args["delay"] <= 3600):
        module.fail_json(msg="Provide valid CCF identity and polling settings.",
                         changed=False)
    if action == "delete" and (args["ownership_confirmed"] is not True or not nodes):
        module.fail_json(msg="Provide owned nodes and ownership confirmation for deletion.", changed=False)
    if action == "delete" and (any(not isinstance(node, dict) or not valid_id(node.get("id"))
            or not valid_name(node.get("name")) for node in nodes)
            or len({node["id"] for node in nodes}) != len(nodes)
            or len({node["name"] for node in nodes}) != len(nodes)):
        module.fail_json(msg="Node IDs and names must be valid and unique.", changed=False)
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.", changed=False)

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " Nodes may have changed; inspect CCF before retrying."
        module.fail_json(msg=message, changed=write_attempted)

    def request(method, path, body=None):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        try:
            response = open_url(
                args["api_url"].rstrip("/") + path, data=data, headers=headers,
                method=method, timeout=20, validate_certs=True, ca_path=args["ca_path"],
                url_username=key or None, url_password=secret or None,
                force_basic_auth=bool(key), follow_redirects="none",
                unredirected_headers=["Authorization"], use_netrc=False,
            )
            with response:
                status = response.getcode()
                content = response.read(MAX_RESPONSE + 1)
        except HTTPError as error:
            fail("CCF node request failed (HTTP status %s)." % error.code)
        except (URLError, OSError, ValueError):
            fail("CCF node request failed; check connectivity and TLS.")
        if status != 200 or len(content) > MAX_RESPONSE:
            fail("CCF returned an invalid node response.")
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid node data.")
        if not isinstance(result, dict):
            fail("CCF returned invalid node data.")
        if method != "GET" and result.get("isError", False) is not False:
            fail("CCF rejected the node deletion.")
        return result

    def inventory():
        result = request("GET", "/api/v1/servers/" + str(args["project_id"]))
        project, data = result.get("project"), result.get("data")
        if (not isinstance(project, dict) or type(project.get("id")) is not int
                or project["id"] != args["project_id"]
                or type(project.get("organizationId")) is not int
                or project["organizationId"] != args["organization_id"]
                or project.get("name") != args["project_name"] or not isinstance(data, list)):
            fail("CCF did not return the exact project identity and node inventory.")
        by_id, by_name = {}, {}
        for node in data:
            if (not isinstance(node, dict) or not valid_id(node.get("id"))
                    or not valid_name(node.get("name"))
                    or type(node.get("projectId")) is not int
                    or node["projectId"] != args["project_id"]
                    or type(node.get("organizationId")) is not int
                    or node["organizationId"] != args["organization_id"]
                    or node.get("projectName") != args["project_name"]
                    or node["id"] in by_id or node["name"] in by_name):
                fail("CCF returned invalid or duplicate project node inventory data.")
            by_id[node["id"]] = node
            by_name[node["name"]] = node
        for expected in nodes if action == "delete" else []:
            found = by_id.get(expected["id"])
            named = by_name.get(expected["name"])
            if ((found is not None and found["name"] != expected["name"])
                    or (named is not None and named["id"] != expected["id"])):
                fail("A requested node ID or name conflicts with the inventory.")
        return by_id

    current = inventory()
    if action == "list":
        if any(not valid_name(node.get("role")) for node in current.values()):
            fail("CCF returned invalid project node roles.")
        module.exit_json(changed=False, nodes=[
            {"id": node["id"], "name": node["name"], "role": node["role"]}
            for node in current.values()
        ])
    absent = [node["id"] for node in nodes if node["id"] not in current]
    targets = [node["id"] for node in nodes if node["id"] in current]
    if not targets:
        module.exit_json(changed=False, deleted=[], already_absent=absent)

    write_attempted = True
    request("POST", "/api/v1/project-deployment/delete",
            {"projectId": args["project_id"], "serverIds": targets,
             "forceDeleteVClusters": False, "deleteAutoscalingServers": False})
    for attempt in range(args["retries"]):
        current = inventory()
        if all(node_id not in current for node_id in targets):
            module.exit_json(changed=True, deleted=targets, already_absent=absent)
        if attempt + 1 < args["retries"]:
            time.sleep(args["delay"])
    fail("CCF accepted deletion, but node absence could not be verified.")


if __name__ == "__main__":
    main()
