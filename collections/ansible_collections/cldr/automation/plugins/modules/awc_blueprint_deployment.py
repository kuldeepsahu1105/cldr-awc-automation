#!/usr/bin/python
"""Create, reuse, and list AWC marketplace data-service deployments."""

DOCUMENTATION = r"""
---
module: awc_blueprint_deployment
short_description: Create, reuse, or list AWC marketplace data-service deployments
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Lists AWC v0 marketplace or v1 blueprint-deployment inventory.
  - Creates or reuses deployments through the selected AWC API.
  - Admin SSO creates and privately stores a target-scoped access key for reuse on this host.
  - An uncertain key creation blocks further automatic creation until local and AWC state are inspected.
options:
  api_url:
    type: str
    required: true
    description: HTTPS URL of the AWC console.
  token:
    type: str
    description: Existing AWC bearer token.
  admin_username:
    type: str
    description: AWC admin username for v0 SSO authentication.
  admin_password:
    type: str
    description: AWC admin password used when a target-scoped access key must be created.
  client_id:
    type: str
    description: Existing AWC access-key client ID.
  client_secret:
    type: str
    description: Existing AWC access-key secret.
  api_version:
    type: str
    choices: [v0, v1]
    default: v1
    description: Marketplace API generation to use.
  access_key_description:
    type: str
    default: Ansible automation key
    description:
      - Description recorded for credentials created during v0 SSO authentication.
      - Changes do not replace credentials already stored for the selected Console and admin identity.
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
  action:
    type: str
    default: ensure
    choices: [ensure, list]
    description: C(ensure) creates or reuses a deployment; C(list) inventories deployments.
  deployment:
    type: dict
    description: A deployment request body. For v0, omit appId when resolving by app name.
  deployment_file:
    type: path
    description: JSON v1 CreateBlueprintDeploymentRequest file.
  expected_blueprint_name:
    type: str
    description: Reject a v1 deployment whose catalog blueprint name differs.
  expected_blueprint_names:
    type: list
    elements: str
    description: Accepted live catalog names for a v1 deployment.
  expected_deployment_id:
    type: int
    description: Require reuse of this existing v1 deployment ID; never create a replacement.
  sizing_blueprint_id:
    type: int
    description:
      - Blueprint ID used to verify live tier metadata for explicitly requested automatic worker sizing.
      - Required when a worker count or disk_size is C(auto), or flavor is C(auto:family).
  return_request_fingerprint:
    type: bool
    default: false
    description:
      - Return a fingerprint of a successfully validated v1 request in check mode.
      - Treat the fingerprint as sensitive and avoid displaying it.
  expected_request_fingerprint:
    type: str
    description:
      - Reject v1 creation unless the complete resolved request matches this preflight fingerprint.
      - An empty value rejects creation, including when a previously existing deployment disappears.
  app_name:
    type: str
    description: v0 marketplace blueprint name to resolve when app_id is omitted.
  app_id:
    type: int
    description: Existing v0 blueprint version ID; overrides name lookup.
  app_version:
    type: str
    description: v0 marketplace version when app_id is supplied.
  poll_interval:
    type: int
    default: 30
    description: Seconds between deployment status checks.
  poll_timeout:
    type: int
    default: 7200
    description: Maximum seconds to wait for a deployment to reach a terminal state.
"""

EXAMPLES = r"""
- name: List data-service deployments with an existing token
  cldr.automation.awc_blueprint_deployment:
    api_url: https://console.example.com
    token: "{{ awc_token }}"
    action: list
  register: deployments

- name: Create or reuse a v1 blueprint deployment
  cldr.automation.awc_blueprint_deployment:
    api_url: https://console.example.com
    token: "{{ awc_token }}"
    api_version: v1
    deployment_file: /secure/config/awc-deployment.json
"""

RETURN = r"""
deployments:
  description: Deployment summaries for inventory or ensure.
  returned: Always.
  type: list
  elements: dict
planned:
  description: Whether check mode validated a deployment without creating it.
  returned: When action is ensure.
  type: bool
sizing_plan:
  description: Resolved worker groups when automatic sizing was requested.
  returned: When automatic worker sizing is evaluated.
  type: list
  elements: dict
request_fingerprint:
  description: Sensitive fingerprint of the complete validated v1 request.
  returned: When requested in check mode and a new deployment passes preflight.
  type: str
"""

import hashlib
import hmac
import json
import os
import re
import time
from copy import deepcopy
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url
from ansible_collections.cldr.automation.plugins.module_utils.awc_sizing import (
    SizingError, has_auto_workers, resolve_workers,
)

from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApi, AwcApiError


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "admin_username": {"type": "str", "no_log": True},
            "admin_password": {"type": "str", "no_log": True},
            "client_id": {"type": "str", "no_log": True},
            "client_secret": {"type": "str", "no_log": True},
            "api_version": {"type": "str", "choices": ["v0", "v1"], "default": "v1"},
            "access_key_description": {"type": "str", "default": "Ansible automation key"},
            "ca_path": {"type": "path"},
            "action": {"type": "str", "choices": ["ensure", "list"], "default": "ensure"},
            "deployment": {"type": "dict", "no_log": True},
            "deployment_file": {"type": "path", "no_log": True},
            "expected_blueprint_name": {"type": "str"},
            "expected_blueprint_names": {"type": "list", "elements": "str", "default": []},
            "expected_deployment_id": {"type": "int"},
            "sizing_blueprint_id": {"type": "int"},
            "return_request_fingerprint": {"type": "bool", "default": False},
            "expected_request_fingerprint": {"type": "str", "no_log": True},
            "app_name": {"type": "str"},
            "app_id": {"type": "int"},
            "app_version": {"type": "str"},
            "poll_interval": {"type": "int", "default": 30},
            "poll_timeout": {"type": "int", "default": 7200},
        },
        supports_check_mode=True,
    )
    args = module.params
    if args["expected_blueprint_name"] and args["expected_blueprint_names"]:
        module.fail_json(msg="Choose expected_blueprint_name or expected_blueprint_names, not both.")
    if args["expected_deployment_id"] is not None and (
            args["api_version"] != "v1" or args["expected_deployment_id"] <= 0):
        module.fail_json(msg="expected_deployment_id requires a positive v1 deployment ID.")
    expected_blueprint_names = args["expected_blueprint_names"] or (
        [args["expected_blueprint_name"]] if args["expected_blueprint_name"] else []
    )
    api = urlsplit(args["api_url"])
    if (api.scheme != "https" or not api.hostname or api.username or api.password
            or api.path not in ("", "/") or api.query or api.fragment):
        module.fail_json(msg="Provide an HTTPS AWC URL.")
    if args["action"] == "ensure":
        if args["api_version"] == "v0":
            if not isinstance(args["deployment"], dict):
                module.fail_json(msg="Provide the v0 marketplace deployment configuration.")
        elif args["deployment"] is not None and args["deployment_file"]:
            module.fail_json(msg="Provide either a v1 deployment request or a JSON request file, not both.")
        elif args["deployment"] is None and not args["deployment_file"]:
            module.fail_json(msg="Provide a JSON v1 deployment request file.")
    if args["poll_interval"] < 1 or args["poll_timeout"] < 0:
        module.fail_json(msg="poll_interval must be positive and poll_timeout cannot be negative.")
    if bool(args["client_id"]) != bool(args["client_secret"]):
        module.fail_json(msg="Provide both existing AWC client ID and client secret, or neither.")
    if not args["token"] and not args["client_id"] and (
            bool(args["admin_username"]) != bool(args["admin_password"])):
        module.fail_json(msg="Provide both AWC admin username and password, or neither.")
    if not args["token"] and not (args["client_id"] and args["client_secret"]) and not (
            args["admin_username"] and args["admin_password"]):
        module.fail_json(msg="Provide an AWC bearer token, existing client credentials, or both admin credentials.")
    if not isinstance(args["access_key_description"], str) or not args["access_key_description"].strip():
        module.fail_json(msg="Provide a non-empty access-key description.")
    if module.check_mode and not args["token"] and not args["client_id"]:
        module.fail_json(msg="Check mode cannot provision the AWC access key required for admin SSO.")

    key_creation_attempted = False
    deployment_attempted = False

    def fail(message):
        if key_creation_attempted:
            message += " AWC state may have changed; inspect access keys before retrying."
        if deployment_attempted:
            message += " AWC may have accepted the deployment; inspect deployments before retrying."
        module.fail_json(msg=message, changed=key_creation_attempted or deployment_attempted)

    token = args["token"] or ""

    def request(method, path, body=None, *, allowed_statuses=None, form_data=None,
                basic_auth=None, extra_headers=None, allow_list=False):
        nonlocal key_creation_attempted, deployment_attempted
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if extra_headers:
            headers.update(extra_headers)
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        elif form_data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = form_data.encode("ascii")
        try:
            response = open_url(
                args["api_url"].rstrip("/") + path, data=data, headers=headers,
                method=method, timeout=30, validate_certs=True, ca_path=args["ca_path"],
                url_username=basic_auth[0] if basic_auth else None,
                url_password=basic_auth[1] if basic_auth else None,
                force_basic_auth=bool(basic_auth),
                follow_redirects="none", unredirected_headers=["Authorization", "Cookie"],
                use_netrc=False,
            )
            with response:
                status = response.getcode()
                content = response.read(8 * 1024 * 1024 + 1)
        except HTTPError as error:
            status = error.code
            content = error.read(8 * 1024 * 1024 + 1)
        except (URLError, OSError, ValueError):
            fail("AWC request failed; check connectivity and TLS.")
        expected = allowed_statuses or ((200,) if method == "GET" else (200, 202))
        if status not in expected:
            if 400 <= status < 500:
                if path.split("?", 1)[0] in (
                        "/api/v0/console/deployApp", "/api/v1/console/blueprint-deployments"):
                    deployment_attempted = False
            fail("AWC returned HTTP %d for the request." % status)
        if len(content) > 8 * 1024 * 1024:
            fail("AWC returned an invalid response.")
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("AWC returned invalid JSON.")
        if not isinstance(result, dict) and not (allow_list and isinstance(result, list)):
            fail("AWC returned invalid inventory data.")
        return result

    def positive_integer(value, minimum, label):
        if isinstance(value, bool):
            fail("%s must be an integer of at least %d." % (label, minimum))
        if type(value) is int:
            result = value
        elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
            result = int(value)
        else:
            fail("%s must be an integer of at least %d." % (label, minimum))
        if result < minimum:
            fail("%s must be an integer of at least %d." % (label, minimum))
        return result

    deployment_payload = None
    if args["action"] == "ensure" and args["api_version"] == "v0":
        deployment_payload = deepcopy(args["deployment"])
        name = deployment_payload.get("experienceName")
        cluster = deployment_payload.get("clusterConfig")
        if not isinstance(name, str) or not name.strip():
            fail("The v0 deployment requires a non-empty experienceName.")
        if any(not isinstance(deployment_payload.get(field), str) or not deployment_payload[field].strip()
               for field in ("clusterName", "cloudCredentialName")):
            fail("The v0 deployment requires non-empty clusterName and cloudCredentialName values.")
        if not isinstance(cluster, dict) or not isinstance(cluster.get("bastionNode"), dict):
            fail("The v0 deployment requires a valid clusterConfig and bastionNode.")
        if (not isinstance(cluster.get("masterNodeGroups"), list) or not cluster["masterNodeGroups"]
                or not isinstance(cluster.get("workerNodeGroups"), list) or not cluster["workerNodeGroups"]):
            fail("The v0 deployment requires master and worker node groups.")
        cluster.setdefault("kubernetesVersion", "")
        if not isinstance(cluster["kubernetesVersion"], str):
            fail("clusterConfig.kubernetesVersion must be a string.")
        deployment_payload.setdefault("cidr", "")
        if not isinstance(deployment_payload["cidr"], str):
            fail("cidr must be a string.")
        deployment_payload.setdefault("hardwareTier", "default")
        if not isinstance(deployment_payload["hardwareTier"], str) or not deployment_payload["hardwareTier"]:
            fail("hardwareTier must be a non-empty string.")
        bastion = cluster["bastionNode"]
        if not isinstance(bastion.get("flavor"), str) or not bastion["flavor"].strip():
            fail("clusterConfig.bastionNode.flavor must be a non-empty string.")
        bastion["diskSize"] = positive_integer(
            bastion.get("diskSize"), 30, "clusterConfig.bastionNode.diskSize",
        )
        for field in ("masterNodeGroups", "workerNodeGroups"):
            for index, group in enumerate(cluster[field]):
                label = "clusterConfig.%s[%d]" % (field, index)
                if not isinstance(group, dict):
                    fail("%s must be an object." % label)
                if (not isinstance(group.get("name"), str) or not group["name"].strip()
                        or not isinstance(group.get("flavor"), str) or not group["flavor"].strip()):
                    fail("%s requires non-empty name and flavor values." % label)
                group["count"] = positive_integer(group.get("count"), 1, label + ".count")
                group["diskSize"] = positive_integer(group.get("diskSize"), 30, label + ".diskSize")
        if not isinstance(deployment_payload.get("aceInstanceInfo", {}), dict):
            fail("aceInstanceInfo must be an object.")
        if not isinstance(deployment_payload.get("engineVersions", {}), dict):
            fail("engineVersions must be an object.")
        deployment_payload.setdefault("aceInstanceInfo", {})
        deployment_payload.setdefault("engineVersions", {})
        if args["app_id"] is not None:
            deployment_payload["appId"] = args["app_id"]
        if args["app_version"]:
            deployment_payload["version"] = args["app_version"]
        configured_id = deployment_payload.get("appId")
        if configured_id is not None:
            deployment_payload["appId"] = positive_integer(configured_id, 1, "appId")
        elif not isinstance(args["app_name"], str) or not args["app_name"].strip():
            fail("Provide a v0 app_id or app_name for marketplace blueprint resolution.")
        if (deployment_payload.get("version") is not None
                and (not isinstance(deployment_payload["version"], str) or not deployment_payload["version"])):
            fail("The v0 deployment version must be a non-empty string.")
    elif args["action"] == "ensure":
        if args["deployment"] is not None:
            deployment_payload = deepcopy(args["deployment"])
        else:
            deployment_path = args["deployment_file"]
            try:
                if not os.path.isfile(deployment_path) or os.path.getsize(deployment_path) > 1024 * 1024:
                    fail("The v1 deployment file must be a regular JSON file no larger than 1 MiB.")
                with open(deployment_path, "r", encoding="utf-8") as handle:
                    deployment_payload = json.load(handle)
            except (OSError, ValueError, UnicodeError):
                fail("The v1 deployment file could not be read as JSON.")
        if not isinstance(deployment_payload, dict):
            fail("The v1 deployment request must be a JSON object.")
        name = deployment_payload.get("name")
        blueprint_version_id = deployment_payload.get("blueprint_version_id")
        if (not isinstance(name, str) or not name.strip()
                or type(blueprint_version_id) is not int or blueprint_version_id <= 0):
            fail("The v1 deployment requires a non-empty name and positive blueprint_version_id.")
        deploy_target = deployment_payload.get("deploy_target", "new_cluster")
        if deploy_target not in ("new_cluster", "existing_cluster"):
            fail("The v1 deploy_target must be new_cluster or existing_cluster.")
        if deploy_target == "existing_cluster" and (
                not isinstance(deployment_payload.get("target_cluster_id"), str)
                or not deployment_payload["target_cluster_id"].strip()):
            fail("An existing-cluster deployment requires target_cluster_id.")
        if has_auto_workers(deployment_payload):
            if type(args["sizing_blueprint_id"]) is not int or args["sizing_blueprint_id"] <= 0:
                fail("Automatic worker sizing requires a positive sizing_blueprint_id.")
            if not token and not args["client_id"]:
                fail("Automatic worker sizing requires an existing token or client credentials before validation.")

    if not token:
        if args["client_id"] and args["client_secret"]:
            token_path = ("/api/v0/auth/access-keys/token" if args["api_version"] == "v0"
                          else "/api/v1/auth/access-keys/token")
            token_response = request(
                "POST", token_path,
                allowed_statuses=(200,), form_data="grant_type=client_credentials",
                basic_auth=(args["client_id"], args["client_secret"]),
            )
        else:
            api_client = None
            try:
                api_client = AwcApi(module)
                api_client.authenticate()
                key_creation_attempted = api_client.access_key_created
            except AwcApiError as error:
                key_creation_attempted = bool(api_client and api_client.access_key_created)
                fail(str(error))
        token = token_response.get("access_token") if args["client_id"] else api_client.token
        if not isinstance(token, str) or not token:
            fail("AWC did not return a valid bearer token.")

    def list_items():
        if args["api_version"] == "v0":
            result = request("GET", "/api/v0/console/blueprint-deployments", allow_list=True)
            items = result if isinstance(result, list) else result.get("data")
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                fail("AWC returned invalid marketplace deployment metadata.")
            return items

        items, seen, expected = [], set(), None
        for _ in range(100):
            query = urlencode({"limit": 100, "offset": len(items)})
            result = request("GET", "/api/v1/console/blueprint-deployments?" + query)
            batch, pagination = result.get("data"), result.get("pagination")
            if (not isinstance(batch, list) or not isinstance(pagination, dict)
                    or type(pagination.get("total")) is not int or pagination["total"] < 0
                    or type(pagination.get("offset")) is not int or pagination["offset"] != len(items)
                    or (expected is not None and pagination["total"] != expected)):
                fail("AWC returned an incomplete or inconsistent inventory.")
            total = pagination["total"]
            if len(batch) > 100 or len(items) + len(batch) > total or (not batch and len(items) < total):
                fail("AWC returned an incomplete or inconsistent inventory.")
            for item in batch:
                if (not isinstance(item, dict) or type(item.get("blueprint_deployment_id")) is not int
                        or item["blueprint_deployment_id"] <= 0
                        or item["blueprint_deployment_id"] in seen
                        or any(not isinstance(item.get(field), str) or not item[field]
                               for field in ("service_name", "blueprint_name", "status", "created_at"))):
                    fail("AWC returned invalid or duplicate inventory metadata.")
                seen.add(item["blueprint_deployment_id"])
                items.append(item)
            expected = total
            if len(items) == total:
                return items
        fail("AWC inventory exceeded the safe pagination limit.")

    def summary(item):
        fields = (
            ("id", "deploymentId", "clusterId", "clusterName", "serviceName",
             "experienceName", "appId", "version", "status")
            if args["api_version"] == "v0" else
            ("blueprint_deployment_id", "service_name", "blueprint_name",
             "blueprint_version", "status", "status_reason")
        )
        return {key: item.get(key) for key in fields}

    sizing_plan = None
    request_fingerprint = None

    def finish(deployments, *, changed, msg, planned=False):
        if key_creation_attempted:
            msg = (msg + " " if msg else "") + "Created an AWC access key; manage its lifecycle in AWC."
        result = dict(
            changed=changed or key_creation_attempted,
            deployments=[summary(item) for item in deployments],
            msg=msg,
        )
        if planned:
            result["planned"] = True
        if sizing_plan is not None:
            result["sizing_plan"] = sizing_plan
        if request_fingerprint is not None:
            result["request_fingerprint"] = request_fingerprint
        module.exit_json(**result)

    def find_existing(items, name, name_field):
        matches = [item for item in items if item.get(name_field) == name]
        if len(matches) > 1:
            fail("Multiple AWC deployments have the requested exact name; resolve the ambiguity before retrying.")
        return matches[0] if matches else None

    def wait_for(name, name_field):
        deadline = time.monotonic() + args["poll_timeout"]
        while True:
            current = find_existing(list_items(), name, name_field)
            if current:
                if args["expected_deployment_id"] is not None and (
                        current.get("blueprint_deployment_id") != args["expected_deployment_id"]):
                    fail("The existing deployment no longer matches the platform registry ID.")
                if args["api_version"] == "v1" and expected_blueprint_names and (
                        current.get("blueprint_name") not in expected_blueprint_names):
                    fail("The existing deployment name belongs to a different blueprint.")
                status = str(current.get("status", "")).lower()
                if status == "failed":
                    fail("AWC deployment reached failed status; inspect the deployment in AWC.")
                if status in ("deployed", "running", "degraded"):
                    return current
                if status in ("deleting", "delete_failed", "cluster_deleting", "cluster_delete_failed"):
                    fail("AWC deployment is in a cluster deletion state; inspect it before retrying.")
            if time.monotonic() >= deadline:
                fail("Timed out waiting for the AWC deployment to reach deployed status.")
            time.sleep(min(args["poll_interval"], max(0, deadline - time.monotonic())))

    items = list_items()
    if args["action"] == "list":
        finish(items, changed=False, msg="Listed AWC data-service deployments.")

    if args["api_version"] == "v0":
        deployment = deployment_payload
        name = deployment.get("experienceName")
        existing = find_existing(items, name, "serviceName")
        if existing:
            status = str(existing.get("status", "")).lower()
            if status in ("failed", "cluster_deleting", "cluster_delete_failed"):
                fail("An existing deployment with this exact name has failed; inspect it before retrying.")
            if status not in ("deployed", "running"):
                existing = wait_for(name, "serviceName")
            finish([existing], changed=False, msg="Reused the existing AWC marketplace deployment.")

        if deployment.get("appId") is None:
            app_name = args["app_name"]
            blueprints = request("GET", "/api/v0/console/blueprints", allow_list=True)
            matches = [item for item in blueprints
                       if isinstance(item, dict) and item.get("name") == app_name]
            if len(matches) != 1 or type(matches[0].get("blueprintId")) is not int:
                fail("AWC did not return exactly one marketplace blueprint matching app_name.")
            details = request("GET", "/api/v0/console/blueprints/" + str(matches[0]["blueprintId"]))
            latest_id = details.get("latestBlueprintVersionId")
            versions = details.get("versions")
            if type(latest_id) is not int or latest_id <= 0 or not isinstance(versions, list):
                fail("AWC returned invalid marketplace blueprint version metadata.")
            version = args["app_version"]
            if version:
                selected = [item for item in versions
                            if isinstance(item, dict) and item.get("version") == version]
                if len(selected) != 1 or type(selected[0].get("blueprintVersionId")) is not int:
                    fail("AWC did not return exactly one blueprint version matching app_version.")
                deployment["appId"] = selected[0]["blueprintVersionId"]
                deployment["version"] = version
            else:
                available = [item for item in versions
                             if isinstance(item, dict) and isinstance(item.get("version"), str)]
                if not available:
                    fail("AWC returned no usable marketplace blueprint versions.")
                selected = max(available, key=lambda item: item["version"])
                deployment["appId"] = latest_id
                deployment["version"] = selected["version"]
        try:
            deployment["appId"] = int(deployment["appId"])
        except (KeyError, TypeError, ValueError):
            fail("The v0 deployment requires a positive integer appId.")
        if deployment["appId"] <= 0 or not isinstance(deployment.get("version"), str) or not deployment["version"]:
            fail("The v0 deployment requires a positive appId and non-empty version.")

        if module.check_mode:
            finish([], changed=True, msg="AWC marketplace deployment would be created.", planned=True)
        deployment_attempted = True
        accepted = request("POST", "/api/v0/console/deployApp", deployment, allowed_statuses=(200, 201, 202))
        if (not isinstance(accepted.get("clusterId"), str) or not accepted["clusterId"]
                or not isinstance(accepted.get("deployments"), list)
                or accepted.get("status") != "Pending"
                or not isinstance(accepted.get("message"), str) or not accepted["message"]):
            fail("AWC returned an invalid v0 deployment acceptance response.")
        created = wait_for(name, "serviceName")
        finish([created], changed=True, msg="AWC marketplace deployment completed.")

    deployment = deployment_payload
    name = deployment.get("name")

    existing = find_existing(items, name, "service_name")
    if existing:
        if args["expected_deployment_id"] is not None and (
                existing.get("blueprint_deployment_id") != args["expected_deployment_id"]):
            fail("The existing deployment no longer matches the platform registry ID.")
        if expected_blueprint_names and existing.get("blueprint_name") not in expected_blueprint_names:
            fail("The existing deployment name belongs to a different blueprint.")
        status = str(existing.get("status", "")).lower()
        if status in ("failed", "deleting", "delete_failed"):
            fail("An existing deployment with this exact name has failed; inspect it before retrying.")
        if status not in ("deployed", "degraded"):
            existing = wait_for(name, "service_name")
        finish([existing], changed=False, msg="Reused the existing AWC blueprint deployment.")

    if args["expected_deployment_id"] is not None:
        fail("The platform registry deployment is missing; inspect AWC before retrying.")

    if has_auto_workers(deployment):
        blueprint_id = args["sizing_blueprint_id"]
        blueprint = request("GET", "/api/v1/console/blueprints/%d" % blueprint_id)
        versions = blueprint.get("versions")
        if (type(blueprint.get("blueprint_id")) is not int or blueprint["blueprint_id"] != blueprint_id
                or not isinstance(blueprint.get("name"), str)
                or not blueprint["name"] or not isinstance(versions, list)
                or sum(isinstance(item, dict) and type(item.get("blueprint_version_id")) is int
                       and item["blueprint_version_id"] == deployment["blueprint_version_id"]
                       for item in versions) != 1):
            fail("Blueprint identity or version inventory is missing or ambiguous.")
        detail = request("GET", "/api/v1/console/blueprints/%d/versions/%d" %
                         (blueprint_id, deployment["blueprint_version_id"]))
        workers = deployment["cluster_config"]["worker_node_groups"]
        need_flavors = any(
            isinstance(item, dict) and isinstance(item.get("flavor"), str)
            and (item["flavor"] == "auto" or item["flavor"].startswith("auto:"))
            for item in workers
        )
        flavors = []
        if need_flavors:
            credential = deployment.get("cloud_credential_id")
            if type(credential) is not int or credential <= 0:
                fail("Automatic flavor sizing requires a positive cloud_credential_id.")
            expected, seen = None, set()
            for _ in range(100):
                query = urlencode({"cloud_credential_id": credential, "limit": 100, "offset": len(flavors)})
                page = request("GET", "/api/v1/console/flavors?" + query)
                batch, pagination = page.get("data"), page.get("pagination")
                if (not isinstance(batch, list) or not isinstance(pagination, dict)
                        or type(pagination.get("total")) is not int or pagination["total"] < 0
                        or type(pagination.get("offset")) is not int or pagination["offset"] != len(flavors)
                        or (expected is not None and pagination["total"] != expected)
                        or len(batch) > 100 or len(flavors) + len(batch) > pagination["total"]
                        or (not batch and len(flavors) < pagination["total"])):
                    fail("AWC returned incomplete or inconsistent flavor inventory.")
                for item in batch:
                    if (not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]
                            or item["name"] in seen or type(item.get("cpu")) is not int or item["cpu"] < 1
                            or type(item.get("ram")) is not int or item["ram"] < 1 or type(item.get("gpu")) is not bool):
                        fail("AWC returned invalid or duplicate flavor inventory.")
                    seen.add(item["name"])
                    flavors.append(item)
                expected = pagination["total"]
                if len(flavors) == expected:
                    break
            else:
                fail("AWC flavor inventory exceeded the safe pagination limit.")
        try:
            deployment = resolve_workers(deployment, detail, blueprint_id, blueprint["name"], flavors)
            sizing_plan = [
                {key: worker.get(key) for key in ("name", "flavor", "count", "disk_size")}
                for worker in deployment["cluster_config"]["worker_node_groups"]
            ]
        except SizingError as error:
            fail(str(error))

    fingerprint = hashlib.sha256(
        json.dumps(deployment, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    expected = args["expected_request_fingerprint"]
    if expected is not None and (
            not re.fullmatch(r"[0-9a-f]{64}", expected)
            or not hmac.compare_digest(fingerprint, expected)):
        fail("The resolved deployment request differs from the validated preflight; rerun the workflow.")

    preflight = request(
        "POST", "/api/v1/console/blueprint-deployments?dry_run=true",
        deployment, allowed_statuses=(200,),
    )
    if type(preflight.get("valid")) is not bool:
        fail("AWC returned an invalid deployment preflight response.")
    if not preflight["valid"]:
        errors = preflight.get("errors", [])
        if not isinstance(errors, list) or any(not isinstance(error, str) for error in errors):
            fail("AWC returned invalid deployment preflight errors.")
        fail("AWC deployment preflight rejected the request (%d validation error(s))." % len(errors))
    if module.check_mode:
        if args["return_request_fingerprint"]:
            request_fingerprint = fingerprint
        finish([], changed=True, msg="AWC blueprint deployment passed preflight and would be created.", planned=True)

    deployment_attempted = True
    accepted = request(
        "POST", "/api/v1/console/blueprint-deployments",
        deployment, allowed_statuses=(202,),
    )
    if (type(accepted.get("blueprint_deployment_id")) is not int
            or accepted["blueprint_deployment_id"] <= 0
            or accepted.get("service_name") != name
            or not isinstance(accepted.get("blueprint_name"), str) or not accepted["blueprint_name"]
            or not isinstance(accepted.get("status"), str) or not accepted["status"]
            or not isinstance(accepted.get("created_at"), str) or not accepted["created_at"]):
        fail("AWC returned an invalid v1 deployment acceptance response.")
    if expected_blueprint_names and accepted["blueprint_name"] not in expected_blueprint_names:
        fail("AWC accepted a different blueprint than expected; inspect the deployment before retrying.")
    created = wait_for(name, "service_name")
    if str(created.get("status", "")).lower() == "degraded":
        finish([created], changed=True, msg="AWC blueprint deployment was created in degraded state; inspect status_reason.")
    finish([created], changed=True, msg="AWC blueprint deployment completed.")


if __name__ == "__main__":
    main()
