#!/usr/bin/python
"""List and reconcile CCF catalogs."""

DOCUMENTATION = r"""
---
module: ccf_catalog
short_description: List or reconcile catalogs in a CCF organization
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Uses the CCF REST API to list, create, or update catalog metadata.
  - A missing description leaves an existing description unchanged.
  - Check mode is not supported.
options:
  api_url:
    type: str
    required: true
    description: HTTPS URL of the CCF API.
  organization_id:
    type: int
    required: true
    description: Organization containing the catalogs.
  action:
    type: str
    choices: [ensure, list]
    default: ensure
    description: Reconcile one catalog or list catalogs.
  name:
    type: str
    description: Catalog name for reconciliation.
  description:
    type: str
    description: Desired description, or omit to preserve an existing description.
  access_key:
    type: str
    description: CCF robot access key.
  secret_key:
    type: str
    description: CCF robot secret key.
  token:
    type: str
    description: CCF user authentication token. Mutually exclusive with robot credentials.
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
"""

EXAMPLES = r"""
- name: Create or update a CCF catalog
  cldr.automation.ccf_catalog:
    api_url: https://ccf.example.com
    organization_id: 7
    name: example-catalog
    description: Example application catalog
    access_key: "{{ lookup('ansible.builtin.env', 'CCF_ACCESS_KEY') }}"
    secret_key: "{{ lookup('ansible.builtin.env', 'CCF_SECRET_KEY') }}"

- name: List CCF catalogs
  cldr.automation.ccf_catalog:
    api_url: https://ccf.example.com
    organization_id: 7
    action: list
    token: "{{ ccf_token }}"
  register: catalogs
"""

RETURN = r"""
catalog_id:
  description: ID of the reconciled catalog.
  returned: When action is ensure.
  type: int
  sample: 19
name:
  description: Name of the reconciled catalog.
  returned: When action is ensure.
  type: str
  sample: example-catalog
catalogs:
  description: Catalogs in the selected organization.
  returned: When action is list.
  type: list
  elements: dict
  contains:
    id:
      description: Catalog ID.
      type: int
      sample: 19
    name:
      description: Catalog name.
      type: str
      sample: example-catalog
    description:
      description: Catalog description, if set.
      type: str
    locked:
      description: Whether the catalog is locked.
      type: bool
"""

import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "action": {"type": "str", "choices": ["ensure", "list"], "default": "ensure"},
            "name": {"type": "str"},
            "description": {"type": "str"},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "token": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_if=[("action", "ensure", ["name"])],
        required_together=[["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=False,
    )
    args = module.params
    parsed = urlsplit(args["api_url"])
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or args["organization_id"] <= 0):
        module.fail_json(msg="CCF catalog management requires an HTTPS API URL and a valid organization ID.")
    token = args["token"] or ""
    access_key = args["access_key"] or ""
    secret_key = args["secret_key"] or ""
    if not ((token and not access_key and not secret_key) or (not token and access_key and secret_key)):
        module.fail_json(msg="Provide one complete CCF authentication method.")

    name = args["name"]
    description = args["description"]
    if args["action"] == "ensure":
        if not name or not 3 <= len(name) <= 30 or not re.fullmatch(r"[a-zA-Z](?!.*--)[a-zA-Z0-9-]*[a-zA-Z0-9]", name):
            module.fail_json(msg="Provide a valid CCF catalog name.")
        if description is not None and not 3 <= len(description) <= 1000:
            module.fail_json(msg="The catalog description must be 3-1000 characters.")

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " The catalog may have changed; inspect CCF before retrying."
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
                args["api_url"].rstrip("/") + path,
                data=data, headers=headers, method=method, timeout=20,
                validate_certs=True, ca_path=args["ca_path"],
                url_username=access_key or None, url_password=secret_key or None,
                force_basic_auth=bool(access_key), follow_redirects="none",
                unredirected_headers=["Authorization"], use_netrc=False,
            )
            with response:
                status = response.getcode()
                content = response.read(8 * 1024 * 1024 + 1)
        except HTTPError as error:
            fail(f"CCF catalog request failed (HTTP {error.code}).")
        except (URLError, OSError, ValueError):
            fail("CCF catalog request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid catalog response.")
        if not content and method != "GET":
            return {}
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid catalog data.")
        if not isinstance(result, dict):
            fail("CCF returned invalid catalog data.")
        if method != "GET" and result.get("isError", False) is not False:
            fail("CCF rejected the catalog change.")
        return result

    def catalogs():
        collected = []
        expected = None
        seen_ids = set()
        for _ in range(100):
            query = urlencode({"OrganizationId": args["organization_id"], "Offset": len(collected), "Limit": 100})
            result = request("GET", "/api/v1/catalog?" + query)
            total = result.get("totalCount")
            batch = result.get("data")
            if (not isinstance(total, int) or isinstance(total, bool) or total < 0
                    or (expected is not None and total != expected)
                    or not isinstance(batch, (list, type(None)))):
                fail("CCF returned incomplete or inconsistent catalog data.")
            batch = batch or []
            if (len(batch) > 100 or len(collected) + len(batch) > total
                    or (not batch and len(collected) < total)):
                fail("CCF returned incomplete or inconsistent catalog data.")
            for item in batch:
                if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                        or type(item.get("organizationId")) is not int
                        or item.get("name") is not None and not isinstance(item["name"], str)
                        or "name" not in item or type(item.get("isLocked")) is not bool
                        or item.get("description") is not None and not isinstance(item["description"], str)
                        or item["id"] in seen_ids):
                    fail("CCF returned invalid or duplicate catalog metadata.")
                seen_ids.add(item["id"])
                collected.append(item)
            expected = total
            if len(collected) == total:
                return [item for item in collected if item["organizationId"] == args["organization_id"]]
        fail("CCF returned too many catalogs to verify safely.")

    available = catalogs()
    if args["action"] == "list":
        module.exit_json(changed=False, catalogs=[
            {"id": item["id"], "name": item["name"], "description": item.get("description"),
             "locked": item["isLocked"]} for item in available
        ])

    matches = [item for item in available if item["name"] == name]
    if len(matches) > 1:
        module.fail_json(msg="Multiple CCF catalogs have the requested name.")
    existing = matches[0] if matches else None
    if existing and (description is None or (existing.get("description") or "") == description):
        module.exit_json(changed=False, catalog_id=existing["id"], name=name)
    if existing and existing["isLocked"]:
        module.fail_json(msg="The selected CCF catalog is locked and cannot be updated.")

    body = {"name": name, "description": description}
    write_attempted = True
    if existing:
        body["id"] = existing["id"]
        request("PUT", "/api/v1/catalog/edit", body)
    else:
        body["organizationId"] = args["organization_id"]
        request("POST", "/api/v1/catalog/create", body)
    verified = [item for item in catalogs() if item["name"] == name]
    if (len(verified) != 1 or (existing and verified[0]["id"] != existing["id"])
            or (description is not None and verified[0].get("description") != description)):
        fail("CCF accepted the catalog change, but it could not be verified.")
    module.exit_json(changed=True, catalog_id=verified[0]["id"], name=name)


if __name__ == "__main__":
    main()
