#!/usr/bin/python
"""List and import CCF application repositories."""

DOCUMENTATION = r"""
---
module: ccf_repository
short_description: List or import CCF application repositories
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Lists repositories available to an organization or imports an OCI or Helm repository.
  - Reuses an existing bound repository with the same URL.
  - Repository credentials are used only during import. CCF does not return their
    values, so this module cannot verify or reconcile existing credentials.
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
  action:
    type: str
    choices: [ensure, list]
    default: ensure
    description: Import or reuse a repository, or list available repositories.
  name:
    type: str
    description: Repository name used for a new import. Required for C(action=ensure).
  url:
    type: str
    description: Repository URL. Required for C(action=ensure).
  username:
    type: str
    description: Registry username used only when importing a new repository.
  password:
    type: str
    description: Registry password used only when importing a new repository.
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
- name: Import or reuse an OCI repository
  cldr.automation.ccf_repository:
    api_url: https://ccf.example.com
    organization_id: 7
    name: awc-charts
    url: oci://registry.example.com/charts
    username: "{{ registry_user }}"
    password: "{{ registry_password }}"
    token: "{{ ccf_token }}"

- name: List available repositories
  cldr.automation.ccf_repository:
    api_url: https://ccf.example.com
    organization_id: 7
    action: list
    token: "{{ ccf_token }}"
  register: repositories
"""

RETURN = r"""
repository:
  description: Imported or reused repository summary.
  returned: When action is ensure.
  type: dict
repositories:
  description: Repository summaries available to the organization.
  returned: When action is list.
  type: list
  elements: dict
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
            "url": {"type": "str"},
            "username": {"type": "str", "no_log": True},
            "password": {"type": "str", "no_log": True},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "token": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_if=[("action", "ensure", ["name", "url"])],
        required_together=[["username", "password"], ["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=False,
    )
    args = module.params
    api = urlsplit(args["api_url"])
    if (api.scheme != "https" or not api.hostname or api.username or api.password
            or api.path not in ("", "/") or api.query or api.fragment or args["organization_id"] <= 0):
        module.fail_json(msg="Provide an HTTPS CCF API URL and a valid organization ID.")
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.")
    username, password = args["username"] or "", args["password"] or ""
    if bool(username) != bool(password):
        module.fail_json(msg="Provide both repository username and password, or neither.")
    if args["action"] == "ensure":
        name, url = args["name"], args["url"]
        repo_url = urlsplit(url)
        if (not 3 <= len(name) <= 200 or not re.fullmatch(r"[a-z][a-z0-9-]*", name)
                or repo_url.scheme not in ("https", "oci") or not repo_url.hostname
                or repo_url.username or repo_url.password or repo_url.query or repo_url.fragment
                or any(c.isspace() for c in url)):
            module.fail_json(msg="Provide a valid repository name and HTTPS or OCI URL without embedded credentials.")
        if username and (not 3 <= len(username) <= 300 or not 5 <= len(password) <= 2500):
            module.fail_json(msg="Repository username or password has an invalid length.")

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " The repository may have changed; inspect CCF before retrying."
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
            fail(f"CCF repository request failed (HTTP status {error.code}).")
        except (URLError, OSError, ValueError):
            fail("CCF repository request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid repository response.")
        if not content and method != "GET":
            return {}
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid repository data.")
        if not isinstance(result, dict):
            fail("CCF returned invalid repository data.")
        if method != "GET" and result.get("isError", False) is not False:
            fail("CCF rejected the repository import.")
        return result

    def repositories():
        items, seen, expected = [], set(), None
        for _ in range(100):
            query = urlencode({"OrganizationId": args["organization_id"], "Offset": len(items), "Limit": 100})
            result = request("GET", "/api/v1/repository/available?" + query)
            batch, total = result.get("data"), result.get("totalCount")
            if ("data" not in result or not isinstance(batch, (list, type(None)))
                    or type(total) is not int or total < 0
                    or (expected is not None and total != expected)):
                fail("CCF returned an incomplete or inconsistent repository inventory.")
            batch = batch or []
            if len(batch) > 100 or len(items) + len(batch) > total or (not batch and len(items) < total):
                fail("CCF returned an incomplete or inconsistent repository inventory.")
            for item in batch:
                if (not isinstance(item, dict) or type(item.get("appRepoId")) is not int
                        or item["appRepoId"] <= 0 or item["appRepoId"] in seen
                        or not isinstance(item.get("name"), str) or not isinstance(item.get("url"), str)
                        or type(item.get("isBound")) is not bool):
                    fail("CCF returned invalid or duplicate repository metadata.")
                seen.add(item["appRepoId"])
                items.append(item)
            expected = total
            if len(items) == total:
                return items
        fail("CCF repository inventory exceeded the safe pagination limit.")

    def summary(item):
        return {"id": item["appRepoId"], "name": item["name"], "url": item["url"],
                "bound": item["isBound"]}

    available = repositories()
    if args["action"] == "list":
        module.exit_json(changed=False, repositories=[summary(item) for item in available])
    matches = [item for item in available if item["url"] == args["url"] and item["isBound"]]
    if len(matches) > 1:
        fail("Multiple bound repositories have the requested URL.")
    if matches:
        module.exit_json(changed=False, repository=summary(matches[0]))
    if any(item["name"] == args["name"] or item["url"] == args["url"] for item in available):
        fail("Repository name or URL already exists but is not uniquely bound to this organization.")
    write_attempted = True
    request("POST", "/api/v1/repository/import", {
        "organizationId": args["organization_id"], "name": args["name"], "url": args["url"],
        "username": username or None, "password": password or None,
    })
    matches = [item for item in repositories() if item["url"] == args["url"] and item["isBound"]]
    if len(matches) != 1 or matches[0]["name"] != args["name"]:
        fail("CCF accepted the repository import, but it could not be verified.")
    module.exit_json(changed=True, repository=summary(matches[0]))


if __name__ == "__main__":
    main()
