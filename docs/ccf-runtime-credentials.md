# Collect CCF runtime credentials

The independent collector reads selected CCF, Grafana and Tekton credentials
without changing Kubernetes or printing credential values. Copy
`config/ccf-runtime-credentials.example.yml` into the git-ignored
`.artifacts/coepse/` directory and set
the exact control-plane origin, non-secret scope and environment, absolute
kubeconfig, explicit context and expected `kube-system` namespace UID.
Independently verify that the supplied context, UID and origin refer to the
same deployment; the collector cannot infer that relationship. Supply known
service URLs explicitly; it does not invent or probe URLs.

```sh
ansible-playbook -i localhost, playbooks/collect-ccf-runtime-credentials.yml \
  -e @"$PWD/.artifacts/coepse/ccf-runtime-credentials.yml"
```

By default all three services must be collected successfully; set
`ccf_runtime_services` to a subset for restricted RBAC or partial
installations. CCF uses an explicitly supplied private admin state file if
available, otherwise the `taikun/taikun-api` bootstrap Secret or HelmRelease,
its password Secret reference, the `taikun/taikun-secrets` bootstrap key, or
observed API deployment environment references. These bootstrap credentials
are **not verified to still work** after password rotation. A pending admin
password change is rejected.

Grafana checks known monitoring Secret locations; Tekton checks the known
dashboard Secret in the `tekton` and `tekton-pipelines` namespaces. Missing or
ambiguous matches fail explicitly; give exact namespace and Secret names when
needed. Instead of the Tekton Secret, an explicitly specified owner-only local
`username`/`pass` credential file may be used. The collector does not scan all
namespaces for Grafana Secrets and does not infer other service credential
contracts. Kubernetes access failures are reported without echoing API output.

Results are stored as owner-only JSON under
`~/.cldr-awc-automation/runtime-credentials` (or under `CLDR_MANIFEST_HOME`,
using the same rules as deployment manifests). The target identity and
Kubernetes UID are checked before updating. Selected services replace their
previous saved values; unselected services remain from earlier captures and may
be stale. The playbook also records the credentials file reference, kubeconfig
path and supplied URLs in the target manifest; it does not copy credentials
into the manifest. Protect the kubeconfig, output files and backups, and remove
old credentials according to local policy. No real Kubernetes cluster or
credential login is validated by the example.

To retain the installer's Vault initialization material, optionally set
`ccf_runtime_vault_init_file` to the absolute path of the private, user-owned
mode-0600 `.secrets-vault-init.json` on the controller. Transfer it securely
first if the installer ran elsewhere. The collector stores the complete JSON
object in the same private credentials file, without printing it. Independently
verify that the file belongs to the selected cluster: the collector cannot
establish that relationship or validate the keys. Set `ccf_runtime_services: []`
to collect only the Vault file; the Kubernetes target UID is still checked.
A later collection without
this option retains the previous snapshot, which may be stale; selecting it
again replaces the snapshot. The installer original and its timestamped backups
remain untouched. See the [installer retention notes](ccf-prerequisite-chain.md#optional-chain-limitation)
before copying, rotating or removing them.
