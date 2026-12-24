#!/usr/bin/python
"""Register or resume an S3-compatible AWC storage service."""

DOCUMENTATION = r"""
---
module: awc_storage_service
short_description: Register or resume an AWC S3-compatible storage service
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Registers an S3-compatible storage service through the AWC Console v1 API.
  - Treats the registration as an AWC platform resource, independent of the cloud provider used by a workload.
  - Resumes identical pending registrations and waits for a verified Ready result.
  - Registration credentials are never returned in module results.
options:
  api_url:
    type: str
    required: true
    description: HTTPS origin of the AWC Console.
  token:
    type: str
    description: Existing AWC bearer token.
  client_id:
    type: str
    description: Existing AWC access-key client ID.
  client_secret:
    type: str
    description: Existing AWC access-key client secret.
  admin_username:
    type: str
    description: AWC admin username for SSO authentication.
  admin_password:
    type: str
    description: AWC admin password; SSO authentication provisions a new access key.
  access_key_description:
    type: str
    default: Ansible automation key
    description: Description recorded for credentials created during admin SSO authentication.
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
  storage_service:
    type: dict
    required: true
    description: S3 service registration request with name, endpoint, region, access_key and secret_key.
  poll_interval:
    type: int
    default: 10
    description: Seconds between registration status checks.
  poll_timeout:
    type: int
    default: 600
    description: Maximum seconds to wait for the registration to reach a verdict.
"""

EXAMPLES = r"""
- name: Register the storage service before deploying the AWC data service
  cldr.automation.awc_storage_service:
    api_url: https://console.example.com
    token: "{{ awc_token }}"
    storage_service:
      name: team-storage
      endpoint: https://s3.example.com
      region: us-east-1
      access_key: "{{ vault_storage_access_key }}"
      secret_key: "{{ vault_storage_secret_key }}"
"""

RETURN = r"""
storage_service:
  description: Verified storage registration identity and readiness.
  returned: On success.
  type: dict
"""

import re
import time
from urllib.parse import quote

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApi, AwcApiError


NAME_PATTERN = re.compile(
    r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?(?:\.[a-z0-9](?:[-a-z0-9]*[a-z0-9])?)*$"
)


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "client_id": {"type": "str", "no_log": True},
            "client_secret": {"type": "str", "no_log": True},
            "admin_username": {"type": "str", "no_log": True},
            "admin_password": {"type": "str", "no_log": True},
            "access_key_description": {"type": "str", "default": "Ansible automation key"},
            "ca_path": {"type": "path"},
            "storage_service": {"type": "dict", "required": True, "no_log": True},
            "poll_interval": {"type": "int", "default": 10},
            "poll_timeout": {"type": "int", "default": 600},
        },
        supports_check_mode=True,
    )
    args = module.params
    service = args["storage_service"]
    required = ("name", "endpoint", "region", "access_key", "secret_key")
    if set(service) != set(required):
        module.fail_json(msg="storage_service must contain exactly name, endpoint, region, access_key and secret_key.")
    if (
        not isinstance(service["name"], str)
        or len(service["name"]) > 233
        or not NAME_PATTERN.fullmatch(service["name"])
        or any(len(label) > 63 for label in service["name"].split("."))
    ):
        module.fail_json(msg="storage_service.name must be a DNS subdomain of at most 233 characters.")
    if (
        not isinstance(service["endpoint"], str)
        or not re.fullmatch(r"https://[^/@?#\s]+/?", service["endpoint"])
        or not isinstance(service["region"], str)
        or not service["region"].strip()
        or not isinstance(service["access_key"], str)
        or not service["access_key"].strip()
        or not isinstance(service["secret_key"], str)
        or not service["secret_key"].strip()
    ):
        module.fail_json(msg="storage_service requires an HTTPS endpoint, region and non-empty access credentials.")
    if args["poll_interval"] < 1 or args["poll_timeout"] < 1:
        module.fail_json(msg="poll_interval and poll_timeout must be positive.")
    if module.check_mode and not args["token"] and not args["client_id"]:
        module.fail_json(msg="Check mode cannot provision the AWC access key required for admin SSO.")
    if module.check_mode:
        module.exit_json(
            changed=True,
            planned=True,
            msg="AWC storage registration would be submitted; check mode sent no request.",
        )

    api = None
    attempted = False
    try:
        api = AwcApi(module)
        api.authenticate()
        attempted = True
        status, response = api.request(
            "POST",
            "/api/v1/console/storage-services",
            service,
            statuses=(200, 201, 202, 409, 422, 503),
        )
        if status not in (200, 201, 202):
            code = response.get("code")
            suffix = " (%s)" % code if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", code) else ""
            module.fail_json(
                msg="AWC storage registration failed with HTTP %d%s; inspect the registration before retrying." %
                (status, suffix),
                changed=True,
            )
        if status in (200, 201):
            result = response
            state = "ready"
        else:
            result = response
            state = result.get("state")
            if state not in ("pending", "retrying"):
                module.fail_json(msg="AWC returned an invalid pending storage registration.", changed=True)
            deadline = time.monotonic() + args["poll_timeout"]
            status_path = "/api/v1/console/storage-service-registrations/" + quote(service["name"], safe="")
            while time.monotonic() < deadline:
                time.sleep(min(args["poll_interval"], max(0, deadline - time.monotonic())))
                _, result = api.request("GET", status_path, statuses=(200,))
                state = result.get("state")
                if state == "ready":
                    break
                if state == "rejected":
                    module.fail_json(
                        msg="AWC rejected the storage registration; inspect the Console before correcting or retrying.",
                        changed=True,
                    )
                if state not in ("pending", "retrying"):
                    module.fail_json(
                        msg="AWC returned an unknown storage registration state; inspect the Console.",
                        changed=True,
                    )
            else:
                module.fail_json(
                    msg="Storage registration is still running; retry with identical input to resume the same attempt.",
                    changed=True,
                )

        if (
            not isinstance(result, dict)
            or result.get("name") != service["name"]
            or result.get("endpoint") != service["endpoint"]
            or result.get("region") != service["region"]
            or not isinstance(result.get("id"), str)
            or not result["id"]
            or not isinstance(result.get("phase"), str)
            or result["phase"].lower() != "ready"
        ):
            module.fail_json(
                msg="AWC did not confirm a matching Ready storage service; inspect the Console before retrying.",
                changed=True,
            )
        outcome = "already_ready" if status == 200 else "ready"
        message = "Reused the matching Ready AWC storage service." if outcome == "already_ready" else \
            "AWC storage service registration reached Ready."
        if api.access_key_created:
            message += " Admin SSO authentication created an AWC access key; manage its lifecycle in AWC."
        module.exit_json(
            changed=(status != 200) or api.access_key_created,
            msg=message,
            storage_service={
                "id": result["id"],
                "name": result["name"],
                "endpoint": result["endpoint"],
                "region": result["region"],
                "phase": result["phase"],
                "outcome": outcome,
            },
        )
    except AwcApiError as error:
        module.fail_json(
            msg=str(error),
            changed=attempted or bool(api and api.access_key_created),
        )


if __name__ == "__main__":
    main()
