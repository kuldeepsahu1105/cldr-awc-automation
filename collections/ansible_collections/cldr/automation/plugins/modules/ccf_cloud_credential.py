#!/usr/bin/python
"""Create or reuse a supported CCF cloud credential."""

DOCUMENTATION = r"""
---
module: ccf_cloud_credential
short_description: Create or reuse a CCF cloud credential
author: [Cloudera automation contributors]
description:
  - Create or reuse supported AWS, Azure, GCP or Cloudera Cloud Core credentials.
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
  provider:
    type: str
    default: aws
    description: Cloud provider; supported values are aws, azure, gcp and ccc (CloudCore).
  provider_config:
    type: dict
    description: Azure, GCP or CCC API fields, including secrets; never logged.
  gcp_service_account_file:
    type: path
    description: GCP service-account JSON file; mutually exclusive with O(gcp_service_account_json).
  gcp_service_account_json:
    type: str
    description: GCP service-account JSON content; mutually exclusive with O(gcp_service_account_file).
  aws_region:
    type: str
    description: AWS region, required for AWS.
  vpc_id:
    type: str
    description: Imported AWS VPC ID, required for AWS import mode.
  vpc_mode:
    type: str
    choices: [Create, Import]
    default: Import
    description: Create an AWS VPC or import an existing one.
  aws_access_key:
    type: str
    description: AWS access key ID used only for credential creation.
  aws_secret_key:
    type: str
    description: AWS secret access key used only for credential creation.
  subnets:
    type: list
    elements: dict
    description: Imported AWS VPC subnets, required for import-mode creation.
    suboptions:
      awsSubnetId:
        type: str
        required: true
        description: AWS subnet ID.
      subnetType:
        type: str
        required: true
        choices: [Private, Public]
        description: CCF subnet access level.
  private_only:
    type: bool
    description: Private-only setting, required for creation.
  efs_id:
    type: str
    description: EFS ID, or an empty string to require EFS disabled.
  ip_mode:
    type: str
    choices: [Ipv4, DualStack]
    description: Imported VPC IP mode, required for creation.
  az_count:
    type: int
    description: Availability-zone count, required for creation.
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
- cldr.automation.ccf_cloud_credential:
    api_url: https://ccf.example.test
    organization_id: 7
    name: example-aws
    aws_region: us-east-1
    vpc_id: vpc-example
    token: "{{ ccf_token }}"
"""

RETURN = r"""
resource:
  description: Selected credential name and ID.
  returned: success
  type: dict
"""

from ansible_collections.cldr.automation.plugins.module_utils.ccf_resource import main


if __name__ == "__main__":
    main("cloud")
