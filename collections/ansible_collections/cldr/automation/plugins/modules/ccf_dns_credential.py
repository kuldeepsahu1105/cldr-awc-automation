#!/usr/bin/python
"""Create or reuse a CCF DNS credential."""

DOCUMENTATION = r"""
---
module: ccf_dns_credential
short_description: Create or look up a CCF DNS credential
author: [Cloudera automation contributors]
description:
  - Create or reuse credentials for supported CCF DNS providers.
  - Look up a DNS credential from any provider without changing it.
  - Reuse fails if a requested setting cannot be verified in the CCF inventory.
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
    description: Exact credential name.
  action:
    type: str
    choices: [ensure, lookup]
    default: ensure
    description: Create or reuse a credential, or look up an existing credential from any provider.
  provider:
    type: str
    default: aws
    description: Provider for ensure; supports aws, cloudflare, pdns, rfc2136, azure and gcp.
  provider_config:
    type: dict
    description: Provider-specific CCF creation fields; may contain secrets and is not logged.
  domain:
    type: str
    required: true
    description: Exact DNS credential domain filter.
  zone_type:
    type: str
    choices: [public, private]
    description: Route 53 hosted-zone type, required for AWS ensure.
  use_lets_encrypt:
    type: bool
    description: Whether the DNS credential uses Let's Encrypt, required for ensure.
  hosted_zone_id:
    type: str
    description: Route 53 hosted-zone ID, required for creation.
  aws_region:
    type: str
    description: AWS region, required for creation.
  aws_access_key:
    type: str
    description: AWS access key ID used only for credential creation.
  aws_secret_key:
    type: str
    description: AWS secret access key used only for credential creation.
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
- cldr.automation.ccf_dns_credential:
    api_url: https://ccf.example.test
    organization_id: 7
    name: example-dns
    domain: example.test
    zone_type: private
    use_lets_encrypt: false
    token: "{{ ccf_token }}"
"""

RETURN = r"""
resource:
  description: Selected credential name and ID; lookup also includes the provider.
  returned: success
  type: dict
"""

from ansible_collections.cldr.automation.plugins.module_utils.ccf_resource import main


if __name__ == "__main__":
    main("dns")
