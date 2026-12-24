#!/usr/bin/python
"""Commit a CCF project deployment and wait for its health."""

DOCUMENTATION = r"""
---
module: ccf_project_deployment
short_description: Deploy a CCF project and wait for health
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Commits a project when its configuration changed or it has not yet been deployed.
  - Waits for CCF to report the project Ready and Healthy.
  - After a commit from an already Ready project, requires an observed Updating state before accepting Ready.
  - A fast rollout whose Updating state is missed can therefore time out.
  - The caller is responsible for preserving pending changes across interrupted runs.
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
  project_name:
    type: str
    required: true
    description: Exact CCF project name.
  pending_changes:
    type: bool
    default: false
    description: Whether project server configuration has uncommitted changes.
  retries:
    type: int
    default: 60
    description: Maximum number of readiness checks.
  delay:
    type: int
    default: 30
    description: Seconds between readiness checks.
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
- name: Deploy configured project servers
  cldr.automation.ccf_project_deployment:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    project_name: team-awc
    pending_changes: "{{ servers.changed }}"
    token: "{{ ccf_token }}"
"""

RETURN = r"""
project:
  description: Project identity and last reported status and health.
  returned: on success
  type: dict
"""

import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "project_id": {"type": "int", "required": True},
            "project_name": {"type": "str", "required": True},
            "pending_changes": {"type": "bool", "default": False},
            "retries": {"type": "int", "default": 60},
            "delay": {"type": "int", "default": 30},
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
    api = urlsplit(args["api_url"])
    if (api.scheme != "https" or not api.hostname or api.username or api.password
            or api.path not in ("", "/") or api.query or api.fragment
            or args["project_id"] <= 0 or args["organization_id"] <= 0
            or not args["project_name"] or args["retries"] <= 0 or args["delay"] < 0):
        module.fail_json(msg="Provide an HTTPS CCF URL, project identity and valid polling settings.")
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.")

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " The deployment may have changed; inspect CCF before retrying."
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
            fail(f"CCF deployment request failed (HTTP status {error.code}).")
        except (URLError, OSError, ValueError):
            fail("CCF deployment request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid deployment response.")
        if not content and method != "GET":
            return {}
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid deployment data.")
        if not isinstance(result, dict):
            fail("CCF returned invalid deployment data.")
        if method != "GET" and result.get("isError", False) is not False:
            fail("CCF rejected the deployment request.")
        return result

    def project():
        result = request("GET", f"/api/v1/servers/{args['project_id']}")
        item = result.get("project")
        if (not isinstance(item, dict) or item.get("id") != args["project_id"]
                or item.get("organizationId") != args["organization_id"]
                or item.get("name") != args["project_name"]
                or not isinstance(item.get("status"), str) or not isinstance(item.get("health"), str)):
            fail("CCF did not return the exact project identity and deployment state.")
        return {"id": item["id"], "name": item["name"], "organization_id": item["organizationId"],
                "status": item["status"], "health": item["health"]}

    current = project()
    failed = {"Failure", "FailedUpgrade", "FailedToImport"}
    if current["status"] in failed:
        fail("CCF reports a failed project deployment.")
    if current["status"] == "Updating" and args["pending_changes"]:
        fail("The project is already updating; inspect pending server changes before committing.")
    if current["status"] not in ("Ready", "Updating", "Null"):
        fail("The project is in an unsupported or busy state; inspect it before deployment.")
    require_update = current["status"] == "Ready" and args["pending_changes"]
    observed_update = not require_update
    if current["status"] == "Null" or args["pending_changes"]:
        write_attempted = True
        request("POST", "/api/v1/project-deployment/commit", {"projectId": args["project_id"]})

    for attempt in range(args["retries"]):
        current = project()
        if current["status"] in failed:
            fail("CCF reports a failed project deployment.")
        if current["status"] == "Updating":
            observed_update = True
        if observed_update and current["status"] == "Ready" and current["health"] == "Healthy":
            module.exit_json(changed=write_attempted, project=current)
        if attempt + 1 < args["retries"]:
            time.sleep(args["delay"])
    if not observed_update:
        fail("CCF did not report an Updating state after commit; deployment completion cannot be verified.")
    fail("CCF project did not reach Ready and Healthy within the configured polling limit.")


if __name__ == "__main__":
    main()
