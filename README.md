# AWC on CCF automation

Ansible and shell automation for an existing CCF instance. **This is a
foundation:** the currently available CCF operation lists existing projects;
it does not yet create a cluster or install AWC. No live CCF or provider has
been validated.

## Get started

### 1. Prerequisites

Install Python 3 and Ansible on the controller. You need an existing CCF API
endpoint, its domain, and either user credentials or an existing robot key
with permission to list projects.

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

Edit `config/awc.env` and set `CCF_API_URL`, `CCF_DOMAIN`, and **one** of
`CCF_EMAIL`/`CCF_PASSWORD` or `CCF_ACCESS_KEY`/`CCF_SECRET_KEY`. Set
`CCF_CA_FILE` to a trusted PEM bundle if CCF uses a private CA.

Matching `CCF_*` environment variables override the file, including empty
values. You can provide passwords or keys through the environment instead of
storing them in the file. Keep populated files private and out of version
control. Values are parsed as literal assignments, not executed or expanded;
quote values containing spaces or `#`.

### 3. List CCF projects

Choose the interactive CCF menu:

```sh
./ccf
# or: make menu
```

Or run the read-only operation directly, including from scripts:

```sh
./ccf projects
# or: make projects
```

Both use `config/awc.env` by default. To use another file:

```sh
./ccf projects --env /private/path/awc.env
# or: make projects AWC_ENV_FILE=/private/path/awc.env
```

The command authenticates to CCF and lists projects through its public API.
It validates TLS and does not change CCF resources. Run `./ccf --help` or
`make help` for the available CCF commands. `./awc` is reserved for AWC
operations; none are implemented yet.

## Ansible playbooks

The existing-CCF playbooks share `playbooks/tasks/ccf-auth.yml` for loading
`awc.env` and authenticating. `playbooks/ccf-context.yml` also resolves the
authenticated domain and a single organization. If the domain contains more
than one organization, set `CCF_ORGANIZATION` to its exact name in `awc.env`
or the environment; ambiguous or missing matches fail.

Run this read-only playbook using `./ccf context`, `make context`, or directly:

```sh
export CCF_AUTOMATION_ENV_FILE="$PWD/config/awc.env"
ansible-playbook -i inventory/hosts.yml playbooks/ccf-context.yml
```

Identity and access operations such as domain and organization changes, SSO
and LDAP integration, users and groups, profiles and robot creation are not
implemented yet. They will require separate playbooks and explicit safety checks;
context discovery does not modify any of them.

A separate AWS CLI-style command-line client for the CCF and AWC REST APIs is a
future addition. It is not implemented; `./ccf` and `./awc` are the parent
wrappers, not that API client.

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

### Future infrastructure reference

The [Taikun Terraform provider](https://github.com/itera-io/terraform-provider-taikun)
and its [Terraform Registry documentation](https://registry.terraform.io/providers/itera-io/taikun/latest)
are references for future CCF resource and infrastructure automation. They are
not integrated or validated by this project; verify supported resources and
provider compatibility before using them.
