# Optional CCF installation before AWC

The prerequisite deployers create cloud infrastructure, not CCF. After
reviewing and applying the selected deployer's plan, prepare the shared
environment and output handoff described in `prerequisite-handoff.md`.
Configure and review the CCF installer's bootstrap using the applied
infrastructure details, a verified installer image and license. The output
handoff does not install CCF by itself.

## Optional AWS managed bootstrap

The AWS E2E reference renders a profile after applying prerequisites. Its
managed-foundation path then selects an applied private subnet, stages separate
AWS infrastructure credentials and SSH keys, resolves the subnet's AZ, and
runs the installer. This repository provides a narrower renderer: it binds the
verified VPC and explicitly selected private subnet from the same Terraform
outputs used by the shared handoff. It does not render the complete reference
profile or perform the reference's managed-phase wrapper and mutating
post-install steps.

Add `ccf_bootstrap` to the same **private, mode 0600** YAML used for the
handoff. Secrets are literal values, not Ansible lookups or environment
expansions; protect the source file and all copies. Values must be nonempty
single-line strings. Only the renderer's documented-in-code AWS reference
allowlist is accepted. Do not copy the example secrets or image tags into a
deployment.

```yaml
ccf_bootstrap:
  private_subnet: demo-csk-private-01 # one of prerequisites.private_subnet_names (or IDs)
  availability_zone: us-east-1a    # independently verify for this subnet
  env:
    FLUX_OCI_URL: oci://registry.example.test/ccf
    FLUX_OCI_TAG: verified-bundle-version
    REGISTRY_SERVER: registry.example.test
    REGISTRY_USERNAME: replace-in-protected-file
    REGISTRY_PASSWORD: replace-in-protected-file
    DNS_PROVIDER: route53
    BASE_HOST: ccf.example.test
    INFRA_CLUSTER_NAME: demo-ccf
    INFRA_KUBERNETES_ACCESS_HOSTS: "192.0.2.0/24" # replace with your permitted sources
    INFRA_KUBERNETES_VERSION: v1.36.6
    INFRA_KUBERNETES_NETWORK_PLUGIN: calico
    INFRA_CONTROL_PLANE_COUNT: "1"
    INFRA_WORKER_COUNT: "3"
    INFRA_CONTROL_PLANE_FLAVOR: m7i.large
    INFRA_WORKER_FLAVOR: m7i.large
    INFRA_CLOUD_CREDENTIALS_FILE: infra/cloud-credentials.env
    INFRA_SSH_PUBLIC_KEY_PATH: infra/ssh/id.pub
    INFRA_SSH_PRIVATE_KEY_PATH: infra/ssh/id
    INFRA_WORK_DIR: .kubernetes-install
    INFRA_KUBECONFIG: .kubernetes-install/kubeconfig
  # Optional independent reference defaults, all disabled unless selected:
  # defaults:
  #   service_hosts: true
  #   aws_s3_from_outputs: true
  #   email: true
  #   certificate_from_dns: true
  #   route53_zone: {zone: private, domain: example.test}
```

Provide the applicable DNS, certificate, S3 backup, email, host and other
allowlisted settings in `env` for the specific installer image. Unless
explicitly overridden, the AWS E2E `config/awc.env.example` supplies SMTP
sender, control-plane/worker flavors `c5.2xlarge`, 1 control plane, 3
workers, 50/100 GB disks, Calico and Kubernetes `v1.36.6`. These are
deployment inputs to review, not universal sizing or version recommendations.
The production registry default is `container.repository.cloudera.com/awc`;
a non-default Flux registry requires an explicit `REGISTRY_SERVER`. Registry
credentials and the independently selected Flux URL/tag are always required.
`INFRA_KUBERNETES_ACCESS_HOSTS` is required because installer build
`2.0.0-b.27` documents a world-open default. Restricted values do not prove
that other installer-created ingress is safe, especially with a custom
Terraform variables file.
Alternatively, put the common restricted `EXTERNAL_CIDRS` in a private
`awc.env` under `config/` and pass its absolute path to both the bootstrap
renderer and input-staging command below, or set `AWC_ENV_FILE` to that path.
An optional `INFRA_KUBERNETES_ACCESS_HOSTS` can narrow the common list, but
cannot include sources outside it. Conflicting YAML values and world-open
CIDRs are rejected. Exported values override file values, including when
empty. An empty specific value falls back to the common list; if both are
empty, YAML is unchanged. This setting controls the Kubernetes API, not
every bastion or load-balancer rule. NLB security-group creation is not yet
automated here. For DNS-01, HTTP-01 and the existing bastion port 80 risk, see
[Public certificates and port 80](prerequisite-handoff.md#public-certificates-and-port-80).
`INFRA_TERRAFORM_VARS_FILE` suppresses the flavor defaults. Workload VM
resolvers default to `CLUSTER_VAR_dns_server_first=1.1.1.1` and
`CLUSTER_VAR_dns_server_second=8.8.8.8`; override both with reachable internal
resolvers for private clusters when needed. These are not controller DNS checks
and do not configure network access. No installer image, DNS provider, secret,
or network access mode is selected automatically. Input paths must be relative to the mounted config
directory and cannot contain `.` or `..` path components.

The optional switches derive the reference's `app`, `api`, `grafana`,
`prometheus`, `tekton`, `eks-proxy`, `storybook`, `agent`, `mailbox` and
`mcp` hosts under the explicit `BASE_HOST`; explicit `CLUSTER_VAR_*_host`
values win. S3 mapping uses the applied `s3_bucket_name` output, explicit
S3 region if supplied or the attested AWS region, and the reference S3
endpoint and `repo2` defaults; it never creates a bucket or supplies keys.
Email defaults require explicit `EMAIL_SENDER` and `EMAIL_FROM`, and derive
the reference SMTP sender, port and key path without supplying credentials.
Certificate derivation selects ACME only for explicit Route53 or Cloudflare
DNS, requires `ACME_EMAIL`, and preserves an explicitly supplied issuer.
With DNS `none` no issuer is inferred. `route53_zone` separately opts into
mapping the selected public or private deployer output, requires its exact
domain, and checks that `BASE_HOST` is within that zone. It does not create
records, associate a private zone, or configure the independent CCF DNS
credential. Do not select any of these defaults when using an independent
provider or custom setting that they would misrepresent.

After separately reviewing and applying Terraform, verify the AWS account,
region, state, VPC, selected subnet membership and AZ. Then pipe that same
state's outputs to a **new** file inside the protected config directory.
From this repository root, save its absolute path before changing to the
Terraform deployer directory. Use a unique, stable environment ID as the final
config directory name, and create it privately:

```sh
export AUTOMATION_ROOT="$PWD"
umask 077
mkdir -p "$AUTOMATION_ROOT/.artifacts/coepse/ccf-envs/coepse"
# Change to the reviewed Terraform deployer directory before running:
terraform output -json | python3 "$AUTOMATION_ROOT/scripts/prepare-aws-ccf-bootstrap.py" \
  --environment "$AUTOMATION_ROOT/config/shared-environment.local.yml" \
  --ingress-env-file "$AUTOMATION_ROOT/config/awc.env" \
  --destination "$AUTOMATION_ROOT/.artifacts/coepse/ccf-envs/coepse/bootstrap.env" \
  --verified-aws-vpc-id vpc-REPLACE \
  --confirm-aws-state-identity
```

Optionally stage the AWS prerequisite deployer's IAM CSV, an existing matching
unencrypted SSH keypair, and the signed license in that same directory:

```sh
terraform output -json | python3 "$AUTOMATION_ROOT/scripts/stage-aws-ccf-inputs.py" \
  --environment "$AUTOMATION_ROOT/config/shared-environment.local.yml" \
  --ingress-env-file "$AUTOMATION_ROOT/config/awc.env" \
  --environment-id coepse --config-dir "$AUTOMATION_ROOT/.artifacts/coepse/ccf-envs/coepse" \
  --iam-csv "$AUTOMATION_ROOT/config/secrets/iam-credentials.csv" \
  --ssh-private-key "$AUTOMATION_ROOT/config/secrets/ssh-key" --ssh-public-key "$AUTOMATION_ROOT/config/secrets/ssh-key.pub" \
  --license-file "$AUTOMATION_ROOT/config/secrets/license.txt" --license-sha256 "$CCF_LICENSE_SHA256" \
  --verified-aws-vpc-id vpc-REPLACE --confirm-aws-state-identity
```

Provide the independently checked lowercase SHA-256 digest of the license;
the installer, not this script, verifies the license signature. The CSV must
be the deployer's single-row format and its IAM username must match the
`iam_user_name` output from the same reviewed state. The script writes the
AWS access key, secret key and selected region to the relative
`INFRA_CLOUD_CREDENTIALS_FILE`, and the selected SSH files and `license.txt`
to their configured locations. It verifies the SSH pair; it never generates
or replaces keys. The YAML, IAM CSV, private key and license must be private
regular files; files and directories under the config directory are private.
The private `.ccf-environment.json` binds the directory to the environment
ID, AWS account, region, VPC, subnet and CCF cluster name. A matching rerun
reuses identical files; conflicting content, an identity mismatch, unbound
pre-existing inputs or symlinked target directories fail without overwriting.
For initial binding the directory must contain only the reviewed
`bootstrap.env`, so existing unbound state cannot be silently adopted.
Use distinct IDs and directories for distinct deployments, keep them private
and preserve their state. The binding cannot verify AWS account ownership,
credential permissions, key origin or license validity. Credential/key
rotation and migration of pre-existing unbound files require separate review;
do not remove the identity file to bypass a conflict. The script does not
install CCF or run Terraform.

The renderer refuses to overwrite a file and creates it mode 0600. It never
calls cloud APIs, Terraform apply or the installer. The explicit confirmation
is an operator attestation, not verification by the script. It cannot verify
that a subnet belongs to the VPC or that the selected AZ is correct. Its
private subnet selection does not establish restricted security-group ingress
or private networking for all resources. The installer can create its own
infrastructure outside the prerequisite Terraform plan; its effective ingress
has not been verified by this renderer.
Stage the matching AWS credentials file and SSH key pair securely in the
config directory, either as above or through an independently reviewed
process; keep the directory and generated Terraform state private.
Review all generated values against the installed product version before
planning. The renderer does not resolve `CLUSTER_VAR_default_host`, discover
images or versions, generate a license,
configure CCF post-install/DNS or create workload identity. Installer
validation and a reviewed plan are still required; no live AWS deployment
has been verified.

## Optional read-only post-install checks

The reference checks ingress hosts and certificate readiness before checking
DNS and HTTPS. For explicitly chosen hosts, use the independent read-only
checks below with the correct kubeconfig and context:

```sh
python3 scripts/verify-ccf-ingress.py --kubeconfig "$PWD/.artifacts/coepse/kubeconfigs/ccf.yaml" \
  --context ccf-context --host app.ccf.example.test --host api.ccf.example.test \
  --issuer-kind ClusterIssuer --issuer-name letsencrypt
python3 scripts/verify-dns.py app.ccf.example.test api.ccf.example.test
python3 scripts/probe-https.py --url https://app.ccf.example.test/ \
  --url https://api.ccf.example.test/
```

Omit both issuer options to check ingress presence only. When specified,
each host must have an ingress TLS secret linked to a ready, current
cert-manager Certificate in the same namespace with the requested issuer and
matching DNS name. This is a snapshot, not an ACME challenge tracker, trusted
TLS verification, rollout poll, DNS record update or load-balancer
configuration; the separate HTTPS probe validates TLS using the caller's
trust store. These checks do not modify the cluster, DNS or certificates.

For bounded retries and workload readiness checks, run the standalone
`playbooks/verify-ccf-post-install.yml` with explicit targets, for example:

```yaml
ccf_post_install_kubeconfig: "{{ lookup('env', 'PWD') }}/.artifacts/coepse/kubeconfigs/ccf.yaml"
ccf_post_install_context: ccf-context
ccf_post_install_hosts: [app.ccf.example.test, api.ccf.example.test]
ccf_post_install_issuer_name: letsencrypt
ccf_post_install_issuer_kind: ClusterIssuer
ccf_post_install_check_dns: true
ccf_post_install_urls: [https://app.ccf.example.test/, https://api.ccf.example.test/]
ccf_post_install_check_workloads: true
ccf_post_install_namespaces: [taikun]
ccf_post_install_retries: 120
ccf_post_install_delay: 15
```

Invoke it with `ansible-playbook playbooks/verify-ccf-post-install.yml -e @your-settings.yml`.
Each enabled check has its own retry limit. Workload checks cover Deployments,
StatefulSets and DaemonSets; all selected workloads must be ready, without
product-specific readiness waivers. Omitting namespaces selects all namespaces.
Omit both issuer fields to check ingress presence without cert-manager.
Set `ccf_post_install_ca_file` to a trusted CA bundle for HTTPS when necessary;
TLS validation is never disabled. DNS and HTTPS targets must be chosen
explicitly; host labels alone do not identify a DNS zone.

Supplemental ingress creation is not automated: ingress controllers can
change load balancers or security-group rules, and this workflow cannot
verify the effective IPv4 and IPv6 ingress rules before such changes.

CCF Kubernetes version registration is a separate, optional operation:

```sh
ansible-playbook playbooks/configure-ccf-kubernetes-version.yml \
  -e ccf_kubespray_apply_approved=true
```

It reads the normal CCF environment file and authentication settings, reuses
an existing non-deprecated Kubernetes version, and creates a missing entry
only with explicit approval. `CCF_KUBESPRAY_VERSION` and
`CCF_KUBESPRAY_KUBERNETES_VERSION` in the environment or environment file,
or the `ccf_kubespray_version` and `ccf_kubespray_kubernetes_version` Ansible
variables, override the reference environment defaults `v2.30.0` and
`v1.36.2`. Check that these versions are supported by the installed CCF
release before approval. A failed or unverified write requires inspection
before retrying.

These workflows do not configure Traefik, supplemental ingresses or cloud DNS records, restart failed
ACME resources, upload a domain license, rename identity resources, or clean
up bootstrap domains. They do not prove cloud resource ownership, routability
or certificate trust beyond the explicitly configured HTTPS probes. No live
CCF environment has been verified.

## Optional chain limitation

Automated CCF installer apply is currently blocked because its effective
security-group ingress cannot be verified before execution. An approval flag,
private subnet or reviewed external Terraform plan does not establish that the
installer itself cannot create unrestricted ingress. Install CCF through an
independently secured process before using the AWC workflow.
**TODO — CCC:** support CCF installation on existing CCC infrastructure after
the selected installer release and its OpenStack and Flux ingress configuration
can be reviewed and effective ingress verified. Until then, CCC-backed AWC
workflows require an existing CCF.
The installer playbook displays the configured image reference and tag before
running. A digest-only or untagged image is shown with no version specified;
the tag is an image label, not a verified product version.

The inspected `2.0.0-b.27` installer supports managed infrastructure or an
existing Kubernetes cluster (`DEPLOY_INFRA=false` with a kubeconfig). Its
native phases include `provision-infra`, `bootstrap-hosts`,
`install-kubernetes`, `prepare`, `license`, `secrets`, `node-pools`,
`cluster-vars`, `cluster-secrets`, `bootstrap-flux`, `wait-flux`,
`configure-monitoring`, `wait-cert-manager`, `vault-init`, `vault-unseal`,
`vault-configure`, `vault`, `all` and `scale-workers`. The installer can run
individual phases. Set `ccf_installer_phase` in the installer config to preview
one with `bash bin/cluster plan CONFIG.yml`; it defaults to `provision-infra`.
The wrapper does not expose phase apply or recovery operations. A command
preview is not a saved resource plan, and installer preflight can contact
registries or Kubernetes. The first `scale-workers` run cannot be a dry run;
verify the selected image supports the requested phase.
Even with externally provisioned Kubernetes, later Flux-managed services can
change network exposure; external infrastructure alone does not clear the
ingress blocker.

The inspected installer documents that Vault initialization writes
`.secrets-vault-init.json` and timestamped copies next to `bootstrap.env`.
These can contain root tokens and unseal or recovery keys. Keep the existing
environment's configuration directory private and backed up; do not delete
the stable file merely because the installation succeeded, since a later
unseal may use it. The [runtime credential collector](ccf-runtime-credentials.md)
can optionally retain a local copy per environment, or use the explicit
file-copy utility in the [artifact guide](../scripts/README.md#infrastructure-utilities).
Neither validates the Vault keys or proves the file belongs to the cluster.

The optional chain accepts these variables, but selecting `awc_install_ccf: true`
now fails before installation or AWC provisioning:

```yaml
awc_install_ccf: true
awc_ccf_apply_approved: true
ccf_config_dir: "{{ lookup('env', 'PWD') }}/.artifacts/coepse/ccf-envs/coepse"
ccf_install_image: registry.example.test/ccf-installer:verified-version
```

`ccf_config_dir` must contain the reviewed `bootstrap.env` and `license.txt`.
Supply `ccf_kubeconfig` for an external Kubernetes foundation when needed,
and configure the existing CCF and AWC inputs as documented separately.
The approval flag is an operator attestation, not a saved-plan integrity
check, and does not bypass the block. Installer output may contain sensitive
operational information.

Run the optional chain with the protected variables generated by the handoff:

```sh
ansible-playbook -i inventory/hosts.yml playbooks/install-ccf-and-awc-from-prerequisites.yml \
  -e @"$PWD/.artifacts/coepse/new-awc-vars.json"
```

Set `awc_install_ccf: false` or omit it to use an already-running CCF; the
existing `deploy-ccf-cluster-and-install-awc-app.yml` remains independently usable. Terraform is not
invoked by this chain. No live cloud or CCF deployment is verified.
