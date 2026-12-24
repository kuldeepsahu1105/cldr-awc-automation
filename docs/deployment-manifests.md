# Private deployment manifests

Shared-service provisioning records its CCF Console URL, saved inventory path,
and locally known SSH private-key path. After successful shared-service
configuration, it adds configured Keycloak and LDAP web UI URLs when available.
These are configured addresses, not proof of external reachability. Existing
host-only identity and NFS playbooks do not automatically record a manifest.
Shared inventory files are bound to the CCF origin, organization and project.
An existing inventory is updated only for the same target; a different or
unbound legacy file is never overwritten. Choose a new path when migrating an
old inventory, or retain it separately.

Manifests are stored under `~/.cldr-awc-automation/manifests` with private
`0700` directories and `0600` files. Set `CLDR_MANIFEST_HOME` to an existing
absolute user-owned directory to select a different home. Its path may not
contain symlinks, and it must not be group- or world-writable. A digest of the
canonical HTTPS control-plane origin, organization scope and project ID names
each file; the full identity is checked before updating. Updates merge named
entries for the same identity, replacing only supplied names. Separate targets
cannot overwrite one another. Keep backups private.

To add URLs, SSH paths, or references to existing credential files for any
environment, copy `config/deployment-manifest.example.yml` into the git-ignored
`.artifacts/coepse/` directory, update the exact origin, scope, environment and known values, then:

```sh
ansible-playbook -i localhost, playbooks/record-deployment-manifest.yml -e @"$PWD/.artifacts/coepse/manifest-vars.yml"
```

Use the same identity as the existing manifest to merge updates. Paths are
references, not copies; credential files stay in their existing secure stores.
For AWC-generated keys, see `docs/awc-credential-storage.md`. For credentials
held in a vault or otherwise without a local file, retrieve them through that
system rather than placing the secret in a manifest. Never put credentials,
tokens or other secrets in identifiers, paths, or URLs. URL userinfo, query
strings and fragments are rejected; provided paths and endpoints are not
checked for existence or reachability. SSH private keys are never copied.

For read-only collection of CCF, Grafana and Tekton credentials, see
`docs/ccf-runtime-credentials.md`.
