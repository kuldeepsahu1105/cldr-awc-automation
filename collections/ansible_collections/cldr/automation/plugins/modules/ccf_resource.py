#!/usr/bin/python
"""Compatibility entry point for CCF resource reconciliation."""

DOCUMENTATION = r"""
---
module: ccf_resource
short_description: Reconcile a CCF certificate, DNS or cloud resource
author: [Cloudera automation contributors]
description:
  - Compatibility entry point; prefer the resource-specific modules.
options:
  api_url:
    type: str
    required: true
    description: HTTPS origin of the CCF API.
  organization_id:
    type: int
    required: true
    description: Owning organization ID.
  resource:
    type: str
    choices: [certificate, dns, cloud]
    required: true
    description: Resource type.
  name:
    type: str
    required: true
    description: Exact resource name.
  issuer_mode:
    type: str
    description: Certificate issuer type; lookup accepts any reported issuer.
  provider:
    type: str
    default: aws
    description: DNS or cloud provider for ensure.
  provider_config:
    type: dict
    description: DNS, certificate or cloud provider fields; may contain secrets and is not logged.
  gcp_service_account_file:
    type: path
    description: GCP service-account JSON file for cloud credential creation.
  gcp_service_account_json:
    type: str
    description: GCP service-account JSON content; mutually exclusive with the file option.
  acme_email:
    type: str
    description: Let's Encrypt account email.
  acme_server:
    type: str
    choices: [production, staging]
    description: Let's Encrypt server environment; defaults to production for ensure.
  trust_bundle:
    type: list
    elements: dict
    description: Operator-approved PEM CA certificates; required for Let's Encrypt ensure.
    suboptions:
      name:
        type: str
        required: true
        description: Unique trust bundle entry name.
      pem_bundle:
        type: str
        required: true
        description: PEM certificate bundle, containing only certificates.
  action:
    type: str
    choices: [ensure, lookup]
    default: ensure
    description: DNS or certificate ensure or lookup; cloud supports ensure only.
  domain:
    type: str
    description: DNS domain filter.
  zone_type:
    type: str
    choices: [public, private]
    description: Route 53 hosted-zone type.
  use_lets_encrypt:
    type: bool
    description: Whether the DNS credential uses Let's Encrypt.
  hosted_zone_id:
    type: str
    description: Route 53 hosted-zone ID.
  aws_region:
    type: str
    description: AWS region.
  aws_access_key:
    type: str
    description: AWS access key ID used only for creation.
  aws_secret_key:
    type: str
    description: AWS secret access key used only for creation.
  vpc_id:
    type: str
    description: Imported VPC ID.
  vpc_mode:
    type: str
    choices: [Create, Import]
    default: Import
    description: Create or import an AWS VPC.
  subnets:
    type: list
    elements: dict
    description: Imported VPC subnets.
    suboptions:
      awsSubnetId:
        type: str
        required: true
        description: AWS subnet ID.
      subnetType:
        type: str
        choices: [Private, Public]
        required: true
        description: CCF subnet access level.
  private_only:
    type: bool
    description: Private-only setting.
  efs_id:
    type: str
    description: EFS ID, or an empty string to require EFS disabled.
  ip_mode:
    type: str
    choices: [Ipv4, DualStack]
    description: Imported VPC IP mode.
  az_count:
    type: int
    description: Availability-zone count.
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
- cldr.automation.ccf_resource:
    api_url: https://ccf.example.test
    organization_id: 7
    resource: certificate
    name: internal-ca
    issuer_mode: self-signed
    token: "{{ ccf_token }}"
"""

RETURN = r"""
resource:
  description: Selected resource name and ID.
  returned: success
  type: dict
"""

from ansible_collections.cldr.automation.plugins.module_utils.ccf_resource import main


if __name__ == "__main__":
    main()
