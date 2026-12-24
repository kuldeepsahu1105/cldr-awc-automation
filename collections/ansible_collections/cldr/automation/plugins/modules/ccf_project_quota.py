#!/usr/bin/python
"""Reconcile CCF project server and optional VM quota minimums."""

DOCUMENTATION = r"""
---
module: ccf_project_quota
short_description: Raise CCF project quota minimums
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Raises insufficient server and VM quotas without lowering existing limits.
  - Omitted minimums preserve their current values; specify at least one minimum.
  - All existing quotas must satisfy API update limits when any quota is changed.
  - The API has no conditional update; concurrent quota edits can be overwritten.
  - Missing, nonpositive, non-finite, or unrepresentable existing quotas are rejected.
  - Check mode is not supported.
options:
  api_url:
    type: str
    required: true
    description: HTTPS CCF API URL without a path.
  organization_id:
    type: int
    required: true
    description: Organization containing the project.
  project_id:
    type: int
    required: true
    description: Project to reconcile.
  server_cpu:
    type: int
    description: Optional minimum server CPU cores, from 1 to 1000000.
  server_ram_gib:
    type: int
    description: Optional minimum server RAM in whole GiB, from 1 to 102400.
  server_disk_gib:
    type: int
    description: Optional minimum server disk capacity in whole GiB, from 1 to 102400.
  vm_cpu:
    type: int
    description: Optional minimum VM CPU cores, from 1 to 1000000.
  vm_ram_gib:
    type: int
    description: Optional minimum VM RAM in whole GiB, from 1 to 102400.
  vm_volume_size_gib:
    type: float
    description: Optional minimum VM volume capacity in GiB, from 1 to 102400.
  access_key:
    type: str
    description: CCF robot access key, paired with secret_key.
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
- name: Ensure cluster server quota minimums
  cldr.automation.ccf_project_quota:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    server_cpu: 26
    server_ram_gib: 100
    server_disk_gib: 300
    vm_cpu: 8
    vm_ram_gib: 32
    vm_volume_size_gib: 100
    token: "{{ ccf_token }}"

- name: Raise VM quota without changing server quotas
  cldr.automation.ccf_project_quota:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    vm_cpu: 8
    vm_ram_gib: 32
    vm_volume_size_gib: 100
    token: "{{ ccf_token }}"
"""

RETURN = r"""
quota:
  description: Verified project quota, in API units (RAM and server disk in bytes; VM volume in GiB).
  returned: success
  type: dict
quota_id:
  description: CCF quota ID resolved from the project.
  returned: success
  type: int
"""

import json
import math
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


GIB = 1073741824
MAX_GIB = 102400
FIELDS = ("serverCpu", "serverRam", "serverDiskSize", "vmCpu", "vmRam", "vmVolumeSize")


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "project_id": {"type": "int", "required": True},
            "server_cpu": {"type": "int"},
            "server_ram_gib": {"type": "int"},
            "server_disk_gib": {"type": "int"},
            "vm_cpu": {"type": "int"},
            "vm_ram_gib": {"type": "int"},
            "vm_volume_size_gib": {"type": "float"},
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
        api = urlsplit(args["api_url"])
        valid_url = (api.scheme == "https" and api.hostname and not api.username and not api.password
                     and api.path in ("", "/") and not api.query and not api.fragment
                     and (api.port is None or api.port > 0))
    except ValueError:
        valid_url = False
    if (not valid_url or not 0 < args["organization_id"] <= 2147483647
            or not 0 < args["project_id"] <= 2147483647
            or (args["server_cpu"] is not None and not 1 <= args["server_cpu"] <= 1000000)
            or (args["server_ram_gib"] is not None and not 1 <= args["server_ram_gib"] <= MAX_GIB)
            or (args["server_disk_gib"] is not None and not 1 <= args["server_disk_gib"] <= MAX_GIB)
            or (args["vm_cpu"] is not None and not 1 <= args["vm_cpu"] <= 1000000)
            or (args["vm_ram_gib"] is not None and not 1 <= args["vm_ram_gib"] <= MAX_GIB)
            or (args["vm_volume_size_gib"] is not None
                and (not math.isfinite(args["vm_volume_size_gib"])
                     or not 1 <= args["vm_volume_size_gib"] <= MAX_GIB))):
        module.fail_json(msg="Provide an HTTPS CCF URL, positive IDs and quota minimums within API limits.")
    if all(args[field] is None for field in ("server_cpu", "server_ram_gib", "server_disk_gib",
                                             "vm_cpu", "vm_ram_gib", "vm_volume_size_gib")):
        module.fail_json(msg="Provide at least one server or VM quota minimum.")
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.")

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " The quota may have changed; inspect CCF before retrying."
        module.fail_json(msg=message, changed=write_attempted)

    def request(method, path, body=None):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, allow_nan=False).encode("utf-8")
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
                content = response.read(8 * 1024 * 1024 + 1)
        except HTTPError as error:
            fail(f"CCF quota request failed (HTTP status {error.code}).")
        except (URLError, OSError, ValueError):
            fail("CCF quota request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid quota response.")
        if method != "GET" and not content:
            return
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid quota data.")
        if not isinstance(result, dict):
            fail("CCF returned invalid quota data.")
        if method != "GET" and result.get("isError", False) is not False:
            fail("CCF rejected the quota change.")
        return result

    def inventory(path, query):
        items, expected = [], None
        for _ in range(100):
            result = request("GET", path + "?" + urlencode(dict(query, Limit=100, Offset=len(items))))
            batch, total = result.get("data"), result.get("totalCount")
            if (not isinstance(batch, (list, type(None))) or "data" not in result
                    or type(total) is not int or total < 0
                    or (expected is not None and total != expected)
                    or type(result.get("offset")) is not int or result["offset"] != len(items)
                    or type(result.get("hasMore")) is not bool):
                fail("CCF returned an incomplete or inconsistent quota inventory.")
            batch = batch or []
            count = len(items) + len(batch)
            more = result["hasMore"]
            if (len(batch) > 100 or count > total or more != (count < total)
                    or (more and (not batch or result.get("nextOffset") != count))
                    or any(not isinstance(item, dict) for item in batch)):
                fail("CCF returned an incomplete or inconsistent quota inventory.")
            items.extend(batch)
            expected = total
            if not more:
                return items
        fail("CCF quota inventory exceeded the safe pagination limit.")

    projects = inventory("/api/v1/projects", {"Id": args["project_id"], "OrganizationId": args["organization_id"]})
    if (len(projects) != 1 or type(projects[0].get("id")) is not int
            or projects[0]["id"] != args["project_id"]
            or type(projects[0].get("organizationId")) is not int
            or projects[0]["organizationId"] != args["organization_id"]
            or type(projects[0].get("quotaId")) is not int
            or not 0 < projects[0]["quotaId"] <= 2147483647):
        fail("Could not uniquely resolve the project's quota ID in the selected organization.")
    quota_id = projects[0]["quotaId"]

    def read_quota():
        records = inventory("/api/v1/projectquotas", {"Id": quota_id, "OrganizationId": args["organization_id"]})
        if (len(records) != 1 or type(records[0].get("projectId")) is not int
                or records[0]["projectId"] != args["project_id"]):
            fail("Expected one quota record for the selected project.")
        record = records[0]
        for field in FIELDS:
            value = record.get(field)
            if (type(value) not in (int, float) or (type(value) is float and not math.isfinite(value))
                    or value <= 0):
                fail("CCF returned missing, nonpositive or non-finite quota values.")
        if (type(record["serverCpu"]) is not int or type(record["vmCpu"]) is not int
                or any(record[field] != int(record[field]) or int(record[field]) % GIB
                       for field in ("serverRam", "serverDiskSize", "vmRam"))):
            fail("CCF quota values cannot be preserved exactly in whole GiB and CPU units.")
        return {field: record[field] for field in FIELDS}

    current = read_quota()
    target = dict(current)
    minimums = {
        "serverCpu": args["server_cpu"],
        "serverRam": args["server_ram_gib"] * GIB if args["server_ram_gib"] is not None else None,
        "serverDiskSize": args["server_disk_gib"] * GIB if args["server_disk_gib"] is not None else None,
        "vmCpu": args["vm_cpu"],
        "vmRam": args["vm_ram_gib"] * GIB if args["vm_ram_gib"] is not None else None,
        "vmVolumeSize": args["vm_volume_size_gib"],
    }
    for field, minimum in minimums.items():
        if minimum is not None:
            target[field] = max(current[field], minimum)
    if target == current:
        module.exit_json(changed=False, quota_id=quota_id, quota=current)
    if (not 2 <= target["serverCpu"] <= 1000000
            or not 2 * GIB <= target["serverRam"] <= MAX_GIB * GIB
            or not 30 * GIB <= target["serverDiskSize"] <= MAX_GIB * GIB
            or not 1 <= target["vmCpu"] <= 1000000
            or not GIB <= target["vmRam"] <= MAX_GIB * GIB
            or not 1 <= target["vmVolumeSize"] <= MAX_GIB):
        fail("Existing or requested quotas are outside the API update limits; cannot preserve them.")
    write_attempted = True
    request("POST", "/api/v1/projectquotas/update", dict(target, quotaId=quota_id))
    for attempt in range(5):
        updated = read_quota()
        if all(updated[field] >= target[field] if minimum is not None else updated[field] == current[field]
               for field, minimum in minimums.items()):
            module.exit_json(changed=True, quota_id=quota_id, quota=updated)
        if attempt < 4:
            time.sleep(2)
    fail("CCF accepted the quota update, but quota minimums or preservation could not be verified.")


if __name__ == "__main__":
    main()
