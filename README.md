# CCF and AWC automation

**A practical guide to automating CCF, AWC and data-service workflows across cloud and on-premises infrastructure.**

**Owner, author and maintainer:** [Kuldeep Sahu (@kuldeepsahu1105)](https://github.com/kuldeepsahu1105)

Ansible, Python, shell and optional Terraform workflows for CCF, AWC and data
services. Start with an existing CCF, Kubernetes cluster, AWC or SSH-accessible
hosts as appropriate. These workflows are under development and have not been
validated end to end on a live environment.

> [!WARNING]
> Review the relevant inputs and safety boundaries, and test in an approved
> environment before use.

## Contents

- [Choose your path](#choose-your-path)
- [Automation interfaces](#automation-interfaces)
- [Your route to installation](#your-route-to-installation)
- [Prepare](#1-prepare)
  - [Local operations interface](#local-operations-interface)
- [Install AWC on an existing CCF](#2-install-awc-on-an-existing-ccf)
- [Other workflows](#3-other-workflows)
  - [CCF resources](#ccf-resources)
  - [AWC and data services](#awc-and-data-services)
  - [Shared services](#shared-services)
- [Registries and networking](#registries-and-networking)
- [More information](#more-information)

## Choose your path

| | Install AWC on existing CCF | Operate an existing environment |
|---|---|---|
| **Best for** | Creating or reusing an AWC project and cluster, then installing AWC | Managing CCF resources, deploying data services or configuring shared services |
| **How it runs** | One private input through CLI, TUI, browser GUI or Make | Selected CLI commands and Ansible playbooks |
| **Start here** | [Install AWC →](#2-install-awc-on-an-existing-ccf) | [Other workflows →](#3-other-workflows) |

> [!NOTE]
> The AWC installation workflow requires an **existing CCF**. It does not
> install CCF or provision CCC. CCF installer apply remains blocked until its
> effective ingress can be verified; see the [installer limitations](docs/ccf-prerequisite-chain.md#optional-chain-limitation).

## Automation interfaces

- **CLI** (`./ccf --help` and `./awc --help`) for direct and scripted operations.
- **TUI** (`./awc menu`) for guided CCF and AWC operations.
- **Browser GUI** (`./awc ui`) for a local browser-based interface.
- **Make** (`make help`) for repeatable installation stages.
- **Ansible** for lower-level playbooks and workflows not exposed in the menus.

## Your route to installation

| Step | What to do | Where to go |
|---|---|---|
| **01 · Plan** | Confirm your existing CCF, provider, access, network and prerequisites. | [Before running anything](docs/command-reference.md#before-running-anything) |
| **02 · Prepare** | Install controller dependencies and create one private input file. | [Prepare](#1-prepare) · [Install AWC](#2-install-awc-on-an-existing-ccf) |
| **03 · Configure** | Select cloud credentials, flavors, DNS, certificates and installation settings. | [Single-file configuration](docs/command-reference.md#single-file-installation-and-data-services) |
| **04 · Install** | Create or reuse the CCF project and cluster, then install AWC. | [Installation stages](#2-install-awc-on-an-existing-ccf) |
| **05 · Extend** | Configure existing integrations and deploy a data service or Workspaces and Maui. | [AWC and data services](#awc-and-data-services) |
| **06 · Operate** | Protect generated artifacts and inspect state before retrying uncertain changes. | [Private outputs and recovery](docs/command-reference.md#private-outputs-and-recovery) |

> [!CAUTION]
> Deployment, credential, integration and teardown operations can change
> remote resources. Review targets, secrets, certificates and allowed networks;
> do not retry an uncertain mutation without inspecting its target.

## 1. Prepare

Install Python 3 and Ansible on a controller with access to the target APIs:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install ansible-core
```

Install Helm, Ansible collections, and Python dependencies required by the
workflow you choose.

### Local operations interface

Run `./awc menu` for the terminal menu or `./awc ui` for the local browser
interface. Use `./awc ui --no-browser --port 8765` to print the local URL
without opening a browser. Both interfaces offer the listed CCF and AWC
operations; other CLI options and direct playbooks remain available separately.
Choose an operation and provide the required private configuration file.

The browser server listens only on `127.0.0.1`. Its URL contains a session
token: treat it as private, as well as command output. Output is held in memory
and limited in size. The interface permits one command at a time and requires
confirmation for changes; it is not a remote, multi-user service. Closing the
browser does not stop the server. If the server stops during an operation,
inspect the target and any remaining process before retrying: the operation
may still be running or may have completed.

## 2. Install AWC on an existing CCF

Use **one** private input file. For example, use a prefix-specific dotenv file:

```sh
umask 077
test -e config/awc.env.coepse || cp config/install.env.example config/awc.env.coepse
chmod 600 config/awc.env.coepse
# Edit config/awc.env.coepse, including PREFIX and the approved CA bundle path.
export AWC_ENV_FILE="$PWD/config/awc.env.coepse"
make install
```

Use the corresponding prefix in each filename and in `PREFIX`. The default
without `AWC_ENV_FILE` remains `config/awc.env`; retain an existing file and add
the installation settings from `config/install.env.example`. Alternatively, copy
`config/install.example.yml` to `config/install.local.yml`, make it private,
and run `make install AWC_ENV_FILE="$PWD/config/install.local.yml"`.
Input files can also be stored elsewhere; they are not generated artifacts.

Choose the cluster provider's sizing example:
[AWS](config/aws-awc-sizing.example.yml), [GCP](config/gcp-awc-sizing.example.yml),
[Azure](config/azure-awc-sizing.example.yml), [CCC](config/ccc-awc-sizing.example.yml),
or [third-party VM provider](config/vmp-awc-sizing.example.yml). Copy its
flavor values into the private input file, and review availability, quota,
cost and workload sizing. CCC and VM-provider flavor names are illustrative:
use flavors registered in your own environment. These are AWC project-cluster
examples, not sizing guarantees for MAUI or other data-service clusters.
The GCP bastion example uses shared CPU. Azure's example has 4 GiB RAM because
a 2 vCPU/2 GiB option has not been verified there. Examples are not a claim of
lowest price; prices and availability vary by region and purchasing model.

For CCC, use an existing CCF with a registered CloudCore credential, or create
the credential with the protected settings shown in the
[CCC example](config/ccc-awc-sizing.example.yml). This supports subsequent
CCF project, AWC and data-service stages; it does **not** create CCC or install
CCF. CCF installer apply remains blocked until its effective ingress controls
can be verified. See the [installer limitations](docs/ccf-prerequisite-chain.md#optional-chain-limitation).

`awc_deployment_method` in YAML, or `AWC_DEPLOYMENT_METHOD` in dotenv, selects
`catalog` or `helm`. The example defaults to catalog; Helm needs the additional
settings in [`config/awc-helm.example.yml`](config/awc-helm.example.yml).
DNS and certificate providers are independent of the cluster's infrastructure
provider. Managed resource names use `PREFIX-`; existing cloud and DNS
credentials can be referenced by their existing names. The AWC cluster gets its
own CCF project. The automation creates private directories under
`.artifacts/<PREFIX>/` in the current directory for kubeconfigs and generated
secrets; the directory is git-ignored.
Explicit kubeconfig paths need an existing parent directory.

To use the home directory instead, set `AWC_ARTIFACTS_BASE: "$HOME"` in the
YAML `environment` section, or `AWC_ARTIFACTS_BASE="$HOME"` in dotenv. Files
then default under `$HOME/.artifacts/<PREFIX>/`. Changing the base does not
move existing credentials or kubeconfigs.

The operations below use the **same input file**. `make install` combines the
first three operations; the separate prerequisites operation is optional.

| Operation | What it handles |
|---|---|
| `make configure-ccf-prerequisites-for-awc` | Create or reuse the robot and SSH access profile; look up or configure DNS and certificate profiles. An existing cloud credential is reused by default. |
| `make deploy-ccf-cluster` | Reconcile those prerequisites, then create or reuse the AWC CCF project and cluster. |
| `make install-awc-app` | Install on the existing project and cluster. Catalog installs also create or reuse the CCF chart repository, catalog and catalog application; Helm installs do not use them. |
| `make deploy-data-service` | Verify AWC workload identity and the existing IdP; verify or explicitly connect Vault, register or resume platform storage, deploy the service, reconcile roles and collect workload kubeconfigs. |
| `make install-maui` | On an existing AWC with IdP, Vault and registered storage, deploy Workspaces then Maui; optionally route an existing AI Gateway backend. |

The app-only operation looks up the existing DNS and certificate profiles,
verifies the project and its profile associations, and obtains its kubeconfig.
The robot can be bootstrapped with domain-admin credentials or supplied as
existing credentials. The CCF cloud credential can also be created when
explicitly configured. These commands accept an `AWC_ENV_FILE` override.

For an existing AWC, add the data-service settings shown in
[`config/awc-data-service-integrations.example.yml`](config/awc-data-service-integrations.example.yml)
to the input file before running `make deploy-data-service`. Supply an existing
AWC token or client credentials, storage settings and a deployment request.
The IdP must already be configured. Vault must already be connected with its
verification canary, or explicitly selected for connection with
`awc_vault_manage`; this does not install Vault. AWC
creates the data-service project as part of its blueprint deployment; this
command does not pre-create that project. After deployment, it collects all
registered workload-cluster kubeconfigs from the AWC hub into private,
hub-scoped directories. Collection requires `kubectl` and access to
RemoteClusters and their Secrets. If collection fails, the deployment may
already exist: inspect AWC and retry collection after resolving the error.

For `make install-maui`, set `AWC_NLX_BUCKET` to an existing registered AWC app
bucket and choose provider flavors in the same private input. The workflow
checks the existing IdP, Vault and workload-identity features. It discovers the
live platform blueprints and deploys Workspaces before Maui. Review the
blueprint's actual sizing and storage requirements; this new workflow has not
been validated against a live deployment and does not reconcile application
roles or collect workload kubeconfigs.

To configure an optional Bedrock route, first register its backend in CAII with
the desired regional runtime URL, model and bearer token. Set
`AWC_MAUI_GATEWAY_ENABLED=true`, `AWC_MAUI_GATEWAY_BACKEND_ID` and
`AWC_MAUI_GATEWAY_UPSTREAM_MODEL` from that backend. Optionally set
`AWC_MAUI_GATEWAY_REGION` or `AWC_MAUI_GATEWAY_PROVIDER_URL` to verify its
runtime URL; use the backend's actual region, not necessarily the example
region. The workflow verifies the
existing backend and creates or reuses the endpoint and route. Backend creation
and credential rotation are not automated. An uncertain gateway write stops
retries until the resources and private journal are inspected. Endpoint creation
does not prove inference works: test it, then enable Maui through the supported UI.

An independent [`configure-awc-sso.yml`](playbooks/configure-awc-sso.yml)
playbook can create a default SAML/LDAP SSO configuration using an existing
identity service and a separate protected variables file. It is not run
automatically by the single-file operations; review its settings and current
default before using it.

These are existing-CCF workflows, not a CCF installer. The YAML input is also
the intended future CCF installer handoff, but handoff generation is not yet
implemented. Neither installation path has been validated end to end on a live
environment. See the [command reference](docs/command-reference.md#single-file-installation-and-data-services)
for input format, secrets, collection behavior and limitations.

## 3. Other workflows

Run commands from the repository root.

| Starting point | Workflow |
|---|---|
| Existing CCF | `./ccf --help` for projects, robot accounts, profiles, catalogs, repositories and applications |
| Existing CCF and cloud credential | `ansible-playbook playbooks/deploy-ccf-cluster.yml -e @private.yml` to create or reuse a cluster |
| Existing CCF | `./awc install-from-ccf --config FILE` for cluster and AWC installation |
| Existing cluster and CCF project | `./awc install-awc-app --config FILE`, or `./awc install-awc-with-helm --vars FILE` |
| Existing AWC | `./awc list-data-services`; `./awc deploy-data-service --config FILE` requires existing integrations |
| Existing SSH hosts | Run the [identity and NFS playbooks](#shared-services) |
| Existing CCF install configuration | See [CCF installer](docs/operations-reference.md#optional-ccf-installer); automated apply is blocked pending ingress verification |

Use the corresponding example in `config/` as a starting point. The AWC
catalog and Helm workflows use `config/awc-catalog.example.yml` and
`config/awc-helm.example.yml`; select public or nightly releases in an
owner-only variables file (`chmod 600 private.yml`).
`config/awc-provision.example.yml` documents orchestration and
authentication stages. Standalone cluster inputs are in
`config/ccf-cluster.example.yml`, including recovery guidance if a commit
is interrupted or a fast rollout times out.
AWC SSO and teardown inputs are in `config/awc-sso.example.yml` and
`config/awc-teardown.example.yml`. Review targets carefully: teardown is
destructive and does not verify underlying cloud cleanup.

### CCF resources

```sh
./ccf show-context
./ccf configure-robot-user
./ccf configure-access-profile
./ccf configure-project
./ccf list-projects
```

Domain-admin credentials can bootstrap the robot; subsequent supported
operations accept either robot or domain-admin credentials. Resource
provisioning is separate from cluster provisioning. See the [resource
guide](docs/ccf-resource-provisioning.md) for certificate profiles and
DNS and cloud credentials. Cloud credential creation targets AWS, GCP, Azure
and CCC; current provider coverage and limitations are listed in that guide.
Access profiles use the restricted `EXTERNAL_CIDRS` list by default; explicit
allowed hosts may narrow it. Existing hosts outside the list are rejected.
DNS and certificate providers are independent of the cluster's infrastructure
provider; for example, AWS DNS can serve an on-premises cluster.
Use `playbooks/configure-ccf-credentials-and-profiles.yml` to combine selected resource steps.

### AWC and data services

For AWC installation, copy the appropriate example variables file to a private
location and set the CCF, cluster, DNS, registry and identity inputs. The
orchestration is intended to create or reuse an AWC project and its required
CCF resources, including DNS and certificate profiles before cluster
deployment. Full end-to-end provisioning remains in progress.

For an existing AWC, set `AWC_API_URL` and an authentication method in
`awc.env`. `./awc list-data-services` lists deployments. Admin SSO creates and privately
reuses an AWC access key per Console and admin identity; see
[credential storage](docs/awc-credential-storage.md). The intended deployment
sequence configures Vault, storage and LDAP/SSO/OIDC before data services, then
updates identity roles and permissions afterward. To connect a running Vault,
configure `config/awc-data-service-integrations.example.yml` in a protected
file and run `ansible-playbook playbooks/connect-awc-vault.yml -e @private.yml`.
Initial connection requires explicit approval and can replace a backend; keep
the private journal for safe retries. Alternatively, opt in with
`awc_vault_manage: true` when deploying. Data-service deployment checks the identity
provider, Vault verification secret and AWC Helm feature flags before
registering storage and deploying. The secret does not prove which Vault
backend is connected. Vault provisioning, live workload-identity and end-to-end
behavior remain unverified. Registered AWC platform storage can be used across
cloud and on-premises infrastructure providers.

### Shared services

Set SSH inventory groups `idp_grp` and/or `nfs_grp`, and prepare a private
variables file from `config/shared-services.example.yml`:

```sh
ansible-playbook -i inventory/hosts.yml playbooks/configure-shared-identity.yml -e @private.yml
ansible-playbook -i inventory/hosts.yml playbooks/configure-shared-nfs.yml -e @private.yml
```

Identity hosts need Docker Engine; the controller needs `community.docker` and
`community.general`. Configure network listeners and firewalls for your
environment. To provision a dedicated shared-services CCF project and VMs
first, use `playbooks/deploy-shared-services.yml` with the same variables
example; VM commits affect the entire project and require serialized operations.
That workflow installs Docker on identity VMs by default and needs package
repository access; disable installation for prepared images.
Use `playbooks/provision-shared-services.yml` to provision the project and VMs
without configuring the services.

## Registries and networking

Supported registry hosts are `docker-dev.repository.cloudera.com`,
`container.repository.cloudera.com`, and
`docker-private.infra.cloudera.com`. Component paths and credentials differ;
see the examples rather than substituting a hostname alone.
`docker-private` is reachable through Cloudera VPN; its environments use a
resolver-based VPC without NAT or an internet gateway and therefore are not
internet-accessible by default. Other environments, including air-gapped
setups, have their own network and registry requirements.

## More information

- `playbooks/`: workflows, reusable tasks and templates
- `collections/ansible_collections/cldr/automation/plugins/modules/`: Ansible modules
- `config/`: example variables and environment configuration
- `inventory/`, `terraform/`, `tests/`: hosts, optional infrastructure and tests
- [Detailed operations reference](docs/operations-reference.md)
- [All commands and options](docs/command-reference.md)
- [Independent CCF resources](docs/ccf-resource-provisioning.md)
- [Optional infrastructure handoff](docs/prerequisite-handoff.md)
- [Optional CCF installation chain](docs/ccf-prerequisite-chain.md)
- [Private deployment reports](docs/deployment-manifests.md)
- [Collect CCF, Grafana and Tekton credentials](docs/ccf-runtime-credentials.md)
- [Utility scripts](scripts/README.md)
- [Optional AWS DNS Terraform](terraform/aws-dns)
- Run `./ccf --help`, `./awc --help`, or `make test`

Catalog installation, cluster lifecycle, identity integration, teardown and
provider-specific behavior are not yet fully implemented or validated. Do not
assume reference parity or support for a particular infrastructure provider.
