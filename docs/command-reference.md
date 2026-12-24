# Command and workflow reference

This is the index of the commands currently in this repository. Run examples
from the repository root. Replace example names and paths with your own; do not
copy example credentials into a deployment. See the linked guides for required
provider inputs, approvals and recovery. These workflows are under development:
they have not been validated end to end against a live deployment.

## Before running anything

1. Install Python and Ansible as described in the [main README](../README.md).
   Some workflows additionally need Ansible collections, Helm, Kubernetes
   tools, Docker, Terraform, AWS CLI or `keytool`. Their example configuration
   and linked guide identify these dependencies.
2. Make a private copy of the relevant example under `config/`. Keep secrets in
   Ansible Vault or another protected source, and keep secret-bearing files
   owner-only. Wrapper `--vars` files must be regular files with no group or
   other permissions, not symlinks.
3. Configure exact targets, credentials, trusted CA files and allowed networks.
   Do not use world-open IPv4 or IPv6 ingress. A successful offline plan check
   cannot prove the safety of rules outside the resources it inspects.
4. Review the action and its prerequisites. Create, update, deploy, connect and
   teardown commands can change remote resources. Do not retry an uncertain
   mutation until you have inspected its target and recovery instructions.

For CCF wrappers and most CCF playbooks, start with
[`config/awc.env.example`](../config/awc.env.example). Select a different file
with `AWC_ENV_FILE=/absolute/path/awc.env`. Direct CCF Ansible playbooks also
accept `CCF_AUTOMATION_ENV_FILE`, which takes precedence. The file is parsed as
literal assignments, not sourced or shell-expanded. Environment variables
override corresponding file values, including explicitly empty values. Do not
put `~` or shell expressions in this file. See
[configuration](operations-reference.md#configuration) for authentication
and common settings.

`-e @FILE` below means an Ansible YAML or JSON variables file. It is not the
same format as `awc.env`. Avoid passing secrets with `-e key=value`, since
command lines can be visible to other users. To inspect tasks without running
them, use `ansible-playbook --list-tasks`; `--syntax-check` checks parsing, not
remote behavior. Do not assume `--check` is supported: several API mutation
playbooks explicitly reject it. Standard Ansible options are described by
`ansible-playbook --help`.

## Choose a starting point

| What you have | What to run | More detail |
|---|---|---|
| Existing CCF | `./ccf`, independent CCF resource playbooks, or `ccf-provision-cluster.yml` | [CCF resources](ccf-resource-provisioning.md), [cluster inputs](../config/ccf-cluster.example.yml) |
| Existing CCF and Kubernetes cluster | `./awc provision --method helm --vars FILE` or `--method catalog` | [AWC orchestration inputs](../config/awc-provision.example.yml) |
| Existing CCF project and cluster | `./awc install --vars FILE`, or `awc-install-catalog.yml` | [Helm inputs](../config/awc-helm.example.yml), [catalog inputs](../config/awc-catalog.example.yml) |
| Existing AWC | `./awc services`, integration playbooks, `./awc deploy` | [Integration inputs](../config/awc-data-service-integrations.example.yml), [data services](operations-reference.md#deploy-a-data-service-on-an-existing-awc) |
| Existing SSH hosts | `shared-identity.yml` and/or `shared-nfs.yml` | [Shared-service inputs](../config/shared-services.example.yml) |
| Infrastructure prerequisites | Prepare a handoff; review and apply infrastructure separately | [Prerequisite handoff](prerequisite-handoff.md) |
| CCF installer configuration | `bin/cluster preflight` or the infrastructure command preview | [Installer limitations](ccf-prerequisite-chain.md#optional-chain-limitation) |

Installer apply is **blocked** pending verifiable ingress controls. Build
`2.0.0-b.27` documents a world-open default for Kubernetes API access; the
AWS bootstrap renderer requires restricted `INFRA_KUBERNETES_ACCESS_HOSTS`.
That setting alone does not establish that all installer-created ingress is
restricted. The installer does not turn an arbitrary SSH inventory into a
supported Kubernetes platform.

## CCF wrapper

`./ccf --help` displays current commands. `./ccf` without an argument opens a
menu and requires a terminal. Each named command takes no additional options;
set its values in the environment file or use the corresponding playbook.

| Command | Action |
|---|---|
| `./ccf context` | Resolve domain and organization. |
| `./ccf projects` | List accessible projects. |
| `./ccf robot` | Create or reuse a robot and its private local credentials. |
| `./ccf access-profile` | Create or reconcile the SSH access profile and restricted allowed hosts. |
| `./ccf standalone-profile` | Create or reuse a standalone VM profile. |
| `./ccf ensure-project` | Create or reuse a project; this does not create a cluster. |
| `./ccf catalog` / `./ccf catalogs` | Create or update a catalog / list catalogs. |
| `./ccf repository` / `./ccf repositories` | Import or reuse a repository / list repositories. |
| `./ccf catalog-app` / `./ccf catalog-apps` | Create or update / list catalog applications. |
| `./ccf project-app` / `./ccf project-apps` | Install or reuse / list project applications. |

For example:

```sh
export AWC_ENV_FILE=/secure/team-a/awc.env
./ccf context
./ccf projects
./ccf access-profile
```

New access profiles use restricted `EXTERNAL_CIDRS`, or explicit
`CCF_ACCESS_ALLOWED_HOSTS` / `ccf_access_allowed_hosts`. When the common list
is present, explicit and existing allowed hosts must fall within it. DNS,
certificate and cloud credentials have separate playbooks below. Cloud
credential **creation** is limited to AWS, Azure, GCP and CCC. DNS and
certificate providers are independent of the cluster's infrastructure
provider. ExternalDNS is a controller, not itself a DNS credential provider.

## AWC wrapper

`./awc --help` shows the command syntax. `--vars FILE` can be repeated for
`install`, `helm install` and `deploy`; Ansible processes files in the supplied
order. `provision`, `storage` and `roles` accept exactly one `--vars FILE`.
`list` and `services` accept no variables files. No other wrapper options are
accepted.

| Command | Action and configuration |
|---|---|
| `./awc provision --method catalog --vars FILE` | Bootstrap and provision using the CCF catalog path. |
| `./awc provision --method helm --vars FILE` | Bootstrap and provision using the Helm path. |
| `./awc install --vars FILE` | Install or upgrade with Helm; equivalent to `./awc helm install --vars FILE`. Independent of `awc.env`. |
| `./awc list` or `./awc services` | List data-service deployments from the configured AWC. |
| `./awc deploy [--vars FILE ...]` | Create or reuse a deployment after prerequisite checks. |
| `./awc storage --vars FILE` | Register or resume a configured platform storage service. |
| `./awc roles --vars FILE` | Inventory or, when explicitly enabled, reconcile deployment roles. |

Example:

```sh
export AWC_ENV_FILE=/secure/team-a/awc.env
./awc services
./awc storage --vars /secure/team-a/integrations.yml
./awc deploy --vars /secure/team-a/integrations.yml
./awc roles --vars /secure/team-a/integrations.yml
```

For deployment, configure the existing Vault canary, identity probe, AWC
workload identity, and storage prerequisites. `awc_vault_manage: true` opts
into the separate Vault connection workflow; initial connection requires
explicit approval and can replace a backend. The canary does not prove remote
backend identity. Registered platform storage can be used across cloud and
on-premises workloads. Role reconciliation is supported for v1; the reference
skips it for v0. See the [integration example](../config/awc-data-service-integrations.example.yml)
and [credential storage](awc-credential-storage.md).

### Sizing defaults

The generic examples deliberately require provider-specific flavor names.
For the AWS **AWC project cluster**, the E2E reference values are provided
in [`config/aws-awc-sizing.example.yml`](../config/aws-awc-sizing.example.yml):
one `c7i-flex.2xlarge` master and three workers of the same type, 100 GiB
each, plus a `t3a.small` bastion with 30 GiB. Review availability, quotas and
cost; replace these for other providers. To use these values with the wrapper,
copy the desired settings into your private provision file. With direct Ansible,
the sizing file can instead be passed as an additional `-e @FILE`; review file
precedence and all other required inputs.

The **CCF managed foundation** is a different pool. The optional AWS bootstrap
renderer supplies `c5.2xlarge` control-plane and worker flavors, one control
plane, three workers, 50/100 GiB disks, Calico and Kubernetes `v1.36.6` unless
overridden; a supplied Terraform variables file suppresses the flavor defaults.
These are AWS reference inputs, not portable recommendations. An external CSK
foundation and AWC data-service clusters are also separate pools. The v1
data-service workflow has opt-in live-catalog sizing for selected worker
fields; it does not implement all reference sizing behavior. See
[`config/awc-data-service-integrations.example.yml`](../config/awc-data-service-integrations.example.yml)
for syntax and exclusions. An explicitly selected version or flavor still
needs to exist in the target.

## Lower-level cluster wrapper

```sh
bash bin/cluster hosts INVENTORY.yml
bash bin/cluster ACTION CONFIG.yml [INVENTORY.yml]
```

`hosts` accepts an existing INI or YAML inventory and tests SSH and Python.
Other actions use the YAML or JSON config and optionally an inventory; the
default is `inventory/hosts.yml`.

| Action | Behavior |
|---|---|
| `project` | Inspect an existing CCF project using `config/ccf.example.yml` as a starting point. |
| `preflight` | Check installer config paths, `bootstrap.env`, license, Docker and explicitly inventoried hosts. |
| `plan` | Preview the selected installer phase with `--dry-run`; `ccf_installer_phase` defaults to `provision-infra`. This is **not** a saved Terraform plan or ingress verification. |
| `validate`, `status` | Fail explicitly: standalone installer commands with these names are not supported by this wrapper. |
| `apply` | Blocked until effective installer ingress can be verified. |
| `health` | Read Kubernetes node readiness using the configured kubeconfig. |

The installer playbook displays its configured image reference and tag before
running. A tag is not proof of product version or compatibility. The wrapper
supports the preview phases listed in the [installer guide](ccf-prerequisite-chain.md#optional-chain-limitation),
but not legacy stack or old stage selection. Preflight can contact registries
or Kubernetes; verify the selected image supports the phase. See the
[installer reference](operations-reference.md#optional-ccf-installer) for
mounts, networking and limitations.

The lower-level form `bash bin/cluster CCF_ACTION ENV_FILE` is also available
for the named CCF actions in the preceding table: `projects`, `context`,
`access-profile`, `standalone-profile`, `catalog`, `catalogs`, `repository`,
`repositories`, `catalog-app`, `catalog-apps`, `project-app`, `project-apps`,
`robot`, and `ensure-project`. It uses the supplied literal environment file.

## Direct Ansible playbooks

The common pattern is:

```sh
ansible-playbook -i inventory/hosts.yml playbooks/PLAYBOOK.yml -e @/secure/vars.yml
```

The inventory argument is needed for SSH-host workflows; localhost playbooks
can also use `-i localhost,`. `-e @FILE` can be repeated. Playbooks that use
CCF settings still need the selected CCF environment file. Copy and complete
the indicated example files before running: examples contain placeholders and
are not ready-to-run production configurations.

### CCF and installer playbooks

| Playbook | Purpose and inputs |
|---|---|
| `ccf-context.yml` | Resolve existing domain and organization. |
| `ccf-project.yml` | Create/reuse a project; `ccf_project_action=list` lists and `inspect` inspects. |
| `ccf-robot-user.yml` | Create/reuse a robot; domain-admin bootstrap and local credential storage. |
| `ccf-access-profile.yml`, `ccf-standalone-profile.yml` | Manage access and standalone profiles. |
| `ccf-catalog.yml`, `ccf-repository.yml`, `ccf-catalog-app.yml`, `ccf-project-app.yml` | Manage the named resources; their `*_action=list` variants list instead. See [operations](operations-reference.md#ccf-workflows). |
| `ccf-cloud-credential.yml`, `ccf-dns-credential.yml`, `ccf-certificate-profile.yml` | Independent credentials and certificate profile; use [resource inputs](../config/ccf-resources.example.yml) and the [provider guide](ccf-resource-provisioning.md). |
| `ccf-resource-creation.yml` | Run selected resource playbooks; select the `ccf_resources_manage_*` switches in the [provider guide](ccf-resource-provisioning.md). |
| `ccf-provision-cluster.yml` | Create or reuse a CCF Kubernetes cluster; use [cluster inputs](../config/ccf-cluster.example.yml). |
| `ccf-hosts-check.yml`, `ccf-installer-prerequisites.yml`, `ccf-installer.yml`, `ccf-cluster-health.yml` | The host, preflight, installer preview and node-health operations described above. |
| `ccf-post-install.yml` | Explicit ingress, DNS, HTTPS and workload checks; [examples and limits](ccf-prerequisite-chain.md#optional-read-only-post-install-checks). |
| `ccf-post-install-kubespray.yml` | Create or reuse a CCF Kubernetes version; mutation requires explicit approval. See the same [post-install guide](ccf-prerequisite-chain.md#optional-read-only-post-install-checks). |
| `collect-ccf-runtime-credentials.yml` | Collect selected CCF, Grafana and Tekton credentials and an optional local Vault initialization file privately; [instructions](ccf-runtime-credentials.md). |

For example, after preparing the two separate configuration files:

```sh
export AWC_ENV_FILE=/secure/team-a/awc.env
ansible-playbook playbooks/ccf-dns-credential.yml -e @/secure/team-a/resources.yml
ansible-playbook playbooks/ccf-certificate-profile.yml -e @/secure/team-a/resources.yml
ansible-playbook playbooks/ccf-provision-cluster.yml -e @/secure/team-a/cluster.yml
```

Independent invocations do not share Ansible facts. Transfer any needed
reported resource IDs explicitly; see the [resource guide](ccf-resource-provisioning.md).
Certificate profiles default to Let's Encrypt production and require an
operator-approved trust bundle and email. Staging is selectable with its own
appropriate trust roots. Other supported issuer and lookup modes are documented
in that guide; the profile bundle is distinct from the CCF API's TLS CA file.

### AWC, integrations and shared services

| Playbook | Purpose and inputs |
|---|---|
| `awc-bootstrap.yml` | Domain-admin bootstrap and optional cloud credential/robot creation; [orchestration inputs](../config/awc-provision.example.yml). |
| `awc-provision-resources.yml` | CCF resources and the selected AWC installation path. |
| `awc-provision.yml` | Compose bootstrap and resource/installation stages; use `./awc provision` or Ansible. |
| `awc-provision-from-prerequisites.yml` | Consume a prepared handoff and provision AWC; optional installer apply remains blocked. [Handoff guide](prerequisite-handoff.md). |
| `awc-install-helm.yml`, `awc-install-catalog.yml` | Independent installation methods; use their [Helm](../config/awc-helm.example.yml) or [catalog](../config/awc-catalog.example.yml) example. |
| `awc-data-service.yml` | List or deploy using the AWC environment file and integration inputs. |
| `awc-app-deployment.yml`, `awc-app-teardown.yml` | Independent v0 application deployment or removal. Removal changes the selected cluster; inspect it first. Inputs are in the playbook and module documentation. |
| `connect-awc-vault.yml`, `register-awc-storage-service.yml`, `reconcile-awc-deployment-roles.yml` | Independently connect Vault, register storage or inventory/reconcile roles. See [integration inputs](../config/awc-data-service-integrations.example.yml). |
| `awc-sso-config.yml` | Configure SAML/LDAP; use [SSO inputs](../config/awc-sso.example.yml). |
| `awc-teardown.yml` | **Destructive:** uninstall and delete the confirmed AWC project and its servers; [teardown inputs](../config/awc-teardown.example.yml). Experience clusters must be removed first. |
| `provision-shared-services.yml` | Provision a dedicated CCF project and VMs, without configuring services. |
| `deploy-shared-services.yml` | Provision the dedicated project and VMs, then configure selected identity/NFS services. |
| `shared-identity.yml`, `shared-nfs.yml` | Configure already reachable hosts in `idp_grp` and/or `nfs_grp`; [shared-service inputs](../config/shared-services.example.yml). |
| `record-deployment-manifest.yml` | Save target-scoped URLs and references to existing credential files; [manifest guide](deployment-manifests.md). |

Provisioning shared VMs commits changes for the entire CCF project. Use a
dedicated project and serialize deployments. Existing-host service playbooks
do not configure firewall or routing. For teardown, independently verify
targets and cloud cleanup; no example authorizes destruction by itself.

Detailed Ansible module options can be inspected with, for example,
`ansible-doc cldr.automation.ccf_catalog` or
`ansible-doc cldr.automation.awc_blueprint_deployment`. The playbook and
example variables describe how each module is called; not every module is a
standalone workflow.

## Utilities and all command-line options

Run `python3 scripts/NAME --help` for current usage. `-h` / `--help` is
available on the argparse utilities below. `FILE` means a path; `-` means
standard input only where explicitly shown. See the
[utility guide](../scripts/README.md) for examples, exact safety boundaries,
permissions and output handling.

| Utility | Arguments and options |
|---|---|
| `check-terraform-plan.py` | `PLAN_JSON` (or `-`). Offline preliminary check; no apply. |
| `check-terraform-destroy-plan.py` | `PLAN_JSON` (or `-`), `--prefix PREFIX`, `--targets FILE`. Both options required. No deletion. |
| `prepare-prerequisite-handoff.py` | `--environment FILE`, `--destination FILE`; optional `--stage terraform\|awc` (default `awc`), `--verified-aws-vpc-id ID`, `--confirm-aws-state-identity`, `--ingress-env-file FILE`. Required AWS verification depends on stage. |
| `prepare-aws-ccf-bootstrap.py` | `--environment FILE`, `--destination FILE`, `--verified-aws-vpc-id ID`, `--confirm-aws-state-identity`; optional `--ingress-env-file FILE`. Terraform outputs arrive on stdin; [procedure](ccf-prerequisite-chain.md). |
| `prepare-aws-acme-http-ingress.py` | `--security-group-id ID`, `--destination FILE`, `--ingress-env-file FILE` (or `AWC_ENV_FILE`); optional `--enable-http-ingress`. Defaults to disabled; [risk and procedure](prerequisite-handoff.md#public-certificates-and-port-80). |
| `stage-aws-ccf-inputs.py` | `--environment FILE`, `--environment-id ID`, `--config-dir DIR`, `--iam-csv FILE`, `--ssh-private-key FILE`, `--ssh-public-key FILE`, `--license-file FILE`, `--license-sha256 DIGEST`, `--verified-aws-vpc-id ID`, `--confirm-aws-state-identity`; optional `--ingress-env-file FILE`. Terraform outputs on stdin. |
| `collect-artifacts.py` | `--destination DIR`, `--target ID`, repeat `--file NAME=PATH`. Existing destination root; creates a new private target directory. |
| `fetch-ssh-artifacts.py` | `--host HOST`, `--user USER`, `--destination DIR`, `--target ID`, repeat `--file NAME=/REMOTE/PATH`; optional `--port PORT`, `--max-bytes N`, `--timeout SECONDS`. Preverify the SSH host key. |
| `fetch-ssm-artifacts.py` | `--region REGION`, `--account ID`, `--instance-id ID`, `--bucket NAME`, `--destination DIR`, `--target ID`, repeat `--file NAME=/REMOTE/PATH`, `--acknowledge-s3-staging`; optional `--prefix PREFIX`, `--max-bytes N`. Staged S3 object versions persist. |
| `extract-workload-kubeconfig.py` | `--cluster NAME`, `--remote-cluster FILE`, `--destination DIR`, `--target ID`; Kubernetes Secret JSON on stdin. |
| `inspect-teardown-stage.py` | `--home ABSOLUTE_DIR`. Read-only marker inspection, not proof that resources are absent. |
| `inspect-aws-project-iam.py` | `--account ID`, `--project NAME`, `--region REGION`. Read-only inventory, not ownership verification. |
| `inspect-kubernetes.py` | `INPUT_JSON` (or `-`). Summarize a node or pod list. |
| `verify-dns.py` | One or more `HOST` arguments; repeat optional `--expect IP`. |
| `verify-ccf-ingress.py` | `--kubeconfig FILE`, `--context NAME`, repeat `--host HOST`; optional paired `--issuer-name NAME --issuer-kind Issuer\|ClusterIssuer`. |
| `verify-ccf-workloads.py` | `--kubeconfig FILE`, `--context NAME`; optional repeatable `--namespace NAME`. |
| `probe-https.py` | Repeat `--url URL`; optional `--oidc-issuer URL`, `--ca-file FILE`. At least one target is needed. |
| `generate-cost-tags.py` | `--prefix NAME`, `--owner NAME`, `--environment NAME`; optional repeatable `--tag KEY=VALUE`. Prints JSON; changes no resources. |
| `summarize-costs.py` | `LEDGER_JSON` (or `-`). Summarizes supplied records, not provider billing. |

`diagnose-cluster.py` has two subcommands:

```text
ccf --kubeconfig FILE --context NAME
    [--secrets-namespace NS --secrets-pod POD --secrets-backend vault|bao]
experience --hub-kubeconfig FILE --hub-context NAME --cluster NAME
    [--workload-kubeconfig FILE --workload-context NAME]
```

The secret-backend options and workload context options must be supplied in
their respective groups. These are read-only diagnostics except that requesting
backend status uses Kubernetes exec. Use trusted kubeconfigs.

`awc_service_oauth.py info --console-url URL [--ca-file FILE]` reads Console
metadata. `kafka`, `nifi` and `ssb` accept `--broker HOST:PORT` (required),
`--console-url URL`, `--env-file FILE`, `--ca-file FILE`, `--broker-ca-file
FILE`, `--output-dir DIR` and `--description TEXT`; `nifi` additionally accepts
`--truststore-password-file FILE`. These client commands create or reuse private
credential-bearing artifacts; see [OAuth instructions](../scripts/README.md#awc-kafka-nifi-and-ssb-oauth)
before running. For every subcommand, use `python3 scripts/awc_service_oauth.py
SUBCOMMAND --help` for details.

`read-env.py FILE` is an internal literal dotenv reader. Its JSON output contains
all values, potentially including credentials: do not print or save it in an
unprotected location. `validate-ccf-post-install.py` is an internal validator
that reads its structured settings from stdin. `artifact_paths.py` and
`terraform_ingress_policy.py` are imported helpers, not command-line workflows.

## Terraform and Make

This repository contains optional `terraform/aws-dns`,
`terraform/aws-infrastructure-identity`, and `terraform/aws-acme-http-ingress`
modules. Read each module's variables,
provider requirements and the [utility safety guide](../scripts/README.md#infrastructure-utilities)
before using Terraform. These modules do not install CCF or AWC. Plan files,
state and outputs can contain secrets. Review a saved plan and its full
effects before any authorized apply; the plan checker has limited coverage.

`make help` displays wrapper help; `make menu`, `make projects` and
`make context` are CCF shortcuts. `make test` runs the local Python test suite.
`AWC_ENV_FILE=/absolute/path make projects` selects a CCF environment file.

## Private outputs and recovery

Generated robot credentials, SSH material, AWC access keys, runtime
credentials and deployment manifests are scoped to their target; see
[credential storage](awc-credential-storage.md),
[runtime credential collection](ccf-runtime-credentials.md) and
[deployment manifests](deployment-manifests.md). Manifest entries reference
credential files rather than copying their contents. Independently verify that
the selected CCF origin and Kubernetes context identify the same deployment.
Do not delete journals or blindly replay requests after uncertain writes.
