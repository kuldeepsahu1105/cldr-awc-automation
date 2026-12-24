#!/usr/bin/python
"""Safely bind missing CCF project flavors."""

DOCUMENTATION = r'''
---
module: ccf_project_flavors
short_description: Bind missing cloud flavors to a CCF project
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Validates the project and its cloud credential in the organization and binds only missing flavors.
  - Existing bindings are never removed. Complete, consistent API inventories are required.
  - A successful change is verified by rereading project bindings. Check mode performs no writes.
options:
  api_url:
    type: str
    required: true
    description: HTTPS CCF API origin.
  organization_id:
    type: int
    required: true
    description: CCF organization ID.
  project_id:
    type: int
    required: true
    description: CCF project ID.
  cloud_credential_id:
    type: int
    required: true
    description: ID of the cloud credential associated with the project.
  flavors:
    type: list
    elements: str
    required: true
    description: Exact cloud flavor names to ensure are bound. Duplicates are ignored.
  token:
    type: str
    description: CCF user token, mutually exclusive with robot credentials.
  access_key:
    type: str
    description: CCF robot access key.
  secret_key:
    type: str
    description: CCF robot secret key.
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
'''

EXAMPLES = r'''
- name: Ensure cluster flavors are bound
  cldr.automation.ccf_project_flavors:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    cloud_credential_id: 9
    flavors: [m5.large, m5.xlarge]
    token: "{{ ccf_token }}"
'''

RETURN = r'''
flavors:
  description: Requested distinct flavor names in input order.
  returned: success
  type: list
  elements: str
missing_flavors:
  description: Names missing before the operation; in check mode these would be bound.
  returned: success
  type: list
  elements: str
'''

import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "project_id": {"type": "int", "required": True},
            "cloud_credential_id": {"type": "int", "required": True},
            "flavors": {"type": "list", "elements": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_together=[["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=True,
    )
    args = module.params
    try:
        api = urlsplit(args["api_url"])
        valid_url = (api.scheme == "https" and api.hostname and api.port != 0
                     and not api.username and not api.password and api.path in ("", "/")
                     and not api.query and not api.fragment)
    except ValueError:
        valid_url = False
    if not valid_url or any(type(args[x]) is not int or not 0 < args[x] <= 2147483647
                            for x in ("organization_id", "project_id", "cloud_credential_id")):
        module.fail_json(msg="Provide an HTTPS CCF origin and positive int32 IDs.")
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.")
    if not args["flavors"] or any(not isinstance(x, str) or not x or x != x.strip()
                                  for x in args["flavors"]):
        module.fail_json(msg="Provide nonempty, exact flavor names without surrounding whitespace.")
    desired = list(dict.fromkeys(args["flavors"]))
    attempted = False

    def fail(message):
        if attempted:
            message += " The bindings may have changed; inspect CCF before retrying."
        module.fail_json(msg=message, changed=attempted)

    def request(method, path, body=None):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        try:
            response = open_url(args["api_url"].rstrip("/") + path, data=data, headers=headers,
                                method=method, timeout=20, validate_certs=True, ca_path=args["ca_path"],
                                url_username=key or None, url_password=secret or None,
                                force_basic_auth=bool(key), follow_redirects="none",
                                unredirected_headers=["Authorization"], use_netrc=False)
            with response:
                status = response.getcode()
                content = response.read(8 * 1024 * 1024 + 1)
        except HTTPError as error:
            fail("CCF flavor request failed (HTTP status %s)." % error.code)
        except (URLError, OSError, ValueError):
            fail("CCF flavor request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid flavor response.")
        if not content and method == "POST":
            return
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid flavor data.")
        if method == "POST" and (not isinstance(result, dict) or result.get("isError", False) is not False):
            fail("CCF rejected the flavor binding.")
        return result

    def pages(path, query, kind):
        items, seen, expected = [], set(), None
        for _ in range(100):
            offset = len(items)
            result = request("GET", path + "?" + urlencode(dict(query, Limit=100, Offset=offset)))
            if not isinstance(result, dict):
                fail("CCF returned an invalid %s inventory." % kind)
            batch, total = result.get("data"), result.get("totalCount")
            if ("data" not in result or not isinstance(batch, (list, type(None)))
                    or type(total) is not int or total < 0 or (expected is not None and total != expected)):
                fail("CCF returned an incomplete or inconsistent %s inventory." % kind)
            batch = batch or []
            count = offset + len(batch)
            if len(batch) > 100 or count > total or (count < total and not batch):
                fail("CCF returned an incomplete or inconsistent %s inventory." % kind)
            if kind != "available flavor":
                if (type(result.get("offset")) is not int or result["offset"] != offset
                        or type(result.get("hasMore")) is not bool
                        or result["hasMore"] != (count < total)
                        or (count < total and result.get("nextOffset") != count)):
                    fail("CCF returned an incomplete or inconsistent %s inventory." % kind)
            for item in batch:
                if not isinstance(item, dict):
                    fail("CCF returned invalid %s metadata." % kind)
                if kind == "project":
                    identity = item.get("id")
                    valid = (type(identity) is int and identity > 0
                             and type(item.get("organizationId")) is int)
                elif kind == "bound flavor":
                    identity = item.get("id")
                    valid = (type(identity) is int and identity > 0
                             and type(item.get("projectId")) is int
                             and item["projectId"] == args["project_id"]
                             and isinstance(item.get("name"), str) and bool(item["name"]))
                else:
                    identity = item.get("name")
                    valid = isinstance(identity, str) and bool(identity)
                if not valid or identity in seen:
                    fail("CCF returned invalid or duplicate %s metadata." % kind)
                seen.add(identity)
                items.append(item)
            expected = total
            if count == total:
                return items
        fail("CCF %s inventory exceeded the safe pagination limit." % kind)

    org, project, credential = (args[x] for x in ("organization_id", "project_id", "cloud_credential_id"))
    projects = pages("/api/v1/projects", {"OrganizationId": org}, "project")
    if sum(item["id"] == project and item["organizationId"] == org for item in projects) != 1:
        fail("Project was not uniquely found in the selected organization.")
    credentials = request("GET", "/api/v1/cloudcredentials?" + urlencode({"OrganizationId": org}))
    if not isinstance(credentials, list):
        fail("CCF returned an invalid cloud credential inventory.")
    matches, seen = [], set()
    for item in credentials:
        if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                or item["id"] in seen or type(item.get("organizationId")) is not int
                or not isinstance(item.get("projects"), list)):
            fail("CCF returned an unverifiable cloud credential inventory.")
        seen.add(item["id"])
        if any(not isinstance(p, dict) or type(p.get("id")) is not int or p["id"] <= 0
               for p in item["projects"]):
            fail("CCF returned an unverifiable cloud credential association.")
        if item["organizationId"] == org:
            matches.extend([item["id"] for p in item["projects"] if p["id"] == project])
    if matches != [credential]:
        fail("Project association with the selected cloud credential cannot be uniquely verified.")
    available = pages("/api/v1/cloudcredentials/flavors/%s" % credential, {}, "available flavor")
    available_names = {item["name"] for item in available}
    if any(name not in available_names for name in desired):
        fail("One or more requested flavors are unavailable for the selected cloud credential.")

    def bound_names():
        bound = pages("/api/v1/flavors/projects/list", {"OrganizationId": org, "ProjectId": project}, "bound flavor")
        names = [item["name"] for item in bound]
        if len(set(names)) != len(names):
            fail("CCF returned duplicate project flavor bindings.")
        return set(names)

    bound = bound_names()
    missing = [name for name in desired if name not in bound]
    if missing and not module.check_mode:
        attempted = True
        request("POST", "/api/v1/flavors/bind", {"projectId": project, "flavors": missing})
        for attempt in range(5):
            if set(desired).issubset(bound_names()):
                break
            if attempt < 4:
                time.sleep(2)
        else:
            fail("CCF accepted the flavor binding, but it could not be verified.")
    module.exit_json(changed=bool(missing), flavors=desired, missing_flavors=missing)


if __name__ == "__main__":
    main()
