#!/usr/bin/python
"""Discover and prepare Workspaces or Maui deployment requests."""

DOCUMENTATION = r"""
---
module: awc_nlx_plan
short_description: Prepare an AWC Workspaces or Maui deployment
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Discovers platform blueprint versions and compatible Workspaces dependencies.
  - Builds a request without changing AWC.
options:
  api_url:
    type: str
    required: true
    description: HTTPS Console origin.
  token:
    type: str
    description: Existing Console token.
  client_id:
    type: str
    description: Existing access-key client ID.
  client_secret:
    type: str
    description: Existing access-key client secret.
  ca_path:
    type: path
    description: CA bundle for the Console.
  kind:
    type: str
    required: true
    choices: [workspaces, maui]
    description: Platform blueprint to prepare.
  prefix:
    type: str
    required: true
    description: Prefix for newly created resources.
  cloud_credential_name:
    type: str
    required: true
    description: Name of an existing CCF cloud credential.
  bucket:
    type: str
    required: true
    description: Existing AWC registered app bucket.
  master_flavor:
    type: str
    required: true
    description: Available control-plane flavor.
  worker_flavor:
    type: str
    required: true
    description: Available worker flavor.
  bastion_flavor:
    type: str
    required: true
    description: Available bastion flavor.
  hardware_tier:
    type: str
    default: default
    description: Hardware tier published by the selected blueprint.
  workspace_deployment_id:
    type: int
    description: Completed Workspaces deployment, required when preparing Maui.
  request_overrides:
    type: dict
    description: Top-level request fields to replace the generated defaults.
"""

import re
from copy import deepcopy

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApi, AwcApiError
from ansible_collections.cldr.automation.plugins.module_utils.awc_nlx import (
    inventory, make_topology, platform_blueprint, storage_bindings, workspace_reuse,
)


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "client_id": {"type": "str", "no_log": True},
            "client_secret": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
            "kind": {"type": "str", "required": True, "choices": ["workspaces", "maui"]},
            "prefix": {"type": "str", "required": True},
            "cloud_credential_name": {"type": "str", "required": True},
            "bucket": {"type": "str", "required": True},
            "master_flavor": {"type": "str", "required": True},
            "worker_flavor": {"type": "str", "required": True},
            "bastion_flavor": {"type": "str", "required": True},
            "hardware_tier": {"type": "str", "default": "default"},
            "workspace_deployment_id": {"type": "int"},
            "request_overrides": {"type": "dict", "default": {}, "no_log": True},
        },
        supports_check_mode=True,
    )
    args = module.params
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,8}[a-z0-9]", args["prefix"]):
        module.fail_json(msg="PREFIX must be 4-10 lowercase letters, digits or hyphens, beginning with a letter.")
    if not args["token"] and not (args["client_id"] and args["client_secret"]):
        module.fail_json(msg="Planning requires an existing token or client credentials.")
    if not args["bucket"] or "/" in args["bucket"] or ":" in args["bucket"]:
        module.fail_json(msg="Provide an existing registered AWC app bucket name.")
    try:
        api = AwcApi(module)
        api.authenticate()
        entry, blueprint, detail = platform_blueprint(api, args["kind"])
        credentials = inventory(api, "/api/v1/console/infrastructure")
        matches = [item for item in credentials if item.get("cloud_credential_name") == args["cloud_credential_name"]]
        if len(matches) != 1 or type(matches[0].get("cloud_credential_id")) is not int or matches[0]["cloud_credential_id"] <= 0:
            raise AwcApiError("AWC did not return one matching CCF cloud credential.")
        reused = workspace_reuse(api, detail, args["workspace_deployment_id"]) if args["kind"] == "maui" else []
        name = args["prefix"] + ("-workspaces" if args["kind"] == "workspaces" else "-maui")
        deployment = entry.get("deployment")
        if deployment is not None:
            if (not isinstance(deployment, dict) or not isinstance(deployment.get("service_name"), str)
                    or not deployment["service_name"] or type(deployment.get("blueprint_deployment_id")) is not int
                    or deployment["blueprint_deployment_id"] <= 0):
                raise AwcApiError("AWC returned invalid existing platform deployment metadata.")
            name = deployment["service_name"]
        request = {
            "name": name,
            "cluster_name": args["prefix"] + ("-workspaces" if args["kind"] == "workspaces" else "-maui"),
            "blueprint_version_id": detail["blueprint_version_id"],
            "cloud_credential_id": matches[0]["cloud_credential_id"],
            "hardware_tier": args["hardware_tier"],
            "cluster_config": make_topology(detail, args["hardware_tier"], args["master_flavor"],
                                             args["worker_flavor"], args["bastion_flavor"],
                                             reused, args["kind"]),
            "s3_storage": storage_bindings(args["kind"], detail, args["bucket"], reused),
        }
        if reused:
            request["reused_engines"] = reused
        if args["kind"] == "workspaces" and "ranger" in request["s3_storage"]:
            request["ace_instance_info"] = {"ranger": {"absAppBucket": args["bucket"],
                                                        "rangerAdminSuperUsers": "admin"}}
        overrides = deepcopy(args["request_overrides"])
        if any(key in overrides for key in ("name", "blueprint_version_id", "reused_engines")):
            raise AwcApiError("Platform name, version and dependency selection are resolved by the workflow.")
        request.update(overrides)
        names = {blueprint["name"], entry["name"]}
        for value in (blueprint.get("display_name"), entry.get("display_name"),
                      deployment.get("blueprint_name") if deployment else None):
            if isinstance(value, str) and value:
                names.add(value)
        module.exit_json(changed=False, request=request, blueprint_names=sorted(names),
                         existing_deployment_id=deployment["blueprint_deployment_id"] if deployment else None)
    except (AwcApiError, ValueError) as error:
        module.fail_json(msg=str(error), changed=False)


if __name__ == "__main__":
    main()
