#!/usr/bin/python
"""Create or reuse a CCF certificate profile."""

DOCUMENTATION = r"""
---
module: ccf_certificate_profile
short_description: Create or reuse a CCF certificate profile
author: [Cloudera automation contributors]
description:
  - Create a supported certificate profile or reuse an existing profile.
  - Trust-only none mode requires an existing approved profile.
options:
  api_url:
    type: str
    required: true
    description: HTTPS origin of the CCF API.
  organization_id:
    type: int
    required: true
    description: Owning organization ID.
  name:
    type: str
    required: true
    description: Exact profile name.
  action:
    type: str
    choices: [ensure, lookup]
    default: ensure
    description: Reconcile a supported issuer, or look up an existing issuer.
  issuer_mode:
    type: str
    description: Issuer type; defaults to letsencrypt for ensure. Lookup requires an issuer.
  provider_config:
    type: dict
    description: Custom CA or Venafi CCF fields; may contain secrets and is not logged.
  acme_email:
    type: str
    description: ACME account email for Let's Encrypt.
  acme_server:
    type: str
    choices: [production, staging]
    description: Let's Encrypt server environment; defaults to production for ensure.
  trust_bundle:
    type: list
    elements: dict
    description:
      - Operator-approved PEM CA certificates, required for Let's Encrypt ensure.
      - Existing profiles are reused only if the requested bundle matches CCF's readable inventory.
      - This is separate from O(ca_path), which verifies TLS to the CCF API.
    suboptions:
      name:
        type: str
        required: true
        description: Unique trust bundle entry name.
      pem_bundle:
        type: str
        required: true
        description: PEM certificate bundle, containing only certificates.
  access_key:
    type: str
    description: CCF robot access key, used with O(secret_key).
  secret_key:
    type: str
    description: CCF robot secret key, used with O(access_key).
  token:
    type: str
    description: CCF bearer token, mutually exclusive with robot keys.
  ca_path:
    type: path
    description: PEM certificate authority bundle for CCF TLS validation.
"""

EXAMPLES = r"""
- cldr.automation.ccf_certificate_profile:
    api_url: https://ccf.example.test
    organization_id: 7
    name: internal-ca
    issuer_mode: self-signed
    token: "{{ ccf_token }}"
"""

RETURN = r"""
resource:
  description: Selected profile name and ID.
  returned: success
  type: dict
"""

from ansible_collections.cldr.automation.plugins.module_utils.ccf_resource import main


if __name__ == "__main__":
    main("certificate")
