#!/usr/bin/python
"""Add or reuse named CCF project servers."""

DOCUMENTATION = r"""
---
module: ccf_project_nodes
short_description: Add or reuse CCF project nodes
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Adds missing workers, masters, and one bastion, in that order.
  - Reuses existing names only when role, flavor, and disk match exactly.
  - Verifies the resulting inventory after creation.
  - Requires project status C(Ready) or C(Null) before each creation; matching
    existing nodes can be reused regardless of project status.
  - Does not change network settings or verify network isolation.
  - Does not update or remove existing nodes.
  - Does not commit the project or wait for cluster health.
  - A no-change result does not establish whether existing nodes have been committed.
  - The API does not expose a documented pending-deployment indicator; the
    returned C(deployment_pending) is null rather than a guessed state.
  - Check mode is not supported.
options:
  api_url:
    type: str
    required: true
    description: HTTPS URL of the CCF API.
  project_id:
    type: int
    required: true
    description: Existing project ID.
  name_prefix:
    type: str
    required: true
    description: Prefix for worker-N, master-N, and bastion names.
  worker_count:
    type: int
    required: true
    description: Number of workers, between 0 and 1000.
  master_count:
    type: int
    required: true
    description: Number of masters, between 0 and 1000.
  worker_flavor:
    type: str
    required: true
    description: Worker flavor name.
  master_flavor:
    type: str
    required: true
    description: Master flavor name.
  bastion_flavor:
    type: str
    required: true
    description: Bastion flavor name.
  worker_disk_gib:
    type: int
    required: true
    description: Worker disk size in GiB, between 30 and 4095.
  master_disk_gib:
    type: int
    required: true
    description: Master disk size in GiB, between 30 and 4095.
  bastion_disk_gib:
    type: int
    required: true
    description: Bastion disk size in GiB, between 30 and 4095.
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
- name: Add missing project nodes
  cldr.automation.ccf_project_nodes:
    api_url: https://ccf.example.com
    project_id: 42
    name_prefix: team
    worker_count: 2
    master_count: 1
    worker_flavor: worker
    master_flavor: master
    bastion_flavor: small
    worker_disk_gib: 100
    master_disk_gib: 100
    bastion_disk_gib: 30
    token: "{{ ccf_token }}"
"""

RETURN = r"""
created:
  description: Names of nodes created during this invocation.
  returned: success
  type: list
  elements: str
reused:
  description: Names of existing nodes matching the requested settings.
  returned: success
  type: list
  elements: str
deployment_pending:
  description: Always null because pending deployment cannot be determined from the documented API.
  returned: success
  type: raw
"""

import json
import math
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


GIB = 1024 ** 3
MAX_RESPONSE = 8 * 1024 * 1024


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "project_id": {"type": "int", "required": True},
            "name_prefix": {"type": "str", "required": True},
            "worker_count": {"type": "int", "required": True},
            "master_count": {"type": "int", "required": True},
            "worker_flavor": {"type": "str", "required": True},
            "master_flavor": {"type": "str", "required": True},
            "bastion_flavor": {"type": "str", "required": True},
            "worker_disk_gib": {"type": "int", "required": True},
            "master_disk_gib": {"type": "int", "required": True},
            "bastion_disk_gib": {"type": "int", "required": True},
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
        parsed = urlsplit(args["api_url"])
        valid_url = (parsed.scheme == "https" and parsed.hostname and not parsed.username
                     and not parsed.password and parsed.path in ("", "/")
                     and not parsed.query and not parsed.fragment and parsed.port != 0)
    except ValueError:
        valid_url = False
    if not valid_url:
        module.fail_json(msg="Provide an HTTPS CCF API URL without a path.")
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.")
    if not 0 < args["project_id"] <= 2147483647:
        module.fail_json(msg="Provide a positive 32-bit project ID.")
    for role in ("worker", "master", "bastion"):
        if not args[role + "_flavor"] or args[role + "_flavor"].strip() != args[role + "_flavor"]:
            module.fail_json(msg="Provide nonempty flavor names without surrounding whitespace.")
        if not 30 <= args[role + "_disk_gib"] <= 4095:
            module.fail_json(msg="Disk sizes must be whole GiB between 30 and 4095.")
    if any(not 0 <= args[role + "_count"] <= 1000 for role in ("worker", "master")):
        module.fail_json(msg="Worker and master counts must be between 0 and 1000.")

    desired = []
    for role, api_role in (("worker", "Kubeworker"), ("master", "Kubemaster"), ("bastion", "Bastion")):
        names = ([args["name_prefix"] + "-bastion"] if role == "bastion" else
                 [args["name_prefix"] + "-" + role + "-" + str(i)
                  for i in range(1, args[role + "_count"] + 1)])
        for name in names:
            if not re.fullmatch(r"[a-z](?!.*--)[a-z0-9-]*[a-z0-9]", name):
                module.fail_json(msg="Node names must use lowercase letters, digits, and single hyphens.")
            desired.append({"name": name, "role": api_role, "flavor": args[role + "_flavor"],
                            "diskSize": args[role + "_disk_gib"] * GIB})

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " Project nodes may have changed; inspect CCF before retrying."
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
            fail(f"CCF node request failed (HTTP status {error.code}).")
        except (URLError, OSError, ValueError):
            fail("CCF node request failed; check connectivity and TLS.")
        if status != 200 or len(content) > MAX_RESPONSE:
            fail("CCF returned an invalid node response.")
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid node data.")
        if method != "GET" and (not isinstance(result, dict) or result.get("isError") is not False
                                 or type(result.get("status")) is not int
                                 or not -(2 ** 31) <= result["status"] < 2 ** 31):
            fail("CCF rejected the node change or returned an invalid response.")
        return result

    def inventory():
        result = request("GET", "/api/v1/servers/" + str(args["project_id"]))
        if (not isinstance(result, dict) or not isinstance(result.get("data"), list)
                or not isinstance(result.get("project"), dict)
                or type(result["project"].get("id")) is not int
                or result["project"]["id"] != args["project_id"]
                or not isinstance(result["project"].get("name"), str)
                or not result["project"]["name"]):
            fail("CCF returned an invalid project node inventory.")
        if any(len(result["project"]["name"]) + len(item["name"]) > 40 for item in desired):
            fail("A requested node name and project name exceed the 40-character combined limit.")
        by_name, ids = {}, set()
        for item in result["data"]:
            if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    or not item["name"] or type(item.get("id")) is not int or item["id"] <= 0
                    or type(item.get("projectId")) is not int or item["projectId"] != args["project_id"]
                    or item["id"] in ids or item["name"] in by_name):
                fail("CCF returned invalid or duplicate project node inventory data.")
            ids.add(item["id"])
            by_name[item["name"]] = item
        return by_name, result["project"].get("status")

    def matches(item, wanted):
        size = item.get("diskSize")
        return (isinstance(item.get("role"), str) and item["role"] == wanted["role"]
                and isinstance(item.get("flavor"), str) and item["flavor"] == wanted["flavor"]
                and type(size) in (int, float) and (type(size) is int or math.isfinite(size))
                and size == wanted["diskSize"])

    existing, project_status = inventory()
    for wanted in desired:
        item = existing.get(wanted["name"])
        if item is not None and not matches(item, wanted):
            fail("Existing node %s has conflicting or unverifiable settings." % wanted["name"])
    reused = [item["name"] for item in desired if item["name"] in existing]
    missing = [item for item in desired if item["name"] not in existing]
    for index, wanted in enumerate(missing):
        if index:
            current, project_status = inventory()
            if wanted["name"] in current:
                fail("Node %s appeared during reconciliation; inspect CCF before retrying." % wanted["name"])
        if project_status not in ("Ready", "Null"):
            fail("Project status is missing, busy, failed, or unsupported; node creation requires Ready or Null.")
        body = dict(wanted, projectId=args["project_id"], count=1, spotInstance=False, useLocalDisk=False)
        write_attempted = True
        request("POST", "/api/v1/servers/create", body)

    if missing:
        for attempt in range(5):
            current, _ = inventory()
            for wanted in desired:
                item = current.get(wanted["name"])
                if item is not None and not matches(item, wanted):
                    fail("Node %s has conflicting or unverifiable settings after creation." % wanted["name"])
            if all(wanted["name"] in current for wanted in desired):
                break
            if attempt < 4:
                time.sleep(2)
        else:
            fail("CCF accepted node creation, but the requested inventory could not be verified.")
    module.exit_json(changed=bool(missing), created=[item["name"] for item in missing], reused=reused,
                     deployment_pending=None)


if __name__ == "__main__":
    main()
