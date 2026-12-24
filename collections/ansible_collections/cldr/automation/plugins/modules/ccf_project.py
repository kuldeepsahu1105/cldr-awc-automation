#!/usr/bin/python
"""List and reconcile CCF projects."""

DOCUMENTATION = r"""
---
module: ccf_project
short_description: List or reconcile CCF projects
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Lists accessible projects or creates and manages a project in an organization.
  - Existing projects are reused only when their cloud credential association and access profile match.
  - Only monitoring is updated on existing projects; other settings are not reconciled.
  - Explicit version and profile settings are sent on creation, checked against project details, and never changed on reuse.
  - DNS and certificate trust enablement cannot be verified from the documented project details;
    they are sent only on creation and a warning is emitted when specified.
  - DNS and certificate profiles are not required to use the cloud credential's provider.
  - This module does not provision servers or commit deployments and does not guarantee network isolation.
  - Deletion requires the exact project ID, name and organization, and an empty Ready project.
  - Deletion requests are non-forced and may complete asynchronously.
  - Check mode is not supported.
options:
  api_url:
    type: str
    required: true
    description: HTTPS URL of the CCF API.
  action:
    type: str
    choices: [ensure, inspect, list, delete]
    default: ensure
    description: Reconcile, inspect, delete, or list accessible projects. Inspect never creates or updates a project.
  organization_id:
    type: int
    description: Organization containing the project; required for C(action=ensure) and C(action=delete).
  name:
    type: str
    description: Exact project name; required for C(action=ensure) and C(action=delete).
  project_id:
    type: int
    description: Exact project ID; required for C(action=delete).
  cloud_credential_name:
    type: str
    description: Exact existing cloud credential name. Supply this or C(cloud_credential_id).
  cloud_credential_id:
    type: int
    description:
      - Existing cloud credential ID in the selected organization. Supply this or C(cloud_credential_name).
      - When both are supplied, they must uniquely identify the same credential.
  access_profile_name:
    type: str
    description: Existing access profile name. Supply this or C(access_profile_id).
  access_profile_id:
    type: int
    description:
      - Existing access profile ID in the selected organization. Supply this or C(access_profile_name).
      - When both are supplied, they must uniquely identify the same profile.
  monitoring:
    type: bool
    description: Desired monitoring state. Omit to preserve an existing project's state.
  kubernetes_version:
    type: str
    description: Kubernetes version for creation; server default when omitted. Not updated on reuse.
  kubernetes_profile_id:
    type: int
    description: Kubernetes profile ID for creation; not updated on reuse.
  alerting_profile_id:
    type: int
    description: Alerting profile ID for creation; not updated on reuse.
  dns_credential_id:
    type: int
    description: DNS credential ID for creation; not updated on reuse.
  certificate_profile_id:
    type: int
    description: Certificate profile ID for creation; not updated on reuse.
  dns_enabled:
    type: bool
    description: External DNS creation setting; not updated or verifiable on reuse.
  cert_trust_enabled:
    type: bool
    description: Certificate trust creation setting; not updated or verifiable on reuse.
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
- name: Create or manage a project
  cldr.automation.ccf_project:
    api_url: https://ccf.example.com
    organization_id: 7
    name: team-awc
    cloud_credential_name: datacenter
    access_profile_name: team-ssh
    monitoring: true
    token: "{{ ccf_token }}"

- name: List accessible projects
  cldr.automation.ccf_project:
    api_url: https://ccf.example.com
    action: list
    token: "{{ ccf_token }}"
  register: projects

- name: Request deletion of an empty project
  cldr.automation.ccf_project:
    api_url: https://ccf.example.com
    action: delete
    organization_id: 7
    project_id: 42
    name: team-awc
    token: "{{ ccf_token }}"
"""

RETURN = r"""
project:
  description: Reconciled project summary.
  returned: When action is ensure.
  type: dict
projects:
  description: Accessible project summaries, including ID, name, organization and monitoring state.
  returned: When action is list.
  type: list
  elements: dict
cloud_credential_id:
  description: ID of the selected cloud credential.
  returned: When action is ensure.
  type: int
deletion_requested:
  description: Whether CCF accepted a non-forced deletion request; completion may be asynchronous.
  returned: When action is delete.
  type: bool
"""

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
            "action": {"type": "str", "choices": ["ensure", "inspect", "list", "delete"], "default": "ensure"},
            "organization_id": {"type": "int"},
            "name": {"type": "str"},
            "project_id": {"type": "int"},
            "cloud_credential_name": {"type": "str"},
            "cloud_credential_id": {"type": "int"},
            "access_profile_name": {"type": "str"},
            "access_profile_id": {"type": "int"},
            "monitoring": {"type": "bool"},
            "kubernetes_version": {"type": "str"},
            "kubernetes_profile_id": {"type": "int"},
            "alerting_profile_id": {"type": "int"},
            "dns_credential_id": {"type": "int"},
            "certificate_profile_id": {"type": "int"},
            "dns_enabled": {"type": "bool"},
            "cert_trust_enabled": {"type": "bool"},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "token": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_if=[("action", "ensure", ["organization_id", "name"]),
                     ("action", "inspect", ["organization_id", "name"]),
                     ("action", "delete", ["organization_id", "name", "project_id"])],
        required_together=[["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=False,
    )
    args = module.params
    parsed = urlsplit(args["api_url"])
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        module.fail_json(msg="Provide an HTTPS CCF API URL without a path.")
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.")
    if args["action"] in ("ensure", "inspect", "delete"):
        if (args["organization_id"] <= 0 or not args["name"]
                or not 3 <= len(args["name"]) <= 30
                or not re.fullmatch(r"[a-z](?!.*--)[a-z0-9-]*[a-z0-9]", args["name"])):
            module.fail_json(msg="Provide a valid project name and organization.")
    if args["action"] == "delete":
        if args["project_id"] is None or not 1 <= args["project_id"] <= 2147483647:
            module.fail_json(msg="Provide a positive int32 project ID for deletion.")
    if args["action"] in ("ensure", "inspect"):
        if ((args["cloud_credential_name"] is None and args["cloud_credential_id"] is None)
                or args["cloud_credential_name"] == ""):
            module.fail_json(msg="Provide a cloud credential name or ID.")
        if ((args["access_profile_name"] is None and args["access_profile_id"] is None)
                or args["access_profile_name"] == ""):
            module.fail_json(msg="Provide an access profile name or ID.")
        if args["kubernetes_version"] is not None and (
                not args["kubernetes_version"] or args["kubernetes_version"] != args["kubernetes_version"].strip()):
            module.fail_json(msg="Kubernetes version must be nonempty and have no surrounding whitespace.")
        for field in ("cloud_credential_id", "access_profile_id", "kubernetes_profile_id",
                      "alerting_profile_id", "dns_credential_id", "certificate_profile_id"):
            if args[field] is not None and not 1 <= args[field] <= 2147483647:
                module.fail_json(msg=f"{field} must be a positive int32 ID.")

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " The project may have changed; inspect CCF before retrying."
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
            fail(f"CCF project request failed (HTTP status {error.code}).")
        except (URLError, OSError, ValueError):
            fail("CCF project request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid project response.")
        if not content and method != "GET":
            return {}
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid project data.")
        if method != "GET" and (not isinstance(result, dict) or result.get("isError", False) is not False):
            fail("CCF rejected the project change.")
        return result

    def pages(path, query, required):
        items, seen, expected = [], set(), None
        for _ in range(100):
            params = dict(query, Limit=100, Offset=len(items))
            result = request("GET", path + "?" + urlencode(params))
            if not isinstance(result, dict):
                fail("CCF returned an invalid inventory.")
            batch, total = result.get("data"), result.get("totalCount")
            if ("data" not in result or not isinstance(batch, (list, type(None))) or type(total) is not int or total < 0
                    or (expected is not None and total != expected)
                    or type(result.get("offset")) is not int or result["offset"] != len(items)
                    or type(result.get("hasMore")) is not bool):
                fail("CCF returned an incomplete or inconsistent inventory.")
            batch = batch or []
            count = len(items) + len(batch)
            more = result["hasMore"]
            if (len(batch) > 100 or count > total or more != (count < total)
                    or (more and (not batch or result.get("nextOffset") != count))):
                fail("CCF returned an incomplete or inconsistent inventory.")
            for item in batch:
                if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                        or any(field not in item for field in required)
                        or not isinstance(item.get("name"), str)
                        or type(item.get("organizationId")) is not int
                        or item["id"] in seen):
                    fail("CCF returned invalid or duplicate inventory data.")
                seen.add(item["id"])
                items.append(item)
            expected = total
            if not more:
                return items
        fail("CCF inventory exceeded the safe pagination limit.")

    def projects():
        return pages("/api/v1/projects", {}, ("name", "organizationId"))

    def summary(item):
        return {"id": item["id"], "name": item["name"], "organization_id": item["organizationId"],
                "status": item.get("status", "not reported"), "health": item.get("health", "not reported"),
                "monitoring_enabled": item.get("isMonitoringEnabled")}

    inventory = projects()
    if args["action"] == "list":
        module.exit_json(changed=False, projects=[summary(item) for item in inventory])

    org, name = args["organization_id"], args["name"]
    if args["action"] == "delete":
        by_id = [item for item in inventory if item["id"] == args["project_id"]]
        by_name = [item for item in inventory if item["organizationId"] == org and item["name"] == name]
        if not by_id and not by_name:
            module.exit_json(changed=False, deletion_requested=False)
        if (len(by_id) != 1 or len(by_name) != 1 or by_id[0]["id"] != by_name[0]["id"]
                or by_id[0]["organizationId"] != org or by_id[0]["name"] != name):
            fail("Project ID, name and organization do not uniquely identify the same project.")
        response = request("GET", f"/api/v1/servers/{args['project_id']}")
        details = response.get("project") if isinstance(response, dict) else None
        servers = response.get("data") if isinstance(response, dict) else None
        if (not isinstance(details, dict) or details.get("id") != args["project_id"]
                or details.get("organizationId") != org or details.get("name") != name
                or not isinstance(servers, list)):
            fail("CCF returned invalid project details; deletion cannot be verified safe.")
        if servers:
            fail("Project must have no servers before deletion.")
        if not isinstance(details.get("status"), str) or details["status"].lower() != "ready":
            fail("Project must be Ready before deletion.")
        write_attempted = True
        request("POST", "/api/v1/projects/delete", {"projectId": args["project_id"], "isForceDelete": False})
        module.exit_json(changed=True, deletion_requested=True)

    credentials = request("GET", "/api/v1/cloudcredentials?" + urlencode({"OrganizationId": org}))
    if (not isinstance(credentials, list) or any(
            not isinstance(item, dict) or not all(field in item for field in ("id", "fullName", "organizationId"))
            for item in credentials)):
        fail("CCF returned an invalid cloud credential inventory.")
    scoped_credentials = [item for item in credentials if type(item["organizationId"]) is int
                          and item["organizationId"] == org]
    credential = None
    if args["cloud_credential_name"] is not None:
        matches = [item for item in scoped_credentials if item["fullName"] == args["cloud_credential_name"]]
        if len(matches) != 1 or type(matches[0]["id"]) is not int or matches[0]["id"] <= 0:
            fail("Cloud credential name must match exactly one credential in the selected organization.")
        credential = matches[0]
    if args["cloud_credential_id"] is not None:
        matches = [item for item in scoped_credentials if type(item["id"]) is int
                   and item["id"] == args["cloud_credential_id"]]
        if len(matches) != 1:
            fail("Cloud credential ID must match exactly one credential in the selected organization.")
        if credential is not None and credential["id"] != matches[0]["id"]:
            fail("Cloud credential name and ID do not match in the selected organization.")
        credential = matches[0]
    matches = [item for item in inventory if item["organizationId"] == org and item["name"] == name]
    if len(matches) > 1:
        fail("Multiple projects have the requested name in the selected organization.")
    if args["action"] == "inspect" and not matches:
        fail("The requested project does not exist in the selected organization.")
    changed = False
    options = {
        "kubernetes_version": ("kubernetesVersion", "kubernetesVersion"),
        "kubernetes_profile_id": ("kubernetesProfileId", "kubernetesProfileId"),
        "alerting_profile_id": ("alertingProfileId", "alertingProfileId"),
        "dns_credential_id": ("dnsCredentialId", "dnsCredentialId"),
        "certificate_profile_id": ("certificateProfileId", "ctProfileId"),
    }
    enablement = {"dns_enabled": "isDnsEnabled", "cert_trust_enabled": "isCertTrustEnabled"}
    profile = None
    if not matches or args["access_profile_id"] is not None:
        profiles = pages("/api/v1/accessprofiles", {"OrganizationId": org}, ("name", "organizationId"))
        profiles = [item for item in profiles if item["organizationId"] == org]
        if args["access_profile_name"] is not None:
            selected = [item for item in profiles if item["name"] == args["access_profile_name"]]
            if len(selected) != 1:
                fail("Access profile name must match exactly one profile in the selected organization.")
            profile = selected[0]
        if args["access_profile_id"] is not None:
            selected = [item for item in profiles if item["id"] == args["access_profile_id"]]
            if len(selected) != 1:
                fail("Access profile ID must match exactly one profile in the selected organization.")
            if profile is not None and profile["id"] != selected[0]["id"]:
                fail("Access profile name and ID do not match in the selected organization.")
            profile = selected[0]

    if matches:
        project = matches[0]
        associations = credential.get("projects")
        if (not isinstance(associations, list)
                or sum(isinstance(item, dict) and item.get("id") == project["id"] for item in associations) != 1):
            fail("Existing project is not associated with the selected cloud credential, or its association cannot be verified.")
    else:
        if profile.get("isLocked") is not False:
            fail("Select one unlocked access profile in the selected organization.")
        body = {"name": name, "cloudCredentialId": credential["id"], "accessProfileId": profile["id"],
                "isMonitoringEnabled": args["monitoring"] if args["monitoring"] is not None else True}
        body.update({api: args[field] for field, (api, _) in options.items() if args[field] is not None})
        body.update({api: args[field] for field, api in enablement.items() if args[field] is not None})
        write_attempted = True
        response = request("POST", "/api/v1/projects", body)
        if response.get("isError") is not False or not str(response.get("id", "")).isdigit() or int(response["id"]) <= 0:
            fail("Project creation returned an invalid response.")
        created_id = int(response["id"])
        created = [item for item in projects() if item["name"] == name and item["organizationId"] == org]
        if len(created) != 1 or created[0]["id"] != created_id:
            fail("CCF accepted the project creation, but it could not be verified.")
        project = created[0]
        changed = True

    if not changed or any(args[field] is not None for field in options):
        response = request("GET", f"/api/v1/servers/{project['id']}")
        details = response.get("project") if isinstance(response, dict) else None
        if (not isinstance(details, dict) or details.get("id") != project["id"]
                or details.get("organizationId") != org or details.get("name") != name):
            fail("CCF returned invalid project details; project settings cannot be verified.")
        if (args["access_profile_name"] is not None
                and details.get("accessProfileName") != args["access_profile_name"]):
            fail("Project access profile does not match the requested profile or cannot be verified.")
        if args["access_profile_id"] is not None and (
                type(details.get("accessProfileId")) is not int
                or details["accessProfileId"] != args["access_profile_id"]):
            fail("Project access profile ID does not match the requested profile or cannot be verified.")
        for field, (_, detail) in options.items():
            if args[field] is not None and (type(details.get(detail)) is not type(args[field])
                                            or details[detail] != args[field]):
                fail(f"Project {field} does not match the requested creation setting or cannot be verified.")
    if any(args[field] is not None for field in enablement):
        module.warn("DNS and certificate trust enablement are creation-only and cannot be verified from project details.")
    if args["monitoring"] is not None:
        current = project.get("isMonitoringEnabled")
        if type(current) is not bool:
            fail("CCF did not return a valid project monitoring state.")
        if current != args["monitoring"]:
            if args["action"] == "inspect":
                fail("Project monitoring does not match the requested setting.")
            write_attempted = True
            operation = "enable-monitoring" if args["monitoring"] else "disable-monitoring"
            request("POST", "/api/v1/project-deployment/" + operation, {"projectId": project["id"]})
            changed = True
            for attempt in range(5):
                updated = [item for item in projects() if item["id"] == project["id"]
                           and item["organizationId"] == org and item["name"] == name]
                if len(updated) == 1 and updated[0].get("isMonitoringEnabled") is args["monitoring"]:
                    project = updated[0]
                    break
                if attempt < 4:
                    time.sleep(2)
            else:
                fail("CCF accepted the monitoring update, but it could not be verified.")
    module.exit_json(changed=changed, project=summary(project), cloud_credential_id=credential["id"])


if __name__ == "__main__":
    main()
