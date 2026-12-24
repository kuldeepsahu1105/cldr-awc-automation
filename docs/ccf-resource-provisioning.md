# Independent CCF resources

These playbooks use the existing `awc.env` CCF authentication and organization
selection, without creating or changing a cluster or project. Run them with
`ansible-playbook -i inventory/hosts.yml PLAYBOOK -e @resource-vars.yml`.
Each successful operation reports an ID and exact name in its registered
`ccf_certificate_result`, `ccf_dns_credential_result`, or
`ccf_cloud_credential_result` variable.
Copy `config/ccf-resources.example.yml` as a starting point for the variables.
The corresponding standalone collection modules are
`cldr.automation.ccf_certificate_profile`, `cldr.automation.ccf_dns_credential`,
and `cldr.automation.ccf_cloud_credential`. The generic `ccf_resource` module
remains available for existing callers.

`playbooks/configure-ccf-credentials-and-profiles.yml` orchestrates selected independent
operations. Set one or more of `ccf_resources_manage_cloud`,
`ccf_resources_manage_robot`, `ccf_resources_manage_access`,
`ccf_resources_manage_standalone`, `ccf_resources_manage_dns`, and
`ccf_resources_manage_certificate` to `true`. If robot management is selected,
cloud credentials run first with domain-admin authentication, then the robot is
created or reused with domain-admin credentials. Subsequent selected operations
use its verified, locally stored credentials. Do not preselect
`awc_ccf_robot_credentials` or disable `awc_use_robot_for_ccf` in this mode.
Without robot management, the selected operations use the configured CCF
authentication. Individual playbooks remain independently runnable.

For orchestration in the same Ansible run, import the DNS and certificate
playbooks before project or cluster deployment. They expose the localhost facts
`ccf_dns_credential_id` and `ccf_certificate_profile_id`; the cloud credential
playbook exposes `ccf_cloud_credential_id`. Pass the first two as
`ccf_project_dns_credential_id` and `ccf_project_certificate_profile_id` to
the project playbook, together with the appropriate explicit
`ccf_project_dns_enabled` and `ccf_project_cert_trust_enabled` settings. Separate
Ansible invocations must explicitly transfer the reported IDs. These playbooks
do not themselves enforce deployment ordering or attach the profiles.

For domain-admin authentication set `CCF_EMAIL` and `CCF_PASSWORD`; for an
existing robot set `CCF_ACCESS_KEY` and `CCF_SECRET_KEY` instead. Configure
exactly one pair. Robot keys saved by the robot playbook are not automatically
loaded into these workflows. Supply them through the existing environment
configuration, and grant the robot the necessary CCF resource scopes.
The reference provisions the AWS cloud credential before its robot account
using a bearer-authenticated client. The available API snapshot allows bearer
or Basic authentication but does not document a required role or robot scope
for this operation. Domain-admin login and robot keys are both accepted by
these modules; actual authorization depends on CCF. HTTP 403 is reported
explicitly and no authentication method is assumed to have permission.

* `playbooks/configure-ccf-certificate-profile.yml`: set `ccf_certificate_name` and
  optionally `ccf_certificate_issuer` (`self-signed`, `letsencrypt`, `custom-ca`,
  `venafi`, or `none`); ensure defaults to `letsencrypt`. `none` requires an
  existing profile. For Let's Encrypt set `ccf_certificate_acme_email` and
  `ccf_certificate_trust_bundle`; `ccf_certificate_acme_server` defaults to
  `production` and can explicitly be set to `staging`. For example:

  ```yaml
  ccf_certificate_trust_bundle:
    - name: approved-issuer-roots
      pem_bundle: "{{ lookup('ansible.builtin.file', lookup('env', 'PWD') ~ '/.artifacts/coepse/secrets/approved-ca-bundle.pem') }}"
  ```

  Supply the reviewed CA certificates for the selected issuer and environment;
  staging and production have different trust anchors. This does not download,
  choose, or attest to their identity or validity as CA certificates, and
  supplying staging roots does not guarantee staging works. For other issuer
  modes the same input is optional. When supplied, it is included on creation
  and checked against the CCF trust-bundle inventory on reuse; a mismatch or
  unavailable inventory fails without updating the profile. PEM files must
  contain only valid X.509 certificates, not private keys. The profile trust
  bundle is distinct from `CCF_CA_FILE`, which verifies TLS to the CCF API and
  remains enabled. `deploy-ccf-cluster-and-install-awc-app.yml` and `configure-awc-profiles-and-deploy-awc.yml` validate
  these certificate inputs before their bootstrap or resource writes; validation
  cannot establish CA provenance. Custom CA creation needs
  `ccf_certificate_provider_config` with `customCaCert` and `customCaPrivateKey`.
  Venafi TPP needs `venafiType: TPP`, `venafiBaseUrl`, `venafiZone` and
  `venafiAccessToken`; Venafi Cloud needs `venafiType: Cloud`, `venafiBaseUrl`,
  `venafiZoneUuid` and `venafiApiKey`. For an issuer not supported for creation,
  such as DigiCert, set `ccf_certificate_action: lookup` and its exact reported
  issuer as `ccf_certificate_issuer`. Creation does not attach or set a default.
* `playbooks/manage-ccf-dns-credential.yml`: for default AWS ensure, set `ccf_dns_credential_name` and
  `ccf_dns_credential_domain`, `ccf_dns_zone_type` (`public` or `private`),
  and boolean `ccf_dns_use_lets_encrypt`. To create an AWS Route 53 credential,
  additionally set `ccf_dns_hosted_zone_id` and `ccf_dns_aws_region`.
  For provider-agnostic lookup instead set `ccf_dns_credential_action: lookup`,
  `ccf_dns_credential_name`, and `ccf_dns_credential_domain`. The playbook
  ignores AWS-specific zone type, issuer, region, and hosted-zone variables in lookup mode. Lookup
  requires a unique unlocked credential whose valid domain filter covers the
  requested domain, and reports its provider along with its name and ID. It
  does not create, attach, or validate provider credentials.
  For non-AWS creation set `ccf_dns_provider` to `cloudflare`, `pdns`,
  `rfc2136`, `azure`, or `gcp`, and `ccf_dns_provider_config` respectively to:
  `apiToken`; `pdnsApiUrl`, `pdnsApiKey` and optional `pdnsServerId`;
  `tsigKeyName`, `tsigSecret`, `tsigAlgorithm`, `nameServer`;
  `azureTenantId`, `azureSubscriptionId`, `azureResourceGroup`, `azureClientId`,
  `azureClientSecret`; or `gcpProject`, `gcpServiceAccountJson`. Set
  `ccf_dns_use_lets_encrypt` for each provider. ExternalDNS is the controller,
  not a provider credential; select its actual backing provider. Other providers
  can be looked up, but their creation contracts have not been verified.
  To select workload identity, set `authMethod: workload-identity` and
  `authVariant` in `ccf_dns_provider_config`: AWS supports `irsa` (with
  `awsRoleArn`) or `pod-identity`, Azure supports `azure-wi`, and GCP supports
  `gke-wi` (with `gcpServiceAccountEmail`). Supply the same non-secret
  provider identifiers as above, but omit AWS access keys, Azure client secret,
  or GCP service-account JSON respectively. The playbook does not create,
  configure, or verify the cluster's federated identity, trust, and DNS permissions.
* `playbooks/configure-ccf-cloud-credential.yml`: choose `ccf_cloud_provider` (`aws`,
  `azure`, `gcp`, or `ccc`; default `aws`) and set `ccf_cloud_credential_name`.
  For AWS set `ccf_cloud_aws_region` and `ccf_cloud_vpc_mode` (`Import`,
  the default, or `Create`). Import requires `ccf_cloud_vpc_id`; create must
  not supply an existing VPC ID or imported subnets. To create an AWS credential
  additionally set `ccf_cloud_private_only` (boolean),
  `ccf_cloud_ip_mode` (`Ipv4` or `DualStack`), `ccf_cloud_az_count` (positive
  integer), and, for import mode, `ccf_cloud_subnets`, for example
  `[{awsSubnetId: subnet-123, subnetType: Private}]`. Optionally set
  `ccf_cloud_efs_id` to an EFS ID, or an empty string to require EFS disabled.
  For Azure supply `ccf_cloud_provider_config` containing `azureSubscriptionId`,
  `azureClientId`, `azureClientSecret`, `azureTenantId`, and `azureLocation`.
  For GCP supply `region` and integer `azCount` in that mapping and set either
  `ccf_cloud_gcp_service_account_file` to a controller-local JSON file, or
  `ccf_cloud_gcp_service_account_json` to protected JSON content.
  To import Azure subnets set `vnetMode: Import` and `subnets` to a list of
  `{subnetName: NAME}` objects; to import GCP subnets set `vpcMode: Import`
  and `subnets` to a list of subnet names. These are CCF API fields, not
  subnet IDs or Terraform output maps.
  For CCC (CloudCore) supply `cloudCoreUser`, `cloudCorePassword`,
  `cloudCoreUrl` (HTTPS), `cloudCorePublicNetwork`, `cloudCoreRegion`,
  `cloudCoreProject`, and `cloudCoreDomain`; project and domain may be omitted
  with `applicationCredEnabled: true`. Optional CloudCore network import,
  Manila and load-balancer settings use the API field names. TLS verification
  is enabled by default; `skipTlsFlag: true` explicitly disables verification
  by CCF and should only be used with an understood security risk.
  DNS and certificate providers are independent of cloud-provider selection.

For AWS creation, provide `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`
through the controller environment. These are write-only and are not compared
or rotated on reuse. Creating credentials does not attach them to a project.
Provider configuration may contain secrets: use Ansible Vault or protected
variables and protect the GCP JSON file. Provider secrets are write-only;
reusing an existing credential does not verify or rotate them.

The DNS list does not normally expose the hosted-zone ID or region, and the
AWS list does not normally expose subnet associations or `privateOnly`.
If any of those settings is supplied for an existing credential, reuse fails
unless CCF returns and matches it. For reuse against versions that omit them,
omit these creation-only settings only after independently verifying the actual
configuration; the playbook verifies only the settings supplied and exposed.
After creation, CCF's response and available list fields are checked, but
hidden settings still require independent verification. Repeat runs with the
same complete creation inputs may therefore fail rather than assume a match.
IP mode, AZ count and EFS are checked when provided. No workflow verifies the
network's actual connectivity or exposure; configure that separately.
CCF inventory may not report subnet selections or workload identity roles;
reuse with those supplied settings fails unless CCF returns a matching value.
Let's Encrypt and self-signed issuers require an appropriate issuance and trust
design.

Provider-specific settings that CCF does not return cannot be verified on reuse;
omit them only after independent verification. Some providers' complete create
inputs therefore cannot be reused as-is. The examples describe supported API
fields, not a guarantee of authorization or availability on every CCF version.
Existing credentials and custom CA profiles are not rotated or updated.
Concurrent creates cannot be made atomic by these API calls. After any failed
or uncertain creation, inspect CCF before retrying.
