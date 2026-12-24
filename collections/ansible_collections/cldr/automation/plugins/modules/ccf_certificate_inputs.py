#!/usr/bin/python
"""Validate certificate-profile inputs without contacting CCF."""

DOCUMENTATION = r"""
---
module: ccf_certificate_inputs
short_description: Validate CCF certificate-profile inputs before resource writes
author: [Cloudera automation contributors]
description:
  - Validates issuer selection and operator-supplied certificate bundles locally.
  - Does not attest to the provenance or suitability of the supplied certificates.
options:
  name:
    type: str
    required: true
    description: Exact profile name.
  action:
    type: str
    choices: [ensure, lookup]
    default: ensure
    description: Requested certificate profile operation.
  issuer_mode:
    type: str
    description: Issuer type, defaulting to letsencrypt for ensure.
  acme_email:
    type: str
    description: ACME account email.
  acme_server:
    type: str
    choices: [production, staging]
    description: ACME environment, defaulting to production for Let's Encrypt ensure.
  trust_bundle:
    type: list
    elements: dict
    description: Explicitly approved PEM trust bundle entries.
    suboptions:
      name:
        type: str
        required: true
        description: Unique bundle entry name.
      pem_bundle:
        type: str
        required: true
        description: PEM certificates only.
"""

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.ccf_resource import validate_certificate_inputs


def main():
    module = AnsibleModule(
        argument_spec={
            "name": {"type": "str", "required": True},
            "action": {"type": "str", "choices": ["ensure", "lookup"], "default": "ensure"},
            "issuer_mode": {"type": "str"},
            "acme_email": {"type": "str"},
            "acme_server": {"type": "str", "choices": ["production", "staging"]},
            "trust_bundle": {"type": "list", "elements": "dict", "no_log": True, "options": {
                "name": {"type": "str", "required": True},
                "pem_bundle": {"type": "str", "required": True},
            }},
        },
        supports_check_mode=True,
    )
    a = module.params
    if not a["name"] or a["name"] != a["name"].strip():
        module.fail_json(msg="Provide an exact nonempty certificate profile name.")
    try:
        validate_certificate_inputs(a["action"], a["issuer_mode"], a["acme_email"],
                                    a["acme_server"], a["trust_bundle"])
    except ValueError as error:
        module.fail_json(msg=str(error))
    module.exit_json(changed=False)


if __name__ == "__main__":
    main()
