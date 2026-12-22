# CDK / CCF automation

An Ansible and shell **foundation**, not yet a complete end-to-end AWC
automation. It invokes a separately supplied `ccf-install` v2 container; it
does not implement CDK or require building Go code. No provider or live cluster
has been validated.

## What works

- Check local installer inputs, Docker and optional SSH inventory.
- Check explicitly inventoried Linux hosts directly over SSH, optionally
  requiring passwordless sudo, without Docker or cloud credentials.
- Run CCF installer config validation, plan, apply and status.
- Check readiness of nodes on an existing Kubernetes cluster.
- Inspect an existing CCF project by exact ID, organization and name over the
  public CCF API using robot-account credentials.

## Existing CCF project

To discover projects, copy `config/awc.env.example` to a private `awc.env`,
set the API URL, domain and either the user or robot credential pair, then run:

```sh
bash bin/cluster projects /private/path/awc.env
```

The matching `CCF_*` environment variables override file values, including
empty values. Provide sensitive values through the environment if preferred.
If the file contains credentials, restrict its permissions and keep it outside
version control.
The file is parsed as literal `KEY=value` assignments, not sourced as shell:
no substitutions or expansions are executed. Quote values containing spaces
or `#`. Additional uppercase settings may be present but are not yet used.
Use one credential method at a time; set `CCF_CA_FILE` to a trusted
PEM bundle for a private CA. The listing is read-only and requires access to
the public CCF projects API.

Copy `config/ccf.example.yml` to `config/ccf.local.yml`, set the CCF API URL,
organization ID, project ID and exact name, and optionally the CA bundle.
Supply the robot account credentials outside the configuration file:

```sh
export TAIKUN_ACCESS_KEY=... TAIKUN_SECRET_KEY=...
bash bin/cluster project config/ccf.local.yml
```

The read-only lookup uses HTTPS with certificate validation, does not follow
redirects, and fails if the returned identity or pagination is unexpected.
API permissions and an existing robot account are still required. This is
project metadata, not a complete cluster health assessment.

The installer selects its own default CDK stack, provider and stages from
`bootstrap.env`. It currently documents `openstack`, `aws`, `gce` and `azure`;
this wrapper does not establish that any of them work. The supplied CDK design
notes identify unresolved cloud-config and artifact issues. Existing-cluster
mode can be used with other infrastructure if it meets CCF's requirements.
SSH reachability alone does not provision Kubernetes on arbitrary hardware.
The supplied notes report the CDK artifact and template publication as
unresolved, CDK cloud configuration for AWS/GCE/Azure as incomplete, and CDK
scaling as unsupported. Check the actual installer release before relying on
these capabilities.

## Setup

Install Ansible, Docker and, for health checks, kubectl. Obtain a verified
`ccf-install` v2 image, registry access, a license and the installer's
`bootstrap.env` using the installer documentation. Keep those, the SSH keys,
cloud credentials, state, kubeconfig and Vault init file in a private directory
outside this project. Back them up securely; state contains secrets.

Copy `config/example.yml` to `config/local.yml`, set the absolute config
directory and image, and set `ccf_kubeconfig` for existing-cluster mode. For
new clusters, configure the stages, provider, credentials, networking and
template source in `bootstrap.env`; do not mount a kubeconfig unless needed.
The installer runs in Docker and sees the config directory at `/config`;
referenced files must also be accessible inside the container. `host` networking
is the documented installer example but is platform-dependent; validate Docker
networking and endpoint reachability on the actual controller.
For a custom CA, place the CA files in the private configuration directory and
set their installer paths to `/config/...`. Configure certificates, DNS and
email in `bootstrap.env`; the installer does not create DNS records. For an
existing cluster, review its issuer, Kyverno, OIDC and OpenBao settings before
applying: the installer can change existing-cluster behavior. The kubeconfig
must be self-contained or refer to files and authentication tools available
inside the container.

Set `ccf_stack: legacy` for a cluster created with the legacy stack; the flag
is passed on every installer operation. Never switch stacks for an existing
work directory. `ccf_stages` optionally selects `infra`, `k8s` and/or `ccf`
for validate, plan and apply; an empty list delegates selection to the
installer. Select a verified Docker platform when needed. Access to the
cluster's API load balancer, not just its bastion, is required.

The direct host checks do **not** install CDK. The installer container's CDK
driver requires its own infrastructure artifact and does not accept an
arbitrary inventory of pre-created hosts. A direct inventory-based CDK
bootstrap still requires a verified CLI/artifact and its complete invocation
and configuration contract; the supplied design notes leave those unresolved.

For host checks, provide any Ansible INI or YAML inventory with the intended
hosts and their SSH connection settings. For example, copy
`inventory/hosts.example.yml` to `inventory/local.yml` and set addresses and
SSH users. `hosts` checks every host in the supplied inventory and needs no
config file, Docker or cloud credentials. Set `ccf_require_sudo: true` in
inventory variables to check passwordless sudo. Verify host keys separately;
host key checking is enabled. The checks need Python on the targets and do not
install packages or change host configuration.

```sh
bash bin/cluster hosts inventory/local.yml
bash bin/cluster hosts inventory/hosts.ini
bash bin/cluster preflight config/local.yml inventory/local.yml
bash bin/cluster validate config/local.yml inventory/local.yml
bash bin/cluster plan config/local.yml inventory/local.yml
bash bin/cluster apply config/local.yml inventory/local.yml
bash bin/cluster status config/local.yml inventory/local.yml
bash bin/cluster health config/local.yml
```

The inventory argument is optional. Review the installer plan and target before
apply; apply requires typing `apply` in a terminal and passes `--yes` to the
installer. This does not provision prerequisite networks or create a Terraform
plan approval boundary. Installer output may contain sensitive operational
information; do not capture it in shared logs. The installer owns its state,
idempotency and stack compatibility; never mix legacy and CDK work directories.

## Not implemented

Prerequisite repository integration, mapping outputs to installer configuration,
native bare-metal/KVM/VMware/Nutanix provisioning, automatic robot-account
creation and local credential storage, profile and catalog reconciliation,
AWC installation, marketplace experiences, recovery, scaling and teardown are
not implemented. Do not use
this as an end-to-end deployment until those workflows and the relevant
provider integrations are implemented and tested. The AWS reference uses
[terraform-cldr-csk-prereqs-aws-deployer](https://github.com/kuldeepsahu1105/terraform-cldr-csk-prereqs-aws-deployer);
the reference does not establish equivalent Azure or GCP contracts.
