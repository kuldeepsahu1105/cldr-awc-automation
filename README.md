# AWC on CCF automation

Ansible-first automation, with shell entry points, for CCF and AWC. The goal is to support
bare metal, virtualized infrastructure and cloud providers through CCF APIs
and SSH, without tying the workflow to a particular provider.

The current starting point is an **existing CCF installation**. A CCF
installation layer based on CDK is planned for when CDK is available and its
installation contract can be verified.

> [!IMPORTANT]
> This is a **foundation, not an end-to-end deployment**. Project and cluster
> cluster creation, catalog reconciliation, and AWC installation are not implemented.
> Existing operations have mock API coverage but have not been validated
> against a live CCF installation or infrastructure provider.

[Quick start](#quick-start) · [Configuration](#configuration) ·
[CCF workflows](#ccf-workflows) · [Command reference](#command-reference) ·
[Optional CCF installer](#optional-ccf-installer) · [Limitations](#not-implemented)

## Approach

The intended workflows have independent starting points:

1. Deploy and configure data services on an existing AWC.
2. Deploy and configure AWC on an existing CCF.
3. Install and configure CCF on an existing CDK cluster.
4. Install CDK and CCF on existing machines or virtual machines.
5. Integrate LDAP, OIDC, SSO or Keycloak with an existing CCF and/or AWC.

Ansible is intended to implement these workflows; shell commands provide entry
points. The CCF API and SSH are common interfaces, while actual infrastructure
support depends on the capabilities and credentials available in the target
environment. SSH access alone does not provision infrastructure. These are
goals, not currently completed workflows; the CDK-based layers depend on CDK
being available and its integration contract being verified.

Bare metal, KVM, VMware, Nutanix, OpenStack, hyperscalers and sovereign clouds
are target environments, not a verified support matrix. The future CDK-based
CCF installation layer is separate from the current existing-CCF workflow.

The administration scope also includes projects, virtual machines, quotas,
users, groups and permissions; access, standalone, DNS, certificate and
Kubernetes profiles; and catalogs, OCI repositories, flavors and applications.
These operations are intended to be repeatable and safe to rerun. Their
implementation status is limited to the workflows listed below; the rest are
not yet available.

## What works today

| Workflow | Available interface | Effect |
|---|---|---|
| List accessible CCF projects | `./ccf projects` | Read-only |
| Discover domain and organization | `./ccf context` | Read-only |
| Reconcile an access profile and SSH user | `./ccf access-profile` | Creates or updates CCF resources |
| Create or reuse a robot account | `./ccf robot` | May create a CCF robot and local credentials |
| Create or reuse a project | `./ccf ensure-project` | May create a CCF project; does not create its cluster |
| Check hosts or an exact project | `bin/cluster` | See [additional checks](#additional-checks) |

`./awc` is reserved for future AWC operations. Resource commands and menu
actions may change CCF; the project-listing and context commands are read-only.

## Quick start

Run commands from the repository root on the Ansible controller.

### 1. Install prerequisites

You need Python 3, Ansible, network access to an existing CCF API, and a CCF
account or robot with permissions for the operations you run. The controller
must trust the CCF TLS certificate.

```sh
git clone https://github.com/kuldeepsahu1105/cldr-awc-automation.git
cd cldr-awc-automation
python3 -m venv .venv
source .venv/bin/activate
pip install ansible-core
```

### 2. Configure once

```sh
cp config/awc.env.example config/awc.env
chmod 600 config/awc.env
```

Edit `config/awc.env` and set `CCF_API_URL`, `CCF_DOMAIN`, and **exactly one**
complete credential pair: `CCF_EMAIL` and `CCF_PASSWORD`, or
`CCF_ACCESS_KEY` and `CCF_SECRET_KEY`. Set `CCF_CA_FILE` to a trusted PEM
bundle if needed. If multiple organizations exist, set `CCF_ORGANIZATION` to
the exact name for workflows that select an organization.

For resource creation, also set `PREFIX` and review the
[workflow-specific settings](#ccf-workflows). Keep populated config files and
credentials private; do not commit them.

### 3. Verify access

```sh
./ccf projects
./ccf context
```

These commands authenticate, validate TLS and read CCF metadata; they do not
create resources. Alternatively, run `./ccf` for the interactive menu.

### 4. Run a resource workflow when needed

After reviewing the permissions and settings below, run the desired resource
workflow. None runs automatically as part of the read-only commands.

## Configuration

| Setting | Purpose |
|---|---|
| `CCF_API_URL`, `CCF_DOMAIN` | HTTPS API endpoint and CCF domain |
| `CCF_EMAIL`, `CCF_PASSWORD` | User login; required to create or reuse a robot |
| `CCF_ACCESS_KEY`, `CCF_SECRET_KEY` | Existing robot credentials; alternative to user login |
| `CCF_ORGANIZATION` | Exact organization name when selection would be ambiguous |
| `CCF_CA_FILE` | Optional trusted PEM bundle for the CCF endpoint |
| `PREFIX` | Common 4–10 character lowercase resource prefix |
| `CCF_ACCESS_PROFILE_NAME`, `CCF_SSH_USER` | Optional access-profile and SSH-user names |
| `CCF_SSH_PUBLIC_KEY` or `CCF_SSH_PUBLIC_KEY_FILE` | Exactly one public key input for the access profile |
| `CCF_ROBOT_NAME`, `CCF_ROBOT_SCOPES`, `CCF_ROBOT_CREDENTIAL_DIR` | Optional robot name, scopes and private credential directory |
| `CCF_CLOUD_CREDENTIAL_NAME` | Exact name of an existing CCF cloud credential for project creation |
| `CCF_PROJECT_NAME` | Optional project name; otherwise derived from `PREFIX` |

`config/awc.env.example` documents the defaults. Matching environment
variables, including `PREFIX`, override file values, even when empty. Values
are parsed as literal assignments, **not sourced or shell-expanded**; quote
values containing spaces or `#` and use full paths rather than `~` in the
file. You can supply secrets through environment variables instead.

The `./ccf` commands and the CCF workflow playbooks below use
`config/awc.env` automatically. To use a different file for a session, set
`AWC_ENV_FILE` in the environment. Direct Ansible invocations also accept
`CCF_AUTOMATION_ENV_FILE`, which takes precedence. The lower-level
`bin/cluster` checks and installer use their own configuration as described
below.

## CCF workflows

### Discover domain and organization

```sh
./ccf context
# Equivalent direct Ansible invocation:
ansible-playbook -i inventory/hosts.yml playbooks/ccf-context.yml
```

The playbook selects the authenticated domain and one organization. It stops
on missing or ambiguous matches; set `CCF_ORGANIZATION` if necessary.

### Create or update an access profile

Set `PREFIX` (or `CCF_ACCESS_PROFILE_NAME`) and exactly one of
`CCF_SSH_PUBLIC_KEY` or `CCF_SSH_PUBLIC_KEY_FILE`, then run:

```sh
./ccf access-profile
# Equivalent direct Ansible invocation:
ansible-playbook -i inventory/hosts.yml playbooks/ccf-access-profile.yml
```

The default profile is `<PREFIX>-awc-node-ssh` and the default user is
`awcadmin`. The playbook creates a missing profile or reconciles the named
SSH user in an existing unlocked profile. It rejects ambiguous or locked
matches, verifies the result, and makes no API writes when already in the
desired state. It does not modify the default profile unless explicitly
selected. Ansible check mode is not supported.

### Create or reuse a robot account

Configure CCF **email and password** and run:

```sh
./ccf robot
# Equivalent direct Ansible invocation:
ansible-playbook -i inventory/hosts.yml playbooks/ccf-robot-user.yml
```

The default name is `<PREFIX>-awc-robot`, or a domain-derived name if
`PREFIX` is empty. Numeric-leading prefixes use `awc-<PREFIX>-robot`.
Override the name with `CCF_ROBOT_NAME` if necessary.

> [!WARNING]
> New robots receive **all available CCF scopes by default**, following the
> reference workflow. Set `CCF_ROBOT_SCOPES` to a comma-separated list before
> running the playbook if fewer privileges are appropriate.

One-time keys are saved on the controller in
`~/.local/share/cldr-awc-automation/credentials/` by default, using a private
directory and files. `CCF_ROBOT_CREDENTIAL_DIR` can select an absolute path.
Back up the keys securely. They are not automatically inserted into `awc.env`.
If remote and local state disagree or creation was interrupted, the playbook
stops rather than regenerating keys. Inspect the CCF robot, credential file
and pending marker before resolving the situation manually. Ansible check mode
is not supported.

### Create or reuse a project

Set `PREFIX` (or both `CCF_PROJECT_NAME` and `CCF_ACCESS_PROFILE_NAME`) and
set `CCF_CLOUD_CREDENTIAL_NAME` to the exact name reported by CCF. Create the
access profile first, then run:

```sh
./ccf ensure-project
```

The project name defaults to `<PREFIX>-awc` (or `awc-<PREFIX>` for a
numeric-leading prefix). The playbook selects an existing cloud credential in
the chosen organization through the CCF API, without assuming its provider.
It creates the project with monitoring and the selected access profile, or
reuses an existing project only if its cloud-credential association matches.
Existing project settings, including the access profile, are not changed or
verified. This creates a **project only**; flavor binding, nodes, cluster
deployment and kubeconfig are not implemented. Check mode is not supported.

## Command reference

| Command | Purpose |
|---|---|
| `./ccf` or `make menu` | Open the interactive CCF menu |
| `./ccf projects` or `make projects` | List accessible projects |
| `./ccf context` or `make context` | Discover the domain and organization |
| `./ccf access-profile` | Create or reconcile the SSH access profile |
| `./ccf robot` | Create or reuse a robot and local credentials |
| `./ccf ensure-project` | Create or reuse a CCF project |
| `./ccf --help` or `make help` | Show available wrapper commands |
| `make test` | Run local automated tests |

The reference `ccf-resource-creation.yml`, `awc-install-catalog.yml` and
`awc-install-helm.yml` workflows inform future work; they are not implemented
in this repository. Route 53 is also planned as an optional DNS integration,
independent of where the cluster runs.

## Additional checks

The existing lower-level `bin/cluster` commands also check SSH hosts,
Kubernetes readiness, and an exact CCF project identity. They are separate
from the `awc.env` workflow and are not an AWC deployment pipeline.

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

## Optional: CCF installer

This is an experimental wrapper around a separately supplied installer, not
the planned CDK-based installation layer or part of the current existing-CCF
workflow. Its installer, provider integrations and target environments have
not been validated here. The future CDK layer will be addressed when CDK is
available.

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
native bare-metal/KVM/VMware/Nutanix provisioning, CCF cluster creation,
other profiles, catalog reconciliation, AWC installation,
marketplace experiences, recovery, scaling and teardown are not implemented.
The access-profile and robot-account playbooks described above are available,
but do not constitute an end-to-end deployment. Do not use this as one until
the required workflows and provider integrations are implemented and tested.
The AWS reference uses
[terraform-cldr-csk-prereqs-aws-deployer](https://github.com/kuldeepsahu1105/terraform-cldr-csk-prereqs-aws-deployer);
the reference does not establish equivalent Azure or GCP contracts.

### Future infrastructure reference

The [Taikun Terraform provider](https://github.com/itera-io/terraform-provider-taikun)
and its [Terraform Registry documentation](https://registry.terraform.io/providers/itera-io/taikun/latest)
are references for future CCF resource and infrastructure automation. They are
not integrated or validated by this project; verify supported resources and
provider compatibility before using them.
