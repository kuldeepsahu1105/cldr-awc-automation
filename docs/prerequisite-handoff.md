# Optional prerequisite output handoff

This opt-in path produces deployer inputs before prerequisites exist and then
imports the deployed network into a CCF cloud credential. It never runs
Terraform, installs CCF, or changes the existing-infrastructure workflow. CCF
must be installed and reachable, with the required domain-admin bootstrap
credentials, **after** prerequisites and before `deploy-ccf-cluster-and-install-awc-app.yml`.
Cloud APIs are not queried by this handoff.

For the AWS E2E reference, the sequence is approved prerequisites, separately
rendered CCF bootstrap/profile and protected IAM credentials, CCF installation
(managed foundation or external CSK and kubeconfig), then CCF resources and
AWC. An optional AWS-only managed-foundation bootstrap renderer is described
in [CCF prerequisite chain](ccf-prerequisite-chain.md). Credential extraction
is not provided.
Importing a cloud credential is **not** CCF installation.
The installer-before-AWC playbook requires a reviewed bootstrap, license and
installer configuration; Terraform is still separately reviewed and applied.

Create one protected YAML environment file containing the prerequisite selection,
deployer root variables under `terraform`, and existing AWC provisioning
variables under `awc`. Shared identity, region and network fields are derived
into the deployer variables; conflicting or unknown root variables are rejected.
Set `create_vpc` or `create_vnet` explicitly. The examples show only some inputs;
`awc` must also contain the ordinary inputs required by
`playbooks/deploy-ccf-cluster-and-install-awc-app.yml`, including installation, DNS, certificate,
cluster and robot settings. CCF connection settings remain in `AWC_ENV_FILE`.
See `config/awc-provision.example.yml` and the CCF resource guide.

For AWS, set `EXTERNAL_CIDRS` in your private `awc.env` to the common
comma-separated list of restricted ingress CIDRs. The example defaults to the
provided Cloudera VPN egress addresses; replace them if your operators use
different sources. Pass the absolute path to `.artifacts/coepse/awc.env` under
the repository to the handoff commands, or set `AWC_ENV_FILE` to that path.
The handoff copies it to `bastion_ssh_allowed_cidrs`. An optional
`BASTION_SSH_ALLOWED_CIDRS` can narrow that list, but cannot include sources
outside it. Conflicting YAML values and world-open CIDRs are rejected.
Exported values override file values, including when empty. An empty specific
value falls back to the common list; if both are empty, YAML is unchanged.
This input controls the deployer's bastion SSH/HTTPS rules, not its separate
ACME HTTP rule. Other ingress is not automatically covered.

### Public certificates and port 80

The reference's shared Let's Encrypt flow uses cert-manager **DNS-01**: it
proves domain control with a public `_acme-challenge` TXT record. A publicly
trusted certificate does not require public inbound port 80 for DNS-01. The
DNS provider and credentials must support the solver, the public zone must be
delegated correctly, and the TXT record must be visible to the CA. Verify the
actual issuer's solver in the deployed cluster; installing the cert-manager
Helm chart alone does not determine the challenge type.

HTTP-01 is different: the CA must reach the challenge endpoint on port 80
for every validation and renewal. Limiting port 80 to the common CIDRs may
prevent validation because the CA's validation sources may not be in that
list. Opening port 80 to the internet exposes the listening endpoint to
scanning and attacks; the rule alone does not guarantee that only ACME paths
are reachable. Prefer DNS-01 with least-privilege DNS credentials and no
public port 80. If HTTP-01 is required, use a dedicated, minimally exposed
challenge endpoint and assess its public ingress separately; temporary
opening must also be repeated for renewal.

The current AWS prerequisite deployer hardcodes a separate bastion port 80
rule to `0.0.0.0/0`, regardless of the CIDR setting. Bastion creation through
this handoff remains blocked. Do not use the unmodified deployer to create
that bastion under the no-world-open-ingress requirement.

An independent AWS-only module can add TCP port 80 to a **separately
identified existing security group**; it is disabled by default and uses
only the common `EXTERNAL_CIDRS` when prepared as shown. It does not fix
the deployer's bastion, configure cert-manager or a listener, or inspect or
remove unmanaged rules. It does not support Azure, GCP or on-premises
firewalls. Independently verify the account, region, security group, attached
endpoint and all existing ingress before applying:

```sh
# Omit --enable-http-ingress to prepare the default with no port 80 rule.
python3 scripts/prepare-aws-acme-http-ingress.py \
  --ingress-env-file "$PWD/.artifacts/coepse/awc.env" --security-group-id sg-0123456789abcdef0 \
  --destination "$PWD/.artifacts/coepse/acme-http.tfvars.json" --enable-http-ingress
terraform -chdir=terraform/aws-acme-http-ingress init
terraform -chdir=terraform/aws-acme-http-ingress plan \
  -var-file="$PWD/.artifacts/coepse/acme-http.tfvars.json" -out="$PWD/.artifacts/coepse/acme-http.tfplan"
```

Review the saved plan and state identity before any authorized apply. Existing
Terraform state must be isolated per environment. Turning the option off
plans deletion of rules previously created by this module; it does not remove
rules created elsewhere. This module cannot establish that DNS-01 is
configured or that HTTP-01 will work from the restricted sources.

AWS example:

```yaml
prerequisites:
  provider: aws
  account_id: "123456789012"
  region: us-east-1
  private_subnet_names: [demo-csk-private-01]
  public_subnet_names: []
  private_only: true
  az_count: 1
  ip_mode: Ipv4
terraform:
  prefix: demo
  create_vpc: true
  # Review other deployer settings, including network CIDRs and DNS.
awc:
  awc_deployment_method: helm
  # Include the remaining AWC settings here.
```

Azure example (keys refer to deployer output map keys, not subnet names):

```yaml
prerequisites:
  provider: azure
  subscription_id: "subscription-id"
  tenant_id: "tenant-id"
  resource_group: example-rg
  vnet_name: example-vnet
  region: eastus
  subnet_keys: [workers]
  az_count: 1
  ip_mode: Ipv4
  azure_client_id: "{{ lookup('env', 'AZURE_CLIENT_ID') }}"
  azure_client_secret: "{{ lookup('env', 'AZURE_CLIENT_SECRET') }}"
terraform:
  prefix: demo
  create_vnet: true
  private_subnets:
    workers: {address_prefixes: ["10.42.1.0/24"]}
    workers2: {address_prefixes: ["10.42.2.0/24"]}
  public_subnets: {}
awc:
  awc_deployment_method: helm
  # Include the remaining AWC settings here.
```

GCP example:

```yaml
prerequisites:
  provider: gcp
  project_id: example-project
  network_name: demo-vpc
  region: us-east1
  subnet_keys: [workers]
  az_count: 1
  ip_mode: Ipv4
terraform:
  prefix: demo
  create_vpc: true
  subnets:
    workers: {cidr: "10.40.0.0/20"}
awc:
  awc_deployment_method: helm
  # Choose exactly one of these protected credential sources:
  ccf_cloud_gcp_service_account_json: "{{ (lookup('ansible.builtin.file', lookup('env', 'PWD') ~ '/.artifacts/coepse/secrets/gcp-bundle.json') | from_json).credential.private_key_json }}"
  # ccf_cloud_gcp_service_account_file: "{{ lookup('env', 'PWD') }}/.artifacts/coepse/secrets/service-account.json"
  # Include the remaining AWC settings here.
```

The subnet examples are illustrative, not approved deployment configurations.
Selected AWS names must match the deployer's configured explicit names or its
default `<prefix>-csk-private-01` / `<prefix>-csk-public-01` names. Public
selection requires `create_public_subnet: true`. With explicit
`terraform.private_subnets` or `terraform.public_subnets`, select each
entry's `name`: the deployer sets that as the subnet's `Name` tag and exposes
it as `name` in the corresponding root output. Duplicate names are rejected.
AWS deployer reuse can reuse
a VPC, but it **creates** its subnet resources and cannot adopt existing subnet
IDs. For an existing VPC set `create_vpc: false`, `vpc_id`, and choose either
`private_subnet_ids` and `public_subnet_ids` (both required, even if empty), or
the corresponding `*_subnet_names`. The IDs must match deployer output.
The original post-deployment ID-only contract without `terraform` remains valid.

## Optional DNS output mapping

DNS and certificate providers remain independent of the cluster cloud. To use
the **same deployer's own** zone for a DNS credential, explicitly add one of
these top-level selections:

```yaml
# AWS only; DNS region is selected independently of the cluster region.
dns: {provider: aws, zone: public, domain: ccf.example.test, region: us-east-1}
```

```yaml
# Azure only; currently only public_dns_zone_id/public_dns_zone_name are mapped.
dns: {provider: azure, zone: public, domain: ccf.example.test}
```

```yaml
# GCP only; public or private selects that key in ccf_dns_zones.
dns: {provider: gcp, zone: private, domain: ccf.example.test}
```

Set `awc.ccf_dns_credential_name` and boolean `awc.ccf_dns_use_lets_encrypt`
explicitly. Supply DNS authentication independently through the supported
`awc.ccf_dns_provider_config` and protected sources, or AWS environment keys;
the adapter never selects secret or workload-identity authentication and does
not verify federation, permissions or DNS delegation. AWS maps the matching
zone ID, zone type, domain and explicit DNS region. GCP maps the domain and
zone project. Azure matches the public zone resource ID, subscription, resource
group and domain, then maps domain, tenant, subscription and resource group.
The CCF provider contracts do not expose Azure or GCP zone IDs or zone
visibility as DNS credential inputs, so they are not sent. Conflicting AWC
DNS settings fail closed. For an existing DNS credential or a different DNS
provider, omit `dns` and configure the normal independent lookup or ensure
workflow; this adapter cannot consume a second deployer's DNS output.

## Plan, approval and handoff

With Python, PyYAML (provided by Ansible), and a reviewed checkout of the matching
deployer, run this from the automation repository root and keep `AUTOMATION_ROOT`
set when changing to the deployer directory:

```bash
export AUTOMATION_ROOT="$PWD"
umask 077
mkdir -p "$AUTOMATION_ROOT/.artifacts/coepse"
python3 "$AUTOMATION_ROOT/scripts/prepare-prerequisite-handoff.py" \
  --stage terraform --environment "$AUTOMATION_ROOT/.artifacts/coepse/environment.yml" \
  --ingress-env-file "$AUTOMATION_ROOT/.artifacts/coepse/awc.env" \
  --destination "$AUTOMATION_ROOT/.artifacts/coepse/prereqs.tfvars.json"
```

In the intended deployer root, initialize the intended backend and select and
independently verify the account, region, workspace, state and provider
credentials. Review all variables, defaults, DNS delegation, network, IAM,
cost and plan effects. Terraform may also load automatic variable files or
environment variables; ensure none conflicts with the reviewed input. The
adapter sets `enable_hosted_ccf_registration` to false: CCF comes later.
Create a saved plan and inspect it securely, for example:

```bash
terraform plan -var-file="$AUTOMATION_ROOT/.artifacts/coepse/prereqs.tfvars.json" -out="$AUTOMATION_ROOT/.artifacts/coepse/prereqs.tfplan"
terraform show "$AUTOMATION_ROOT/.artifacts/coepse/prereqs.tfplan"
terraform show -json "$AUTOMATION_ROOT/.artifacts/coepse/prereqs.tfplan" | python3 "$AUTOMATION_ROOT/scripts/check-terraform-plan.py" -
```

Only after explicit approval, apply that **exact** saved plan using the same
backend, workspace, credentials and reviewed deployer revision:

```bash
terraform apply "$AUTOMATION_ROOT/.artifacts/coepse/prereqs.tfplan"
```

The adapter never performs this apply. The plan check covers only its supported
AWS security-group resource forms, not externally managed rules, live drift or
other provider resources. Independently verify the effective security groups,
bastion ingress, provider account, region and network membership; a private IP
does not prove security-group ingress is restricted. Keep the
environment YAML and generated tfvars unchanged across both stages and verify
they correspond to the applied plan; the adapter does not bind or authenticate
the plan, YAML, outputs or state. For a newly
created AWS VPC, independently verify its actual ID and confirm account, region,
and state identity; pass that ID and explicit confirmation to the handoff.
From the same deployer root, backend and workspace, run:

```bash
set -o pipefail
terraform output -json | python3 "$AUTOMATION_ROOT/scripts/prepare-prerequisite-handoff.py" \
  --environment "$AUTOMATION_ROOT/.artifacts/coepse/environment.yml" \
  --destination "$AUTOMATION_ROOT/.artifacts/coepse/new-awc-vars.json" \
  --verified-aws-vpc-id vpc-VERIFIED --confirm-aws-state-identity
```

For Azure, GCP, or AWS with `vpc_id` already specified, omit both AWS
confirmation options. The command validates Terraform configuration again and
matches selected output identities and names. The AWS confirmation is an
operator attestation, not an AWS API check. Do not use any output file if the
pipeline fails, even if it exists. Install and configure CCF separately before
running the AWC workflow.

The destination must not exist; it is created mode 0600. A write failure may
leave a partial file requiring explicit cleanup. It combines `awc`
with the selected, validated non-secret outputs and the cloud credential
settings, with import mode and `awc_cloud_credential_action: ensure`. Generated
fields cannot also be supplied under `awc`. Inspect the file securely, then
run the existing `playbooks/deploy-ccf-cluster-and-install-awc-app.yml` with
`ansible-playbook -i inventory/hosts.yml playbooks/deploy-ccf-cluster-and-install-awc-app.yml -e @"$AUTOMATION_ROOT/.artifacts/coepse/new-awc-vars.json"`
from this repository. Domain-admin bootstrap and the ordinary CCF and AWC
credentials and settings are still required. This creates or reuses a CCF
cloud credential referencing the prerequisites, not the network resources.

**Secrets:** Terraform output streams, saved plans, state, the environment and generated vars
may contain secrets; use a trusted controller and private directories, avoid
shell tracing, and do not commit, print or publish them. Unselected Terraform
outputs are not copied. The tool never reads credential bundles or provisions
credentials. Supply AWS `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in the
controller environment. For Azure, explicitly provide protected client ID and
secret values or the illustrated Ansible environment lookups; the deployer's
credential bundle has `identity.client_id` and `identity.client_secret` but is
not loaded automatically. For GCP, explicitly provide either a protected raw
service-account JSON file or the raw JSON string via
`ccf_cloud_gcp_service_account_json`, but not both. The deployer bundle's
`credential.private_key_json` is a JSON *string*, and the bundle itself is not
a raw service-account file. The shown Ansible lookup explicitly reads that
field during provisioning; the adapter never reads the bundle itself.
Protect the bundle and controller process. Use protected variables or secret lookups for
other AWC secrets. The YAML parser does not decrypt Ansible Vault tags.
Terraform variables do not evaluate Ansible templates. Use your deployer's
supported protected authentication sources, or protected literal values when
necessary; any included literal will be copied into the private tfvars file.

The allowed root variable names and naming rules match the supplied deployer
checkout commits: AWS `4a7a6df62c25c6d4373b9ab9f028d569918f345e`, Azure
`9155753d0ce7b4a4dab9a3e95c63dfdfe08745d0`, and GCP
`ee499bc1e0f81b40447b88f903273f466d88732c`. Newer revisions may differ,
including in supported variables, security and operational behavior. In
particular, the supplied AWS checkout opens bastion port 80 to all IPv4
addresses even in SSM-only mode. The handoff therefore forces
`create_bastion: false` and rejects `true` for that contract. It rejects
explicit world-open IPv4 and IPv6 bastion ingress CIDRs even when the bastion
is disabled; egress is not restricted by this check. Use a separately reviewed
safe bastion implementation if needed. Do not downgrade an existing deployment to match this
adapter. Verify the actual checkout, local changes and security posture before
planning; other revisions need separate contract validation. The adapter is
not a full Terraform type, validation, drift, or policy checker.

**Checks and gaps:** Azure subscription, tenant, resource group, VNet and
subnet IDs are matched. GCP project, network name, subnet project and region
are matched; a different shared-VPC host project is rejected because the CCF
handoff contract does not establish how to represent it. AWS VPC and selected
subnet IDs are matched against output, but AWS account and region are operator
attestations: root outputs do not establish them. Azure region also is an
operator attestation. IDs alone do not prove AWS or GCP subnet-to-network
membership; independently verify it and account, region, deployed state,
access, DNS delegation and permissions before provisioning. Apart from the
explicit DNS output mapping above, the handoff does not select EFS,
certificates or identities; configure those independently. It does not validate network reachability, provider permissions,
availability zones, IP mode or live end-to-end behavior.

CCF may not return imported subnet and other settings on credential lookup.
The existing module intentionally fails reuse when requested settings cannot
be verified; this handoff does not bypass that protection. Provider secrets
are write-only in CCF and are not verified or rotated on reuse.
