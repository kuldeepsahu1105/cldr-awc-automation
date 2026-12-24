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

Edit `config/awc.env` with your CCF URL, domain, and domain-admin or robot
credentials. Set `AWC_ENV_FILE` to use another file. Keep credentials private;
use Ansible Vault for secret-bearing YAML files. Install Helm, Ansible
collections, and Python dependencies required by the workflow you choose.

## 2. Choose a workflow

Run commands from the repository root.

| Starting point | Workflow |
|---|---|
| Existing CCF | `./ccf --help` for projects, robot accounts, profiles, catalogs, repositories and applications |
| Existing CCF and cloud credential | `ansible-playbook playbooks/ccf-provision-cluster.yml -e @private.yml` to create or reuse a cluster |
| Existing CCF and Kubernetes cluster | `./awc provision --method helm --vars private.yml` or use `--method catalog` |
| Existing cluster and CCF project | `./awc install --vars private.yml` for Helm |
| Existing AWC | `./awc services` to list deployments; `./awc deploy` requires existing integrations |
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
./ccf context
./ccf robot
./ccf access-profile
./ccf ensure-project
./ccf projects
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
Use `playbooks/ccf-resource-creation.yml` to combine selected resource steps.

### AWC and data services

For AWC installation, copy the appropriate example variables file to a private
location and set the CCF, cluster, DNS, registry and identity inputs. The
orchestration is intended to create or reuse an AWC project and its required
CCF resources, including DNS and certificate profiles before cluster
deployment. Full end-to-end provisioning remains in progress.

For an existing AWC, set `AWC_API_URL` and an authentication method in
`awc.env`. `./awc services` lists deployments. Admin SSO creates and privately
reuses an AWC access key per Console and admin identity; see
[credential storage](docs/awc-credential-storage.md). The intended deployment
sequence configures Vault, storage and LDAP/SSO/OIDC before data services, then
updates identity roles and permissions afterward. To connect a running Vault,
configure `config/awc-data-service-integrations.example.yml` in a protected
file and run `ansible-playbook playbooks/connect-awc-vault.yml -e @private.yml`.
Initial connection requires explicit approval and can replace a backend; keep
the private journal for safe retries. Alternatively, opt in with
`awc_vault_manage: true` when deploying. `./awc deploy` checks the identity
provider, Vault verification secret and AWC Helm feature flags before
registering storage and deploying. The secret does not prove which Vault
backend is connected. Vault provisioning, live workload-identity and end-to-end
behavior remain unverified. Registered AWC platform storage can be used across
cloud and on-premises infrastructure providers.

### Shared services

Set SSH inventory groups `idp_grp` and/or `nfs_grp`, and prepare a private
variables file from `config/shared-services.example.yml`:

```sh
ansible-playbook -i inventory/hosts.yml playbooks/shared-identity.yml -e @private.yml
ansible-playbook -i inventory/hosts.yml playbooks/shared-nfs.yml -e @private.yml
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
