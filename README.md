# CCF and AWC automation

Ansible, Python, shell and optional Terraform workflows for CCF, AWC and data
services. Start with an existing CCF, Kubernetes cluster, AWC or SSH-accessible
hosts as appropriate. These workflows are under development and have not been
validated end to end on a live environment.

## 1. Prepare

Install Python 3 and Ansible on a controller with access to the target APIs:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install ansible-core
cp config/awc.env.example config/awc.env
chmod 600 config/awc.env
```

Edit `config/awc.env` for the individual CCF commands below. Set `AWC_ENV_FILE`
to select another file. Install Helm, Ansible collections, and Python
dependencies required by the workflow you choose.

## 2. Install AWC on an existing CCF

Use **one** private input file, in either YAML or dotenv format:

```sh
umask 077
mkdir -p .artifacts/coepse/secrets
cp config/install.example.yml .artifacts/coepse/install.yml
# Alternative: cp config/install.env.example .artifacts/coepse/install.env
chmod 600 .artifacts/coepse/install.yml
# Edit the file: CCF credentials, existing cloud and DNS credentials,
# certificate profile, cluster flavors, kubeconfig path and AWC settings.
# Put the approved CA bundle at .artifacts/coepse/secrets/approved-ca-bundle.pem.
make install AWC_ENV_FILE="$PWD/.artifacts/coepse/install.yml"
```

`awc_deployment_method` in YAML, or `AWC_DEPLOYMENT_METHOD` in dotenv, selects
`catalog` or `helm`. The example defaults to catalog; Helm needs the additional
settings in [`config/awc-helm.example.yml`](config/awc-helm.example.yml).
DNS and certificate providers are independent of the cluster's infrastructure
provider. Managed resource names use `PREFIX-`; existing cloud and DNS
credentials can be referenced by their existing names. The AWC cluster gets its
own CCF project. Its kubeconfig and secrets default to private directories under
`.artifacts/<PREFIX>/` in the current directory; the directory is git-ignored.
Explicit kubeconfig paths need an existing parent directory.

To use the home directory instead, set `AWC_ARTIFACTS_BASE: "$HOME"` in the
YAML `environment` section, or `AWC_ARTIFACTS_BASE="$HOME"` in dotenv. Files
then default under `$HOME/.artifacts/<PREFIX>/`. Changing the base does not
move existing credentials or kubeconfigs.

Alternatively, run the two stages using the **same file**:

```sh
./awc deploy-ccf-cluster --config "$PWD/.artifacts/coepse/install.yml"
./awc install-awc-app --config "$PWD/.artifacts/coepse/install.yml"
```

The first command creates or reuses the CCF profiles, project and cluster.
The second looks up the existing DNS and certificate profiles, verifies the
project and its profile associations, obtains its kubeconfig, then installs
the application. Domain-admin authentication can also bootstrap or reuse a
robot. To configure only CCF credentials and profiles beforehand, run
`./awc configure-ccf-prerequisites-for-awc --config "$PWD/.artifacts/coepse/install.yml"`.
`make deploy-ccf-cluster` and `make install-awc-app` accept the same
`AWC_ENV_FILE` override.

For an existing AWC, add the data-service settings shown in
[`config/install.example.yml`](config/install.example.yml), then run
`./awc deploy-data-service --config "$PWD/.artifacts/coepse/install.yml"` separately. AWC
creates the data-service project as part of its blueprint deployment; this
command does not pre-create that project. After deployment, it collects all
registered workload-cluster kubeconfigs from the AWC hub into private,
hub-scoped directories. Collection requires `kubectl` and access to
RemoteClusters and their Secrets. If collection fails, the deployment may
already exist: inspect AWC and retry collection after resolving the error.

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
