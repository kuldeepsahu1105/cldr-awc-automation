# AWS infrastructure identity

This optional, standalone Terraform root creates an AWS IAM policy for an AWC
infrastructure credential. It does not configure DNS, certificates, or storage:
their providers and credentials are selected independently. For Route 53, see
`../aws-dns`. Non-AWS deployments do not need this root.

Supply `name_prefix` and `policy_json`, for example via a private `.tfvars`
file using `policy_json = file("reviewed-awc-policy.json")`. The policy must be
reviewed against the AWC release, enabled features, and AWS account. This module
does **not** provide the broad reference policy; use the authoritative product
permissions and your organization's boundaries. The resulting policy is not
attached by default; attach its `policy_arn` to an appropriate existing role, or
set `create_iam_user = true`. Only set `create_access_key = true` when a
long-lived key is required. Key outputs are sensitive but are still stored in
Terraform state; protect the state and any plan files, restrict access, and
rotate and revoke keys according to your security policy.

Configure the AWS provider using the normal Terraform/AWS credential chain and
select the intended account and region explicitly. Run `terraform init` and
review `terraform plan` before any separately authorized apply. Import existing
resources before managing them; do not assume matching names imply ownership.
The DNS reference's private-zone/VPC workflow was commented out and is not
implemented here.
