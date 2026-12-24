# CCF and AWC operations reference

This detailed reference accompanies the [main runbook](../README.md). Workflows
are being updated; check the current playbook and example configuration before
running a command.

Run CCF operations with Ansible, directly or through `./ccf`. Workflows use the
CCF API rather than assuming a particular infrastructure provider.

> [!IMPORTANT]
> CCF workflows require an **existing CCF**. The data-service workflow requires
> an existing AWC. Helm installation and SSH-based shared services have not been
> validated in a live environment. The existing-CCF-to-AWC path is implemented,
> but complete infrastructure-to-data-service provisioning is not.
> `docker-private.infra.cloudera.com` is reachable through the Cloudera VPN.
> Its environments use a resolver-based VPC without NAT or an internet gateway
> and are consequently not internet-accessible by default. This is deployment
> context, not an additional validation or restriction imposed by these tools.

[Get started](#get-started) · [Configuration](#configuration) ·
[CCF workflows](#ccf-workflows) · [Commands](#command-reference) ·
[Experimental installer](#optional-ccf-installer)

## Intended workflows

The intended workflows have independent starting points:

1. Deploy and configure data services on an existing AWC.
2. Deploy and configure AWC on an existing CCF.
3. Install and configure CCF on an existing CDK cluster.
4. Install CDK and CCF on existing machines or virtual machines.
5. Integrate LDAP, OIDC, SSO or Keycloak with an existing CCF and/or AWC.

These remain goals; only parts of them are implemented. The CDK-based installation layers
depend on CDK being available and its integration contract being verified.
Bare metal, KVM, VMware, Nutanix, OpenStack, hyperscalers and sovereign clouds
are target environments, not a verified support matrix. SSH access alone does
not provision infrastructure.

Ansible is intended to implement these workflows, with shell entry points.
The CCF API and SSH are common interfaces, but support depends on the target
environment. The future CDK-based CCF installation layer is separate from the
current existing-CCF workflow.

The intended administration scope also includes projects, virtual machines,
quotas, users, groups and permissions; access, standalone, DNS, certificate
and Kubernetes profiles; and catalogs, OCI repositories, flavors and
applications. These operations are intended to be repeatable and safe to rerun.
See [remaining limitations](#remaining-limitations) for current gaps.

CCF resource provisioning is separate from cluster provisioning: profiles,
credentials and other CCF resources are managed independently of creating
a cluster. The intended AWC workflow also orchestrates its CCF prerequisites,
including the project, access profile, catalog, applications and OCI repository
as needed. AWC and shared-services deployments normally create their own CCF
projects, while also supporting reuse. Not all resource types or orchestration
are implemented yet.

CCF domain-admin credentials bootstrap the robot account; subsequent operations
can use either robot or domain-admin credentials. Bootstrap and post-bootstrap
work should also be runnable separately.

The shared-services playbooks target identity and NFS on existing SSH-accessible
hosts. Shared-project and VM provisioning is under development. The identity
playbook uses supplied certificates. Optional Terraform utilities cover AWS
DNS prerequisites.

## Get started

### 1. Prepare the controller

Install Python 3 and Ansible on a machine that can reach CCF over HTTPS:

```sh
git clone https://github.com/kuldeepsahu1105/cldr-awc-automation.git
cd cldr-awc-automation
python3 -m venv .venv
source .venv/bin/activate
pip install ansible-core
```

### 2. Configure CCF access

```sh
cp config/awc.env.example config/awc.env
chmod 600 config/awc.env
```

In `config/awc.env`, set `CCF_API_URL`, `CCF_DOMAIN`, `PREFIX`, and exactly one
complete credential pair: `CCF_EMAIL`/`CCF_PASSWORD` or
`CCF_ACCESS_KEY`/`CCF_SECRET_KEY`. Set
`CCF_CA_FILE` for a private CA and `CCF_ORGANIZATION` if your account has
multiple organizations. Keep this file private.

### 3. Choose a workflow

For the single-file existing-CCF-to-AWC flow, start with
[`config/install.example.yml`](../config/install.example.yml) or
[`config/install.env.example`](../config/install.env.example). Run
`make install AWC_ENV_FILE="$PWD/.artifacts/coepse/install.yml"`, or use
`./awc deploy-ccf-cluster --config "$PWD/.artifacts/coepse/install.yml"` followed by
`./awc install-awc-app --config "$PWD/.artifacts/coepse/install.yml"`. See the
[single-file command reference](command-reference.md#single-file-installation-and-data-services)
for prerequisites, data-service deployment and workload kubeconfig collection.
Run other commands from the repository root:

| What you want to do | Command | Result |
|---|---|---|
| List projects | `./ccf list-projects` | Reads CCF projects |
| Find your CCF organization | `./ccf show-context` | Reads domain and organization |
| Configure an SSH access profile | `./ccf configure-access-profile` | Creates or updates the profile's SSH user |
| Configure a standalone VM profile | `./ccf configure-standalone-profile` | Creates or reuses a profile, not a VM |
| Create or update a catalog | `./ccf configure-catalog` | Creates or updates catalog metadata |
| List catalogs | `./ccf list-catalogs` | Reads catalogs in the selected organization |
| Import or reuse a repository | `./ccf configure-repository` | Makes an OCI or Helm repository available in CCF |
| List repositories | `./ccf list-repositories` | Reads repositories available to the selected organization |
| Configure a catalog application | `./ccf configure-catalog-app` | Adds a chart to a catalog or updates its version |
| List catalog applications | `./ccf list-catalog-apps` | Reads applications in the selected catalog |
| Install a project application | `./ccf install-project-app` | Requests installation of an existing catalog application |
| List project applications | `./ccf list-project-apps` | Reads applications in the selected project |
| Create or reuse a robot | `./ccf configure-robot-user` | Saves robot credentials on the controller |
| Create or update a project | `./ccf configure-project` | Creates or reuses a project |
| Install AWC with Helm | `ansible-playbook playbooks/install-awc-app-with-helm.yml -e @private.yml` | Installs AWC on an existing Kubernetes cluster |
| Configure identity or NFS | `ansible-playbook -i inventory/hosts.yml playbooks/configure-shared-identity.yml -e @private.yml` | Configures identity services on existing SSH hosts |
| Deploy a data service | `./awc deploy-data-service-with-vars` | Deploys a service on an existing AWC |
| List data services | `./awc list-data-services` | Reads deployments from an existing AWC |

Use `./ccf` for the interactive menu. Each command also has a directly runnable
playbook; see [CCF workflows](#ccf-workflows) for inputs and examples. Project
creation additionally needs an existing cloud credential and access profile.
The [configuration reference](#configuration) explains the settings.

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
| `CCF_STANDALONE_PROFILE_NAME` | Optional standalone VM profile name |
| `CCF_SSH_PUBLIC_KEY` or `CCF_SSH_PUBLIC_KEY_FILE` | Optional public key for access and standalone profiles; set at most one |
| `CCF_SSH_KEY_DIR` | Optional absolute directory for the generated SSH key pair |
| `CCF_ROBOT_NAME`, `CCF_ROBOT_SCOPES`, `CCF_ROBOT_CREDENTIAL_DIR` | Optional robot name, scopes and private credential directory |
| `CCF_CLOUD_CREDENTIAL_NAME` | Exact name of an existing CCF cloud credential for project creation |
| `CCF_PROJECT_NAME` | Optional project name; otherwise derived from `PREFIX` |
| `CCF_PROJECT_MONITORING` | Optional `true` or `false`; updates project monitoring when set |
| `CCF_CATALOG_NAME`, `CCF_CATALOG_DESCRIPTION` | Catalog name and optional description |
| `CCF_REPOSITORY_NAME`, `CCF_REPOSITORY_URL` | Name and HTTPS or OCI URL for an application repository |
| `CCF_REPOSITORY_USERNAME`, `CCF_REPOSITORY_PASSWORD` | Optional registry credentials used when importing a repository |
| `CCF_CATALOG_APP_NAME`, `CCF_CATALOG_APP_VERSION` | Chart name and optional version for the catalog application |
| `CCF_PROJECT_ID`, `CCF_CATALOG_APP_ID` | Existing project and catalog application IDs for installation |
| `CCF_APP_NAME`, `CCF_APP_NAMESPACE`, `CCF_APP_AUTO_SYNC`, `CCF_APP_VALUES_FILE` | Project application name, namespace, optional auto-sync and Helm values file |
| `AWC_API_URL`, `AWC_TOKEN`, `AWC_CA_FILE` | Existing AWC console, bearer token and optional trusted CA bundle |
| `AWC_DEPLOYMENT_FILE` | Absolute path to a data-service deployment request in JSON |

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

Each available CCF workflow validates the relevant `awc.env` settings before
contacting the API. API permissions and existing resources are checked separately.

## CCF workflows

### Discover domain and organization

```sh
./ccf show-context
# Equivalent direct Ansible invocation:
ansible-playbook -i inventory/hosts.yml playbooks/show-ccf-context.yml
```

The playbook selects the authenticated domain and one organization. It stops
on missing or ambiguous matches; set `CCF_ORGANIZATION` if necessary.

### Create or update an access profile

Set `PREFIX` (or `CCF_ACCESS_PROFILE_NAME`), then run:

```sh
# Set EXTERNAL_CIDRS in awc.env as shown in config/awc.env.example.
./ccf configure-access-profile
# Equivalent direct Ansible invocation:
ansible-playbook -i inventory/hosts.yml playbooks/configure-ccf-access-profile.yml
```

The default profile is `<PREFIX>-awc-node-ssh` and the default user is
`awcadmin`. The playbook creates a missing profile or reconciles the named
SSH user in an existing unlocked profile. It rejects ambiguous or locked
matches, verifies the result, and makes no API writes when already in the
desired state. It does not modify the default profile unless explicitly
selected. Ansible check mode is not supported.

To add restricted CCF access-profile allowed hosts, pass explicit source
networks as an Ansible variable:

```sh
ansible-playbook -i inventory/hosts.yml playbooks/configure-ccf-access-profile.yml \
  -e '{"ccf_access_allowed_hosts":[{"cidr":"192.0.2.0/24","description":"Office network"}]}'
```

When supplied, `EXTERNAL_CIDRS` defaults the allowed hosts and bounds both
requested and existing hosts. An explicit `ccf_access_allowed_hosts` or
`CCF_ACCESS_ALLOWED_HOSTS` list may narrow the common list. Existing hosts
outside it cause a failure, not automatic deletion. Without a common list,
new profiles require an explicit list; reuse without it requires a nonempty,
verifiably restricted inventory. Incomplete, ambiguous, unrestricted, or
unverifiable inventories fail. Only restricted IPv4 allowed hosts are
supported; `/0` and IPv6 hosts are rejected. A mixed-family common list
requires explicit IPv4 allowed hosts. Descriptions apply only to new entries.
The CCF access-profile API
exposes no port or protocol fields for these entries; this is not verification
of cloud firewall or port-specific security-group ingress.

If neither SSH public-key setting is supplied, the profile workflows generate
and reuse an unencrypted Ed25519 key pair on the controller. Keys are stored
under `~/.local/share/cldr-awc-automation/ssh/<target-id>/id_ed25519`; set
`CCF_SSH_KEY_DIR` to change the parent directory. The target ID identifies the
CCF endpoint, domain, organization, and configured deployment names. The
directories must be owned by the controller user with mode `0700`.

Older unscoped keys at `ssh/id_ed25519` are not moved or assigned to a target
automatically. To reuse one, set `CCF_SSH_PUBLIC_KEY_FILE` to its `.pub` file
and retain the corresponding private key. Set `shared_ssh_private_key_file`
when using it for shared services. Generated keys never replace an existing
different SSH user key automatically. Preserve the private key for SSH access;
an incomplete or mismatched pair is rejected rather than replaced.

### Create or reuse a robot account

Configure CCF **email and password** and run:

```sh
./ccf configure-robot-user
# Equivalent direct Ansible invocation:
ansible-playbook -i inventory/hosts.yml playbooks/configure-ccf-robot-user.yml
```

The default name is `<PREFIX>-awc-robot`, or a domain-derived name if
`PREFIX` is empty. Numeric-leading prefixes use `awc-<PREFIX>-robot`.
Override the name with `CCF_ROBOT_NAME` if necessary.

> [!WARNING]
> New robots receive **all available CCF scopes by default**. Set
> `CCF_ROBOT_SCOPES` to a comma-separated list before running the playbook if
> fewer privileges are appropriate.

One-time keys are saved on the controller in
`~/.local/share/cldr-awc-automation/credentials/` by default, using a private
directory and files. Each filename is scoped to the CCF endpoint, domain,
organization and robot name, so separate environments do not overwrite each
other. `CCF_ROBOT_CREDENTIAL_DIR` can select an absolute parent directory.
An older `<robot>-org-<id>.json` file is reused only when its saved endpoint,
domain, organization and robot name match; it is not moved or overwritten.
An old pending marker has no target identity, so inspect and resolve it
manually before proceeding.
Back up the keys securely. They are not automatically inserted into `awc.env`.
If remote and local state disagree or creation was interrupted, the playbook
stops rather than regenerating keys. Inspect the CCF robot, credential file
and pending marker before resolving the situation manually. Ansible check mode
is not supported.

### Create or reuse a standalone VM profile

Set `PREFIX` (or `CCF_STANDALONE_PROFILE_NAME`), then run:

```sh
./ccf configure-standalone-profile
# Equivalent direct Ansible invocation:
ansible-playbook -i inventory/hosts.yml playbooks/configure-ccf-standalone-profile.yml
```

The default name is `<PREFIX>-shared-vm`, or `awc-<PREFIX>-vm` when the prefix
starts with a digit. Existing profiles must be unlocked and have the same SSH
public key. A mismatch fails instead of silently changing VM access. New
profiles are created without explicit security-group rules; configure and
verify network access separately. This does not create VMs.

The independent [CCF resource workflows](ccf-resource-provisioning.md)
also support creating or reusing selected certificate profiles and AWS DNS and
cloud credentials, subject to the verification limitations in that guide.

`playbooks/deploy-shared-services.yml` provisions a dedicated project and VMs,
then configures Keycloak, OpenLDAP and NFS. See
`config/shared-services.example.yml` for inputs and the project-wide VM
commit precautions. The workflow has not been validated against live CCF or
service instances.

### Create or update a project

Set `PREFIX` (or both `CCF_PROJECT_NAME` and `CCF_ACCESS_PROFILE_NAME`) and
set `CCF_CLOUD_CREDENTIAL_NAME` to the exact name reported by CCF. Create the
access profile first, then run:

```sh
./ccf configure-project
# Equivalent direct Ansible invocation:
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-project.yml
# List projects with the same playbook:
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-project.yml -e ccf_project_action=list
```

The project name defaults to `<PREFIX>-awc` (or `awc-<PREFIX>` for a
numeric-leading prefix). The playbook selects an existing cloud credential in
the chosen organization through the CCF API, without assuming its provider.
The playbook creates a project or reuses an existing project only if its
cloud-credential association matches.
Set `CCF_PROJECT_MONITORING=true` or `false` to reconcile monitoring; leave it
empty to preserve existing monitoring. Other existing settings, including the
access profile, are not changed or verified. This does not deploy a cluster.
Check mode is not supported.

### Create or update a catalog

Set `PREFIX` or `CCF_CATALOG_NAME`. Optionally set
`CCF_CATALOG_DESCRIPTION` to a description of 3–1000 characters.

```sh
./ccf configure-catalog
./ccf list-catalogs
# Run the same playbook directly:
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-catalog.yml
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-catalog.yml -e ccf_catalog_action=list
```

The default catalog name is `<PREFIX>-catalog`, or
`awc-<PREFIX>-catalog` for a numeric-leading prefix. An empty description
preserves an existing description. Catalog applications, repositories and
project bindings are not managed by this playbook.

### Import or reuse an application repository

Set `CCF_REPOSITORY_NAME` and `CCF_REPOSITORY_URL`. For a private registry,
also set `CCF_REPOSITORY_USERNAME` and `CCF_REPOSITORY_PASSWORD`.

```sh
./ccf configure-repository
./ccf list-repositories
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-repository.yml
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-repository.yml -e ccf_repository_action=list
```

An existing repository bound to the selected organization is reused by URL.
Credentials are used only for a new import; they cannot be verified or updated
by this workflow for an existing repository. Importing a repository does not
install an application. Check mode is not supported.

### Configure a catalog application

Create the catalog and import the repository first. Set `PREFIX` or
`CCF_CATALOG_NAME`, and set `CCF_REPOSITORY_URL` to the bound repository URL.
`CCF_CATALOG_APP_NAME` defaults to `anywhere-cloud`.

```sh
./ccf configure-catalog-app
./ccf list-catalog-apps
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-catalog-application.yml
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-catalog-application.yml -e ccf_catalog_app_action=list
```

Set `CCF_CATALOG_APP_VERSION` to select or update the chart version. When it
is empty, CCF selects the latest for a new application and an existing
application keeps its version. This configures the catalog entry, not a
deployment. Check mode is not supported.

### Install a catalog application in a project

Set `CCF_PROJECT_ID` and `CCF_CATALOG_APP_ID` using the IDs shown by
`./ccf list-projects` and `./ccf list-catalog-apps`. Set `CCF_APP_NAME` and
`CCF_APP_NAMESPACE` as needed; the defaults are `anywhere-cloud` and `awc-core`.
Optionally set `CCF_APP_VALUES_FILE` to an absolute path to a private Helm
values YAML file and `CCF_APP_AUTO_SYNC` to `true` or `false`.

```sh
./ccf install-project-app
./ccf list-project-apps
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-project-application.yml
ansible-playbook -i inventory/hosts.yml playbooks/manage-ccf-project-application.yml -e ccf_project_app_action=list
```

Reuse does not verify existing Helm values, network exposure, or application
readiness. Check mode is not supported.

## Install AWC with Helm

Copy `config/awc-helm.example.yml` to a protected variables file and provide an
existing kubeconfig, CCF project and robot credentials, registry credentials,
domains, DNS provider and LDAP settings. Store credentials with Ansible Vault
or another protected secret source. Set `awc_install_mode` to `public` or
`nightly`; a nightly install without `awc_gbn` also needs the
`cloudera.infra.builddb` lookup.

```sh
ansible-playbook playbooks/install-awc-app-with-helm.yml -e @private.yml
```

The controller needs Helm, `kubernetes.core`, its Python Kubernetes dependencies,
and `community.general` DNS lookup dependencies. Use a DNS resolver appropriate
to the target environment. Registry, API and DNS access
and trusted certificates are required. Installation has not been tested against
a live cluster or registry.

The registry endpoints are `docker-dev.repository.cloudera.com` and
`container.repository.cloudera.com` (internet-reachable), and
`docker-private.infra.cloudera.com` (Cloudera VPN required). Registry
reachability does not authorize public access to the deployed environment.
`public` and `nightly` select chart release modes, not network exposure.

`playbooks/deploy-ccf-cluster-and-install-awc-app.yml` is the AWC orchestration entry point. It is
designed to reconcile the CCF access profile and project, then use either the
catalog or Helm installation workflow.

## Configure shared identity and NFS

Supply SSH inventory groups `idp_grp` and/or `nfs_grp`; hosts may be shared or
separate. Copy `config/shared-services.example.yml` to a private variables file,
provide a TLS certificate and key for identity, and restrict NFS clients to
the intended networks. Identity hosts require Docker Engine; install
`community.docker` and `community.general` on the controller. Protect passwords
with Ansible Vault.

```sh
ansible-playbook -i inventory/hosts.yml playbooks/configure-shared-identity.yml -e @private.yml
ansible-playbook -i inventory/hosts.yml playbooks/configure-shared-nfs.yml -e @private.yml
```

These playbooks configure existing hosts, not CCF VMs or firewall rules.
Identity and NFS have not been validated against live services.

## Deploy a data service on an existing AWC

Set `AWC_API_URL` to the HTTPS console URL and authenticate
with `AWC_TOKEN`, `AWC_CLIENT_ID`/`AWC_CLIENT_SECRET`, or
`AWC_ADMIN_USERNAME`/`AWC_ADMIN_PASSWORD`. Set `AWC_API_VERSION` to select
v0 or v1 and `AWC_CA_FILE` when a private CA is used. Admin SSO creates and
reuses a private, Console-scoped access key; see
[credential storage](awc-credential-storage.md) for recovery and rotation.

```sh
./awc list-data-services
```

For v1 creation, `config/data-service.example.json` shows the request format.
Set `AWC_DEPLOYMENT_FILE` to the protected request file and prepare the
integration variables in `config/awc-data-service-integrations.example.yml`.
Run `./awc deploy-data-service-with-vars --vars private.yml` after preparing the required integrations.
This workflow does not install AWC and has not been validated end to end.

## Command reference

| Command | Purpose |
|---|---|
| `./ccf` or `make menu` | Open the interactive CCF menu |
| `./ccf list-projects` or `make projects` | List accessible projects |
| `./ccf show-context` or `make context` | Discover the domain and organization |
| `./ccf configure-access-profile` | Create or reconcile the SSH access profile |
| `./ccf configure-standalone-profile` | Create or reuse a standalone VM profile |
| `./ccf configure-catalog` / `./ccf list-catalogs` | Create or update a catalog / list catalogs |
| `./ccf configure-repository` / `./ccf list-repositories` | Import or reuse a repository / list repositories |
| `./ccf configure-catalog-app` / `./ccf list-catalog-apps` | Configure or list catalog applications |
| `./ccf install-project-app` / `./ccf list-project-apps` | Install or list project applications |
| `./awc install-with-vars --method catalog\|helm --vars FILE` | AWC orchestration |
| `./awc install --vars FILE` | Helm installation |
| `./awc deploy-data-service-with-vars` / `./awc list-data-services` | Deploy or list AWC data services |
| `./ccf configure-robot-user` | Create or reuse a robot and local credentials |
| `./ccf configure-project` | Create or reuse a CCF project |
| `./ccf --help` or `make help` | Show available wrapper commands |
| `make test` | Run local automated tests |

Playbooks can also be run with Ansible Navigator in local execution mode:

```sh
pip install ansible-navigator
ansible-navigator run playbooks/configure-ccf-standalone-profile.yml -i inventory/hosts.yml \
  --mode stdout --execution-environment false --playbook-artifact-enable false
```

Local mode uses the controller's existing config, SSH keys, CA files and
credentials. Container execution environments require the appropriate
dependencies, environment variables and file mounts; they are not configured
here. The `./ccf` parent runs these playbooks directly.

Resource modules are grouped in the local `cldr.automation` Ansible
collection. From the repository root, run
`ansible-doc cldr.automation.ccf_catalog`, `ansible-doc cldr.automation.ccf_catalog_app`,
`ansible-doc cldr.automation.ccf_project`, `ansible-doc cldr.automation.ccf_project_app`,
`ansible-doc cldr.automation.ccf_repository`, or `ansible-doc cldr.automation.awc_blueprint_deployment`
for module options and examples.
CCF catalog metadata and applications, project management and application installation, repository import,
local robot credential storage and AWC blueprint deployment are among the
implemented modules. See the collection and resource guide for other modules
and their limitations.

Planned installation entry points are `install-ccf.sh`, `install-awc.sh` and
`install-ds.sh`, in addition to the parent commands, direct Ansible, Navigator
and a container-based installer. These installation scripts and their
end-to-end flows are not implemented yet.

`playbooks/deploy-ccf-cluster.yml` provisions a CCF cluster, and AWC
orchestration can use catalog or Helm installation. These workflows have not
been validated end to end against live services. Optional Route 53 prerequisites
are independent of where the cluster runs.

### Optional AWS DNS prerequisites

`terraform/aws-dns` can create public Route 53 zones and DNS IAM policies, or
scope policies to existing public or private zone IDs. It can optionally
create IAM users and access keys. It does not configure DNS delegation or CCF
cloud credentials. Set `name_prefix` and either `public_zone_names` or
`existing_zone_ids`, then review the plan before applying:

```sh
terraform -chdir=terraform/aws-dns init
terraform -chdir=terraform/aws-dns plan
```

IAM users and long-lived keys are disabled by default. Prefer workload roles.
If keys are enabled, Terraform state contains their secrets; use a secure
backend and tightly restrict access. Creating resources can incur charges.
The DNS utility does not ensure private connectivity or validate that existing
zone IDs are private. Public DNS zones do not provide a network access boundary.

## Troubleshooting

| Problem | Check |
|---|---|
| Cannot read `awc.env` | Check `AWC_ENV_FILE`, file permissions and duplicate or malformed assignments. |
| CCF login or API request fails | Check the URL, credentials, permissions, network access and `CCF_CA_FILE`. |
| Project or profile is ambiguous | Select the intended organization with `CCF_ORGANIZATION` and resolve duplicate names in CCF. |
| Generated SSH key is incomplete or mismatched | Preserve the private key and inspect both key files; the workflow will not replace them. |
| SSH key generation is locked | Wait for the other run. After an interrupted run, inspect the key files and remove the empty `.keygen.lock` directory only when no run is active. |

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

The wrapper does not support legacy stack or stage selection. Select a verified
Docker platform when needed. Access to the cluster's API load balancer, not just
its bastion, is required.

The direct host checks do **not** install CDK. The inspected installer uses
provider-specific infrastructure templates for managed provisioning and does
not accept an arbitrary inventory of pre-created hosts. A direct inventory-based CDK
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
bash bin/cluster plan config/local.yml inventory/local.yml
bash bin/cluster health config/local.yml
```

The inventory argument is optional. Installer apply is blocked because its
effective security-group ingress cannot currently be verified before execution.
Review plans and use an independently secured installation until a verifiable
apply path is available. `plan` runs the selected installer's
`--phase PHASE --dry-run`; `ccf_installer_phase` defaults to `provision-infra`.
It previews commands, not a saved Terraform plan, and does not establish a
network boundary. Preflight can still contact registries or Kubernetes; the
installer's first `scale-workers` run cannot be a dry run. Verify the selected
image supports the phase. Standalone installer `validate` and `status` commands
are unsupported.
Installer output may contain sensitive operational
information; do not capture it in shared logs. The installer owns its state,
idempotency and stack compatibility; never mix legacy and CDK work directories.

## Remaining limitations

The optional [prerequisite handoff](prerequisite-handoff.md) maps selected
AWS, Azure and GCP deployer inputs and outputs to CCF/AWC variables. It does
not apply Terraform. A separate, partial AWS managed-foundation bootstrap
renderer and the [optional CCF installation chain](ccf-prerequisite-chain.md)
require operator review, a license and additional installer configuration;
automated installer apply is currently blocked.

Native bare-metal/KVM/VMware/Nutanix infrastructure provisioning, Vault
provisioning and full reference lifecycle parity are not implemented.
Existing cluster, catalog, AWC and teardown workflows have not been validated
end to end against live services; review their documented limitations before use.

### Future infrastructure integration

The [Taikun Terraform provider](https://github.com/itera-io/terraform-provider-taikun)
and its [Terraform Registry documentation](https://registry.terraform.io/providers/itera-io/taikun/latest)
may support future CCF resource and infrastructure automation. They are not
integrated or validated by this project; verify supported resources and provider
compatibility before using them.
