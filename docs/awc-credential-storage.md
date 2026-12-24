# AWC admin SSO credential storage

When AWC authentication uses an admin username and password, the automation
creates an access key once and reuses it across AWC modules on the same host.
The key is scoped to the canonical HTTPS Console origin and exact admin
username. Different origins or usernames use separate files; changing the key
description does not rotate an existing key. Explicit bearer tokens and client
credentials do not use this store.

The default location is `~/.cldr-awc-automation/access-keys`. Set
`AWC_CREDENTIAL_HOME` to an existing absolute, user-owned directory to use
`$AWC_CREDENTIAL_HOME/.cldr-awc-automation/access-keys` instead. The home must
not be group- or world-writable and its path must not contain symlinks. Store
directories and files are restricted to modes `0700` and `0600`; keep backups
equally private. Run automation under the same local account and home to reuse
the credentials. Check mode does not create an admin SSO key.

## Recovery and rotation

The automation reserves a target before requesting a key. If the result is
uncertain, a `.pending` file prevents automatic retries from creating duplicate
keys. A valid saved key is reused even if its first token exchange fails.
Invalid or inaccessible local state is reported rather than silently replaced.

Stop concurrent automation for the affected target. Inspect the private
`.pending` file's identity and the Console's access keys; reconcile or revoke
any key from the uncertain attempt before moving the affected marker aside to
a secure location. If the credential file is invalid, reconcile its remote key
before moving it aside as well. Then retry. Do not remove another target's
files. After deliberate key revocation or rotation, stop concurrent automation
and move the affected saved credential file aside securely; the next normal
admin SSO run creates a replacement. Preserve private backups only as long as
needed and follow the organization's secret-retention policy.
