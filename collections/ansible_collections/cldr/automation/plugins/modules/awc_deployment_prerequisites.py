#!/usr/bin/python
"""Verify existing AWC Vault and identity prerequisites using read-only APIs."""

DOCUMENTATION = r"""
---
module: awc_deployment_prerequisites
short_description: Verify existing Vault and identity integrations without writes
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Requires an existing bearer token or client credentials; admin SSO is rejected because it creates an access key.
  - Verifies the configured identity provider and an exact user or group through the read-only AWC Auth v1 API.
  - Verifies an existing owned Vault test secret through the read-only Secrets Service list API.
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
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
  vault_test_secret_prefix:
    type: str
    required: true
    description: Prefix used by the reference installer to name its owned Vault test secret.
  identity_probe:
    type: str
    required: true
    description: Existing identity-provider user or group to verify by exact match.
  identity_probe_type:
    type: str
    required: true
    choices: [user, group]
    description: Whether identity_probe is a user or group.
  verify_vault:
    type: bool
    default: true
    description: Verify the Vault canary; disable only when another workflow will connect and verify Vault.
"""

EXAMPLES = r"""
- name: Read-only check of existing integrations before registering storage
  cldr.automation.awc_deployment_prerequisites:
    api_url: https://console.example.com
    token: "{{ awc_token }}"
    ca_path: /path/to/awc-ca.pem
    vault_test_secret_prefix: team
    identity_probe: admins
    identity_probe_type: group
"""

RETURN = r"""
prerequisites:
  description: Safe verification statuses; no configuration or credential was returned.
  returned: Always.
  type: dict
"""

import re
from urllib.parse import urlencode

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApi, AwcApiError
from ansible_collections.cldr.automation.plugins.module_utils.awc_secrets import secret_is_owned


VAULT_PREFIX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$")


def _identity_is_available(api, identity, identity_type):
    _, status = api.request("GET", "/api/v1/auth/idp/status")
    if status.get("configured") is not True:
        raise AwcApiError("AWC has no configured default identity provider.")
    query = urlencode({"q": identity, "member_type": identity_type})
    _, result = api.request("GET", "/api/v1/auth/idp/search?" + query)
    if result.get("query") != identity or not isinstance(result.get("results"), list):
        raise AwcApiError("AWC returned an invalid identity-provider search result.")
    matches = [
        item for item in result["results"]
        if isinstance(item, dict)
        and item.get("member_id") == identity
        and item.get("member_type") == identity_type
    ]
    if len(matches) != 1:
        raise AwcApiError("The configured identity provider did not return the exact requested probe.")


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "client_id": {"type": "str", "no_log": True},
            "client_secret": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
            "vault_test_secret_prefix": {"type": "str", "required": True},
            "identity_probe": {"type": "str", "required": True},
            "identity_probe_type": {"type": "str", "required": True, "choices": ["user", "group"]},
            "verify_vault": {"type": "bool", "default": True},
        },
        supports_check_mode=True,
    )
    args = module.params
    if not args["token"] and not (args["client_id"] and args["client_secret"]):
        module.fail_json(
            msg="Read-only prerequisite checks require an existing AWC token or client credentials; "
                "admin SSO would create an access key, so no request was sent.",
        )
    if bool(args["client_id"]) != bool(args["client_secret"]):
        module.fail_json(msg="Provide both existing AWC client ID and client secret, or neither.")
    prefix = args["vault_test_secret_prefix"]
    if not VAULT_PREFIX.fullmatch(prefix):
        module.fail_json(msg="vault_test_secret_prefix must be a 1-63 character alphanumeric, dash or underscore prefix.")
    identity = args["identity_probe"]
    if (
        not identity
        or len(identity) > 255
        or identity.strip() != identity
        or len(identity) < 3
        or any(ord(char) < 32 or ord(char) == 127 for char in identity)
    ):
        module.fail_json(msg="identity_probe must be an exact, printable user or group name of at least 3 characters.")
    api = None
    try:
        api = AwcApi(module)
        api.authenticate()
        _identity_is_available(api, identity, args["identity_probe_type"])
        secret_name = prefix + "-vault-secret-test"
        if args["verify_vault"] and not secret_is_owned(api, secret_name):
            module.fail_json(
                msg="No owned Vault verification secret is visible in AWC Secrets Service; "
                    "the existing backend cannot be verified read-only. No configuration was changed.",
            )
        module.exit_json(
            changed=False,
            msg="AWC identity and requested Vault prerequisites checked using read-only requests.",
            prerequisites={
                "identity_provider": "verified",
                "identity_probe": "verified",
                "vault_test_secret": "verified" if args["verify_vault"] else "not_checked",
            },
        )
    except AwcApiError as error:
        module.fail_json(
            msg=str(error),
            changed=False,
        )


if __name__ == "__main__":
    main()
