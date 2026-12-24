#!/usr/bin/python
"""Install, reconcile, and uninstall applications in a CCF project."""

DOCUMENTATION = r"""
---
module: ccf_project_app
short_description: Manage applications in a CCF project
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Lists project applications, installs an application from the CCF catalog, or reuses a matching application.
  - Reconciles auto-sync when C(auto_sync) is supplied.
  - Uninstall requires an exact project app ID, name, namespace and catalog app ID.
  - Uninstall succeeds only after a complete inventory confirms the application is absent.
  - Uninstall polls for absence; an unfinished uninstall fails safely and must be inspected
    before retrying or continuing teardown.
  - Existing Helm values and timeout are not verified or reconciled.
  - Read requests are retried when transient failures occur. A write request is never retried automatically;
    if its outcome is uncertain, inspect CCF before retrying.
  - Check mode is not supported.
options:
  api_url:
    type: str
    required: true
    description: HTTPS CCF API URL.
  organization_id:
    type: int
    required: true
    description: CCF organization ID.
  project_id:
    type: int
    required: true
    description: CCF project ID.
  action:
    type: str
    choices: [ensure, list, uninstall]
    default: ensure
    description: Install or reconcile, list, or uninstall an application.
  project_app_id:
    type: int
    description: Exact installed project application ID; required for C(action=uninstall).
  name:
    type: str
    description: Application release name; required for C(action=ensure) and C(action=uninstall).
  namespace:
    type: str
    description: Kubernetes namespace; required for C(action=ensure) and C(action=uninstall).
  catalog_app_id:
    type: int
    description: Catalog application ID; required for C(action=ensure) and C(action=uninstall).
  auto_sync:
    type: bool
    description: Desired auto-sync state. Omit to preserve the state of an existing application.
  extra_values:
    type: str
    description: Optional Helm values as YAML; base64-encoded for the CCF install request.
  timeout:
    type: int
    description: Optional positive CCF install timeout, in seconds.
  uninstall_retries:
    type: int
    default: 5
    description: Number of post-uninstall inventory checks, between 1 and 1000.
  uninstall_delay:
    type: float
    description:
      - Delay in seconds between uninstall inventory checks, between 0 and 3600.
      - When omitted, uses the existing increasing delays of 0.2, 0.4, 0.6 seconds and so on.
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
- name: Install or reconcile a project application
  cldr.automation.ccf_project_app:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    catalog_app_id: 19
    name: anywhere-cloud
    namespace: awc-core
    auto_sync: true
    extra_values: "{{ lookup('ansible.builtin.file', 'awc-values.yml') }}"
    token: "{{ ccf_token }}"

- name: List project applications
  cldr.automation.ccf_project_app:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    action: list
    token: "{{ ccf_token }}"
  register: project_apps

- name: Uninstall an exact project application
  cldr.automation.ccf_project_app:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    project_app_id: 88
    catalog_app_id: 19
    name: anywhere-cloud
    namespace: awc-core
    action: uninstall
    token: "{{ ccf_token }}"
"""

RETURN = r"""
application:
  description: Installed or reconciled application summary.
  returned: When action is ensure.
  type: dict
applications:
  description: Applications in the selected project.
  returned: When action is list.
  type: list
  elements: dict
uninstalled:
  description: True when the exact application has been verified absent.
  returned: When action is uninstall and succeeds.
  type: bool
"""

import base64
import json
import re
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
            "action": {"type": "str", "choices": ["ensure", "list", "uninstall"], "default": "ensure"},
            "project_app_id": {"type": "int"},
            "name": {"type": "str"},
            "namespace": {"type": "str"},
            "catalog_app_id": {"type": "int"},
            "auto_sync": {"type": "bool"},
            "extra_values": {"type": "str", "no_log": True},
            "timeout": {"type": "int"},
            "uninstall_retries": {"type": "int", "default": 5},
            "uninstall_delay": {"type": "float"},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "token": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_if=[("action", "ensure", ["name", "namespace", "catalog_app_id"]),
                     ("action", "uninstall", ["project_app_id", "name", "namespace", "catalog_app_id"])],
        required_together=[["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=False,
    )
    args = module.params
    api = urlsplit(args["api_url"])
    if (api.scheme != "https" or not api.hostname or api.username or api.password
            or api.path not in ("", "/") or api.query or api.fragment
            or not 0 < args["organization_id"] <= 2147483647
            or not 0 < args["project_id"] <= 2147483647):
        module.fail_json(msg="Provide an HTTPS CCF URL and positive organization and project IDs.")
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.")
    if args["action"] in ("ensure", "uninstall"):
        name, namespace = args["name"], args["namespace"]
        if (not name or not 3 <= len(name) <= 63
                or not re.fullmatch(r"[a-z](?!.*--)[a-z0-9-]*[a-z0-9]", name)
                or not namespace or len(namespace) > 63
                or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", namespace)
                or not 0 < args["catalog_app_id"] <= 2147483647
                or (args["action"] == "uninstall"
                    and not 0 < args["project_app_id"] <= 2147483647)
                or (args["timeout"] is not None
                    and not 0 < args["timeout"] <= 2147483647)):
            module.fail_json(msg="Provide a valid application name, namespace, catalog application ID and timeout.")
    if args["action"] == "uninstall" and (
            not 1 <= args["uninstall_retries"] <= 1000
            or (args["uninstall_delay"] is not None and not 0 <= args["uninstall_delay"] <= 3600)):
        module.fail_json(msg="Uninstall retries must be 1..1000 and delay must be 0..3600 seconds.")

    write_state = None

    def fail(message):
        changed = write_state in ("uncertain", "accepted")
        if write_state == "uncertain":
            message += " The application may have changed; inspect CCF before retrying."
        elif write_state == "accepted":
            message += " CCF accepted the change; inspect the application before retrying."
        module.fail_json(msg=message, changed=changed)

    def request(method, path, body=None, expected_status=(200,)):
        nonlocal write_state
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        attempts = 3 if method == "GET" else 1
        for attempt in range(attempts):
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
                status, content = error.code, b""
                if method == "GET" and status in (429, 500, 502, 503, 504) and attempt + 1 < attempts:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                if method != "GET":
                    if status >= 500 or status == 408:
                        write_state = "uncertain"
                    else:
                        write_state = None
                fail(f"CCF project application request failed (HTTP status {status}).")
            except (URLError, OSError, ValueError):
                if method == "GET" and attempt + 1 < attempts:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                if method != "GET":
                    write_state = "uncertain"
                fail("CCF project application request failed; check connectivity and TLS.")

            if status not in expected_status or len(content) > 8 * 1024 * 1024:
                if method == "GET":
                    fail("CCF returned an invalid project application response.")
                if status >= 500 or status == 408 or status not in (200, 201, 204):
                    write_state = "uncertain"
                else:
                    write_state = None
                fail("CCF returned an invalid project application response.")
            if not content and method != "GET":
                result = {}
            else:
                try:
                    result = json.loads(content)
                except (ValueError, UnicodeError):
                    if method != "GET":
                        write_state = "uncertain"
                    fail("CCF returned invalid project application data.")
            if not isinstance(result, dict):
                if method != "GET":
                    write_state = "uncertain"
                fail("CCF returned invalid project application data.")
            if method != "GET" and result.get("isError", False) is not False:
                write_state = None
                fail("CCF rejected the project application change.")
            if method != "GET":
                write_state = "accepted"
            return result

    def applications():
        items, seen, expected = [], set(), None
        for _ in range(100):
            query = urlencode({
                "OrganizationId": args["organization_id"], "ProjectId": args["project_id"],
                "Offset": len(items), "Limit": 100,
            })
            result = request("GET", "/api/v1/projectapp/list?" + query)
            batch, total = result.get("data"), result.get("totalCount")
            if ("data" not in result or not isinstance(batch, (list, type(None)))
                    or type(total) is not int or total < 0
                    or (expected is not None and total != expected)
                    or type(result.get("offset")) is not int or result["offset"] != len(items)
                    or type(result.get("limit")) is not int or result["limit"] <= 0
                    or type(result.get("hasMore")) is not bool):
                fail("CCF returned an incomplete or inconsistent project application inventory.")
            batch = batch or []
            count = len(items) + len(batch)
            more = result["hasMore"]
            if (len(batch) > result["limit"] or count > total or more != (count < total)
                    or (more and (not batch or result.get("nextOffset") != count))):
                fail("CCF returned an incomplete or inconsistent project application inventory.")
            for item in batch:
                if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                        or item["id"] in seen or type(item.get("projectId")) is not int
                        or type(item.get("catalogAppId")) is not int or item["catalogAppId"] <= 0
                        or "name" not in item or "namespace" not in item
                        or item.get("name") is not None and not isinstance(item.get("name"), str)
                        or item.get("namespace") is not None and not isinstance(item.get("namespace"), str)
                        or type(item.get("autoSync")) is not bool
                        or not isinstance(item.get("status"), str)
                        or item.get("version") is not None and not isinstance(item.get("version"), str)):
                    fail("CCF returned invalid or duplicate project application metadata.")
                seen.add(item["id"])
                items.append(item)
            expected = total
            if not more:
                return [item for item in items if item["projectId"] == args["project_id"]]
        fail("CCF project application inventory exceeded the safe pagination limit.")

    def summary(item):
        return {
            "id": item["id"], "name": item["name"], "namespace": item["namespace"],
            "catalog_app_id": item["catalogAppId"], "auto_sync": item["autoSync"],
            "status": item["status"], "version": item.get("version"),
        }

    def select():
        matches = [item for item in applications() if item["name"] == args["name"]]
        if len(matches) > 1:
            fail("Multiple project applications have the requested name.")
        return matches[0] if matches else None

    def verify_after_write(predicate, message):
        for attempt in range(5):
            app = select()
            if app and predicate(app):
                return app
            if attempt < 4:
                time.sleep(0.2 * (attempt + 1))
        fail(message)

    if args["action"] == "list":
        module.exit_json(changed=False, applications=[summary(item) for item in applications()])

    if args["action"] == "uninstall":
        def exact_target():
            inventory = applications()
            matches = [item for item in inventory
                       if item["id"] == args["project_app_id"] or item["name"] == args["name"]]
            if not matches:
                return None
            if (len(matches) != 1 or matches[0]["id"] != args["project_app_id"]
                    or matches[0]["name"] != args["name"]
                    or matches[0]["namespace"] != args["namespace"]
                    or matches[0]["catalogAppId"] != args["catalog_app_id"]):
                fail("Project application identity does not match the exact uninstall target.")
            return matches[0]

        app = exact_target()
        if not app:
            module.exit_json(changed=False, uninstalled=True)

        if app["status"].strip().lower() != "uninstalling":
            write_state = "uncertain"
            result = request("POST", f"/api/v1/projectapp/uninstall/{app['id']}")
            if type(result.get("isJobSkipped")) is not bool:
                write_state = "uncertain"
                fail("CCF did not confirm the project application uninstall request.")

        for attempt in range(args["uninstall_retries"]):
            app = exact_target()
            if app is None:
                module.exit_json(changed=write_state == "accepted", uninstalled=True)
            if attempt + 1 < args["uninstall_retries"]:
                time.sleep(args["uninstall_delay"] if args["uninstall_delay"] is not None else 0.2 * (attempt + 1))
        fail("The project application is not yet verified absent after uninstall; inspect CCF before proceeding.")

    app = select()
    if app and (app["namespace"] != args["namespace"]
                or app["catalogAppId"] != args["catalog_app_id"]):
        fail("Existing application does not match the requested namespace and catalog application.")
    if app and app["status"] in ("Failure", "Cancelled"):
        fail("The existing project application is in a failed or cancelled state.")

    if not app:
        auto_sync = args["auto_sync"] if args["auto_sync"] is not None else False
        body = {
            "name": args["name"],
            "namespace": args["namespace"],
            "projectId": args["project_id"],
            "catalogAppId": args["catalog_app_id"],
            "autoSync": auto_sync,
            "extraValues": (base64.b64encode(args["extra_values"].encode("utf-8")).decode("ascii")
                            if args["extra_values"] is not None else None),
            "timeout": args["timeout"],
        }
        write_state = "uncertain"
        result = request("POST", "/api/v1/projectapp/install", body, expected_status=(201,))
        if type(result.get("isError")) is not bool or result["isError"] is not False:
            write_state = "uncertain"
            fail("CCF did not confirm the project application installation.")
        if type(result.get("status")) is not int:
            write_state = "uncertain"
            fail("CCF returned an invalid project application installation response.")
        write_state = "accepted"
        app = verify_after_write(
            lambda item: (item["namespace"] == args["namespace"]
                          and item["catalogAppId"] == args["catalog_app_id"]
                          and item["autoSync"] == auto_sync),
            "CCF accepted the installation, but the application could not be verified.",
        )
        module.exit_json(changed=True, application=summary(app))

    changed = False
    if args["auto_sync"] is not None and app["autoSync"] != args["auto_sync"]:
        desired = args["auto_sync"]
        write_state = "uncertain"
        request("POST", "/api/v1/projectapp/autosync", {
            "id": app["id"], "mode": "enable" if desired else "disable", "ttl": None,
        })
        app = verify_after_write(
            lambda item: (item["namespace"] == args["namespace"]
                          and item["catalogAppId"] == args["catalog_app_id"]
                          and item["autoSync"] == desired),
            "CCF accepted the auto-sync change, but it could not be verified.",
        )
        changed = True
    write_state = None
    module.exit_json(changed=changed, application=summary(app))


if __name__ == "__main__":
    main()
