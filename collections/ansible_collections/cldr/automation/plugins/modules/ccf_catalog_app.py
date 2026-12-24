#!/usr/bin/python
"""List and reconcile applications in a CCF catalog."""

DOCUMENTATION = r"""
---
module: ccf_catalog_app
short_description: List or reconcile applications in a CCF catalog
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Lists catalog applications or creates an application from a registered chart repository.
  - Reconciles the chart version when a version is supplied.
  - Does not install applications into projects or manage chart parameter overrides.
  - Check mode is not supported.
options:
  api_url:
    type: str
    required: true
    description: HTTPS URL of the CCF API.
  organization_id:
    type: int
    required: true
    description: CCF organization ID.
  catalog_id:
    type: int
    required: true
    description: Catalog containing the application.
  action:
    type: str
    choices: [ensure, list]
    default: ensure
    description: Reconcile an application or list applications.
  repository_name:
    type: str
    description: Name of the registered repository, required for C(action=ensure).
  repository_url:
    type: str
    description: Exact repository URL, required for C(action=ensure).
  package_name:
    type: str
    description: Chart name, required for C(action=ensure).
  version:
    type: str
    description: Chart version. Omit to use latest on creation and preserve an existing version.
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
- name: Add an AWC chart to a CCF catalog
  cldr.automation.ccf_catalog_app:
    api_url: https://ccf.example.com
    organization_id: 7
    catalog_id: 19
    repository_name: awc-charts
    repository_url: oci://registry.example.com/charts
    package_name: anywhere-cloud
    version: 1.2.3
    token: "{{ ccf_token }}"

- name: List catalog applications
  cldr.automation.ccf_catalog_app:
    api_url: https://ccf.example.com
    organization_id: 7
    catalog_id: 19
    action: list
    token: "{{ ccf_token }}"
  register: catalog_apps
"""

RETURN = r"""
application:
  description: Reconciled catalog application summary.
  returned: When action is ensure.
  type: dict
applications:
  description: Applications in the selected catalog.
  returned: When action is list.
  type: list
  elements: dict
"""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "catalog_id": {"type": "int", "required": True},
            "action": {"type": "str", "choices": ["ensure", "list"], "default": "ensure"},
            "repository_name": {"type": "str"},
            "repository_url": {"type": "str"},
            "package_name": {"type": "str"},
            "version": {"type": "str"},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "token": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_if=[("action", "ensure", ["repository_name", "repository_url", "package_name"])],
        required_together=[["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=False,
    )
    args = module.params
    api = urlsplit(args["api_url"])
    if (api.scheme != "https" or not api.hostname or api.username or api.password
            or api.path not in ("", "/") or api.query or api.fragment
            or args["organization_id"] <= 0 or args["catalog_id"] <= 0):
        module.fail_json(msg="Provide an HTTPS CCF API URL and valid organization and catalog IDs.")
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.")
    if args["action"] == "ensure":
        if not all(args[field] and args[field].strip() == args[field]
                   for field in ("repository_name", "repository_url", "package_name")):
            module.fail_json(msg="Provide a repository name, URL and chart name.")
        repository_url = urlsplit(args["repository_url"])
        if (repository_url.scheme not in ("https", "oci") or not repository_url.hostname
                or repository_url.username or repository_url.password or repository_url.query
                or repository_url.fragment or any(c.isspace() for c in args["repository_url"])):
            module.fail_json(msg="Provide an HTTPS or OCI repository URL without embedded credentials.")
        if args["version"] is not None and not args["version"].strip():
            module.fail_json(msg="Chart version must not be empty.")

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " The catalog application may have changed; inspect CCF before retrying."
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
                content = response.read(8 * 1024 * 1024 + 1)
        except HTTPError as error:
            fail(f"CCF catalog application request failed (HTTP status {error.code}).")
        except (URLError, OSError, ValueError):
            fail("CCF catalog application request failed; check connectivity and TLS.")
        if status not in ((200,) if method == "GET" else (200, 201, 204)) or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid catalog application response.")
        if not content and method != "GET":
            return {}
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid catalog application data.")
        if not isinstance(result, dict):
            fail("CCF returned invalid catalog application data.")
        if method != "GET" and result.get("isError", False) is not False:
            fail("CCF rejected the catalog application change.")
        return result

    def applications():
        items, seen, expected = [], set(), None
        for _ in range(100):
            query = urlencode({"OrganizationId": args["organization_id"], "CatalogId": args["catalog_id"],
                               "Offset": len(items), "Limit": 100})
            result = request("GET", "/api/v1/catalog-app/list?" + query)
            batch, total = result.get("data"), result.get("totalCount")
            if ("data" not in result or not isinstance(batch, (list, type(None)))
                    or type(total) is not int or total < 0
                    or (expected is not None and total != expected)):
                fail("CCF returned an incomplete or inconsistent catalog application inventory.")
            batch = batch or []
            if len(batch) > 100 or len(items) + len(batch) > total or (not batch and len(items) < total):
                fail("CCF returned an incomplete or inconsistent catalog application inventory.")
            for item in batch:
                if (not isinstance(item, dict) or type(item.get("catalogAppId")) is not int
                        or item["catalogAppId"] <= 0 or item["catalogAppId"] in seen
                        or type(item.get("catalogId")) is not int
                        or type(item.get("isLocked")) is not bool
                        or not isinstance(item.get("repository"), dict)
                        or item["repository"].get("url") is not None and not isinstance(item["repository"]["url"], str)
                        or item.get("name") is not None and not isinstance(item["name"], str)
                        or item.get("version") is not None and not isinstance(item["version"], str)):
                    fail("CCF returned invalid or duplicate catalog application metadata.")
                seen.add(item["catalogAppId"])
                items.append(item)
            expected = total
            if len(items) == total:
                return [item for item in items if item["catalogId"] == args["catalog_id"]]
        fail("CCF catalog application inventory exceeded the safe pagination limit.")

    def summary(item):
        return {"id": item["catalogAppId"], "name": item.get("name"), "version": item.get("version"),
                "repository_url": item["repository"].get("url"), "locked": item["isLocked"]}

    def find(items):
        return [item for item in items if item.get("name") == args["package_name"]
                and item["repository"].get("url") == args["repository_url"]]

    available = applications()
    if args["action"] == "list":
        module.exit_json(changed=False, applications=[summary(item) for item in available])
    matches = find(available)
    if len(matches) > 1:
        fail("Multiple catalog applications match the chart name and repository URL.")
    existing = matches[0] if matches else None
    desired = args["version"]
    if existing and (desired is None or existing.get("version") == desired):
        module.exit_json(changed=False, application=summary(existing))
    if existing and existing["isLocked"]:
        fail("The selected catalog application is locked.")
    write_attempted = True
    if existing:
        request("PUT", "/api/v1/catalog-app/edit/version",
                {"catalogAppId": existing["catalogAppId"], "version": desired})
    else:
        request("POST", "/api/v1/catalog-app/create", {
            "repoName": args["repository_name"], "packageName": args["package_name"],
            "catalogId": args["catalog_id"], "version": desired, "parameters": [],
        })
    matches = find(applications())
    if (len(matches) != 1 or (existing and matches[0]["catalogAppId"] != existing["catalogAppId"])
            or (desired is not None and matches[0].get("version") != desired)):
        fail("CCF accepted the catalog application change, but it could not be verified.")
    module.exit_json(changed=True, application=summary(matches[0]))


if __name__ == "__main__":
    main()
