#!/usr/bin/python
"""Safely remove an AWC marketplace application's cluster."""

DOCUMENTATION = r"""
---
module: awc_app_teardown
short_description: Remove an AWC application cluster by exact name
description:
  - Finds exactly one v0 Console cluster and optionally verifies its sole experience.
  - A missing cluster is already absent. Deletion is asynchronous and is polled to completion.
  - Admin SSO creates a persistent access key; existing tokens or credentials avoid this.
options:
  api_url:
    type: str
    required: true
    description: HTTPS Console origin.
  token:
    type: str
    description: Existing bearer token.
  client_id:
    type: str
    description: Existing access-key client ID.
  client_secret:
    type: str
    description: Existing access-key secret.
  admin_username:
    type: str
    description: Admin username for SSO.
  admin_password:
    type: str
    description: Admin password for SSO.
  access_key_description:
    type: str
    description: Description of a newly created SSO access key.
  ca_path:
    type: path
    description: CA bundle for TLS verification.
  cluster_name:
    type: str
    required: true
    description: Exact cluster name.
  experience_name:
    type: str
    description: If supplied, cluster must contain this experience and no others.
  poll_interval:
    type: int
    default: 30
    description: Seconds between inventory requests.
  poll_timeout:
    type: int
    default: 1800
    description: Maximum seconds to wait for removal.
author:
  - CCF and AWC automation contributors
"""

import re
import time
from urllib.parse import quote

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApi, AwcApiError


def remove_cluster(api, name, experience, check_mode, interval, timeout, state):
    def find():
        _, inventory = api.request("GET", "/api/v0/console/clusters", allow_list=True)
        if not isinstance(inventory, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("name"), str)
            for item in inventory
        ):
            raise AwcApiError("AWC returned invalid cluster inventory.")
        matches = [item for item in inventory if item["name"] == name]
        if len(matches) > 1:
            raise AwcApiError("Multiple clusters have the requested exact name.")
        return matches[0] if matches else None

    cluster = find()
    if cluster is None:
        return False, "Cluster is already absent."
    cluster_id = cluster.get("clusterId")
    if not isinstance(cluster_id, (str, int)) or isinstance(cluster_id, bool) or not str(cluster_id).strip():
        raise AwcApiError("AWC returned a cluster without a valid ID.")
    cluster_id = str(cluster_id)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", cluster_id):
        raise AwcApiError("AWC returned an unsafe cluster ID.")
    if experience:
        experiences = cluster.get("experiences")
        if not isinstance(experiences, list) or any(not isinstance(item, str) for item in experiences):
            raise AwcApiError("AWC did not provide a valid experience inventory for the cluster.")
        if experience not in experiences or any(item != experience for item in experiences):
            raise AwcApiError("Cluster does not exclusively contain the requested experience; refusing deletion.")
    status = str(cluster.get("status", "")).lower()
    if "delet" in status and "fail" in status:
        raise AwcApiError("Cluster deletion has failed; inspect it before retrying.")
    deleting = status in ("deleting", "cluster_deleting")
    if check_mode:
        return not deleting, "Cluster deletion is already in progress." if deleting else "Cluster would be deleted."
    if not deleting:
        state["delete_attempted"] = True
        status_code, _, _ = api._raw_request("DELETE", "/api/v0/console/clusters/" + quote(cluster_id, safe=""))
        if status_code not in (200, 202, 204, 404):
            raise AwcApiError("AWC returned HTTP %d for cluster deletion." % status_code)
        if status_code == 404:
            state["delete_attempted"] = False
    deadline = time.monotonic() + timeout
    while True:
        current = find()
        if current is None:
            return state["delete_attempted"], "Cluster is absent."
        if str(current.get("clusterId")) != cluster_id:
            raise AwcApiError("A different cluster now has the requested name; refusing to continue.")
        status = str(current.get("status", "")).lower()
        if "delet" in status and "fail" in status:
            raise AwcApiError("Cluster deletion failed; inspect it before retrying.")
        if time.monotonic() >= deadline:
            raise AwcApiError("Timed out waiting for cluster deletion.")
        time.sleep(min(interval, max(0, deadline - time.monotonic())))


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "client_id": {"type": "str", "no_log": True},
            "client_secret": {"type": "str", "no_log": True},
            "admin_username": {"type": "str", "no_log": True},
            "admin_password": {"type": "str", "no_log": True},
            "access_key_description": {"type": "str", "default": "Ansible application teardown"},
            "ca_path": {"type": "path"},
            "cluster_name": {"type": "str", "required": True},
            "experience_name": {"type": "str"},
            "poll_interval": {"type": "int", "default": 30},
            "poll_timeout": {"type": "int", "default": 1800},
        },
        supports_check_mode=True,
    )
    args = module.params
    if not args["cluster_name"].strip() or args["poll_interval"] < 1 or args["poll_timeout"] < 0:
        module.fail_json(msg="Provide a non-empty cluster name, positive poll interval and non-negative timeout.")
    if args["experience_name"] is not None and not args["experience_name"].strip():
        module.fail_json(msg="Experience name must be non-empty when supplied.")
    if module.check_mode and not args["token"] and not args["client_id"]:
        module.fail_json(msg="Check mode cannot create an SSO access key; provide a token or client credentials.")
    state = {"delete_attempted": False}
    api = None
    try:
        api = AwcApi(module)
        if not api.token and args["client_id"]:
            api._get_access_token(args["client_id"], args["client_secret"], "/api/v0/auth/access-keys/token")
        else:
            api.authenticate()
        changed, msg = remove_cluster(api, args["cluster_name"], args["experience_name"],
                                      module.check_mode, args["poll_interval"], args["poll_timeout"], state)
    except AwcApiError as exc:
        key_created = bool(api and api.access_key_created)
        suffix = " Inspect AWC state before retrying." if key_created or state["delete_attempted"] else ""
        module.fail_json(msg=str(exc) + suffix, changed=key_created or state["delete_attempted"])
    if api.access_key_created:
        msg += " An AWC access key was created; manage its lifecycle in AWC."
    module.exit_json(changed=changed or api.access_key_created, msg=msg)


if __name__ == "__main__":
    main()
