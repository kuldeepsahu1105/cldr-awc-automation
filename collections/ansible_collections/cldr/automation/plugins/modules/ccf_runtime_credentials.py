#!/usr/bin/python
"""Read selected CCF runtime credentials and store them privately."""

DOCUMENTATION = r"""
---
module: ccf_runtime_credentials
short_description: Collect CCF runtime service credentials into private local storage
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Reads supported bootstrap and service credentials from an explicitly selected Kubernetes context.
  - Does not verify that bootstrap credentials still authenticate after rotation.
  - Binds each private file to a control-plane identity and Kubernetes cluster UID.
options:
  origin:
    type: str
    required: true
    description: HTTPS CCF origin identifying the deployment.
  scope:
    type: str
    required: true
    description: Stable deployment scope used by the manifest.
  environment:
    type: str
    required: true
    description: Stable deployment identity used by the manifest.
  kubeconfig:
    type: path
    required: true
    description: Kubeconfig for the CCF management cluster.
  context:
    type: str
    required: true
    description: Explicit Kubernetes context.
  expected_cluster_uid:
    type: str
    required: true
    description: Expected UID of the kube-system namespace.
  services:
    type: list
    elements: str
    choices: [ccf, grafana, tekton]
    default: [ccf, grafana, tekton]
    description:
      - Services to collect. All selected services must be readable.
      - An empty list is allowed when vault_init_file is provided.
  admin_state_file:
    type: path
    description: Explicit existing private CCF admin-account state file, if available.
  grafana_namespace:
    type: str
    description: Explicit Grafana Secret namespace, paired with grafana_secret.
  grafana_secret:
    type: str
    description: Explicit Grafana Secret name, paired with grafana_namespace.
  tekton_namespace:
    type: str
    description: Explicit Tekton Secret namespace, paired with tekton_secret.
  tekton_secret:
    type: str
    description: Explicit Tekton Secret name, paired with tekton_namespace.
  tekton_credential_file:
    type: path
    description: Explicit private local Tekton file containing username and pass entries instead of a Secret.
  vault_init_file:
    type: path
    description:
      - Explicit private local installer Vault initialization JSON to retain.
      - The operator must independently verify that it belongs to the selected cluster.
  home:
    type: path
    description: Existing home for private output; defaults to CLDR_MANIFEST_HOME or the current user home.
"""

EXAMPLES = r"""
- name: Collect explicitly scoped CCF runtime credentials
  cldr.automation.ccf_runtime_credentials:
    origin: https://ccf.example.com
    scope: ccf-management
    environment: cluster-1
    kubeconfig: /secure/ccf-kubeconfig
    context: ccf-management
    expected_cluster_uid: 12345678-1234-1234-1234-123456789abc
"""

RETURN = r"""
path:
  description: Private credentials file on the controller; never printed with its contents.
  returned: always
  type: str
"""

import base64
import binascii
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import uuid

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_credentials import canonical_origin, AwcCredentialError


class CollectionError(Exception):
    pass


def private_file(fd):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise CollectionError("Credential files must be user-owned regular files with mode 0600 and no hard links.")


def read_json(fd):
    with os.fdopen(fd, "rb") as stream:
        private_file(stream.fileno())
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise CollectionError("A credential file is unexpectedly large.")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise CollectionError("A credential file contains invalid JSON.") from None


def value(secret, keys, multiline=False):
    strings = secret.get("stringData") or {}
    data = secret.get("data") or {}
    if not isinstance(strings, dict) or not isinstance(data, dict):
        raise CollectionError("A Kubernetes Secret has invalid data.")
    for key in keys:
        raw = strings.get(key)
        if raw is None and key in data:
            try:
                raw = base64.b64decode(data[key], validate=True).decode("utf-8")
            except (ValueError, TypeError, UnicodeError, binascii.Error):
                raise CollectionError("A Kubernetes Secret contains invalid encoded data.") from None
        if raw is not None:
            if (not isinstance(raw, str) or not raw or len(raw) > 65536
                    or (not multiline and any(ord(c) < 32 or ord(c) == 127 for c in raw))):
                raise CollectionError("A selected credential is empty or invalid.")
            return raw
    return None


def run_collection(p):
    def kubectl(kind, name, namespace=None):
        cmd = ["kubectl", "--kubeconfig", p["kubeconfig"], "--context", p["context"],
               "get", kind, name]
        if namespace:
            cmd.extend(["--namespace", namespace])
        cmd.extend(["--ignore-not-found", "-o", "json"])
        try:
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise CollectionError("Kubernetes credential read failed; verify kubectl, context, connectivity and permissions.") from None
        if result.returncode:
            raise CollectionError("Kubernetes credential read failed; verify context, connectivity and permissions.")
        if not result.stdout.strip():
            return None
        if len(result.stdout) > 4 * 1024 * 1024:
            raise CollectionError("Kubernetes returned an oversized object.")
        try:
            obj = json.loads(result.stdout)
            metadata = obj["metadata"]
            if (not isinstance(obj, dict) or metadata.get("name") != name
                    or (namespace and metadata.get("namespace") != namespace)):
                raise ValueError
            return obj
        except (ValueError, KeyError, TypeError, AttributeError):
            raise CollectionError("Kubernetes returned an invalid or mismatched object.") from None

    ns = kubectl("namespace", "kube-system")
    if not ns or ns.get("kind") != "Namespace" or ns.get("metadata", {}).get("uid") != p["expected_cluster_uid"]:
        raise CollectionError("The Kubernetes cluster UID does not match the explicitly selected target.")

    def secret(namespace, name):
        obj = kubectl("secret", name, namespace)
        if obj is not None and obj.get("kind") != "Secret":
            raise CollectionError("Kubernetes returned an invalid Secret.")
        return obj

    def deployments():
        cmd = ["kubectl", "--kubeconfig", p["kubeconfig"], "--context", p["context"],
               "get", "deployments", "--namespace", "taikun", "-o", "json"]
        try:
            response = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise CollectionError("Cannot read CCF deployments to resolve bootstrap credentials.") from None
        if response.returncode or len(response.stdout) > 4 * 1024 * 1024:
            raise CollectionError("Cannot read CCF deployments to resolve bootstrap credentials.")
        try:
            obj = json.loads(response.stdout)
            if obj.get("kind") != "DeploymentList" or not isinstance(obj.get("items"), list):
                raise ValueError
            return obj["items"]
        except (ValueError, AttributeError):
            raise CollectionError("Kubernetes returned invalid CCF deployment inventory.") from None

    def pair(obj, usernames, passwords):
        if obj is None:
            return None
        username, password = value(obj, usernames), value(obj, passwords)
        return {"username": username, "password": password} if username and password else None

    selected = {}
    if "ccf" in p["services"]:
        if p["admin_state_file"]:
            fd = os.open(p["admin_state_file"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            state = read_json(fd)
            if (not isinstance(state, dict) or state.get("pending") == "password-change"
                    or not isinstance(state.get("email"), str) or not state["email"]
                    or not isinstance(state.get("password"), str) or not state["password"]):
                raise CollectionError("CCF admin state is invalid or has an unconfirmed password change.")
            selected["ccf"] = {"username": state["email"], "password": state["password"],
                               "source": "local admin state", "verification": "not-verified"}
        else:
            api_secret = secret("taikun", "taikun-api")
            raw = value(api_secret, ["appsettings.json"], multiline=True) if api_secret else None
            bootstrap = None
            source = ""
            release = None
            if raw:
                try:
                    bootstrap = json.loads(raw).get("BootstrapConfig")
                except (ValueError, AttributeError):
                    raise CollectionError("CCF bootstrap Secret contains invalid configuration.") from None
                source = "secret taikun/taikun-api appsettings.json"
            if bootstrap is None:
                release = kubectl("helmrelease", "taikun-api", "taikun")
                if not release or release.get("kind") != "HelmRelease":
                    raise CollectionError("CCF bootstrap configuration is unavailable; supply an explicit admin state file if applicable.")
                try:
                    bootstrap = release["spec"]["values"]["conf"]["api"]["BootstrapConfig"]
                    if isinstance(bootstrap, str):
                        bootstrap = json.loads(bootstrap)
                except (KeyError, TypeError, ValueError):
                    raise CollectionError("CCF HelmRelease bootstrap configuration is missing or invalid.") from None
                source = "HelmRelease taikun/taikun-api"
            if not isinstance(bootstrap, dict):
                raise CollectionError("CCF bootstrap configuration is invalid.")
            email, password = bootstrap.get("Email"), bootstrap.get("Password")
            if not password:
                release = release or kubectl("helmrelease", "taikun-api", "taikun")
                refs = release.get("spec", {}).get("valuesFrom", []) if release else []
                if not isinstance(refs, list):
                    raise CollectionError("CCF HelmRelease valuesFrom configuration is invalid.")
                candidates = []
                for ref in refs:
                    if not isinstance(ref, dict):
                        raise CollectionError("CCF HelmRelease valuesFrom configuration is invalid.")
                    if ref.get("kind") != "Secret" or not str(ref.get("targetPath", "")).lower().endswith("bootstrapconfig.password"):
                        continue
                    name, key = ref.get("name"), ref.get("valuesKey") or "values.yaml"
                    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", name) or not isinstance(key, str):
                        raise CollectionError("CCF HelmRelease password reference is invalid.")
                    referenced = secret("taikun", name)
                    candidate = value(referenced, [key]) if referenced else None
                    if candidate:
                        candidates.append((candidate, name))
                if len(candidates) > 1:
                    raise CollectionError("CCF HelmRelease contains ambiguous password references.")
                if candidates:
                    password = candidates[0][0]
                    source = "HelmRelease password Secret"
            if not password:
                known = secret("taikun", "taikun-secrets")
                password = value(known, ["ccf.api.BootstrapConfig.Password"]) if known else None
                if known and not password:
                    keys = set(known.get("data") or {}) | set(known.get("stringData") or {})
                    keys = sorted(key for key in keys if re.search(r"bootstrap.*password", key, re.IGNORECASE))
                    if len(keys) > 1:
                        raise CollectionError("CCF bootstrap Secret contains ambiguous password keys.")
                    if keys:
                        password = value(known, keys)
                if password:
                    source = "secret taikun/taikun-secrets"
            if not password:
                candidates = []
                pattern = re.compile(r"bootstrap.*password", re.IGNORECASE)
                for deployment in deployments():
                    try:
                        metadata = deployment["metadata"]
                        if metadata.get("namespace") != "taikun" or "api" not in metadata["name"]:
                            continue
                        containers = deployment["spec"]["template"]["spec"]["containers"]
                        if not isinstance(containers, list):
                            raise ValueError
                        for container in containers:
                            for entry in container.get("env", []):
                                if not pattern.search(entry.get("name", "")):
                                    continue
                                candidate = entry.get("value")
                                ref = entry.get("valueFrom", {}).get("secretKeyRef", {})
                                if not candidate and ref.get("name") and ref.get("key"):
                                    name, key = ref["name"], ref["key"]
                                    if not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", name):
                                        raise ValueError
                                    obj = secret("taikun", name)
                                    candidate = value(obj, [key]) if obj else None
                                if candidate:
                                    candidates.append(candidate)
                            for entry in container.get("envFrom", []):
                                name = entry.get("secretRef", {}).get("name")
                                if not name:
                                    continue
                                if not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", name):
                                    raise ValueError
                                obj = secret("taikun", name)
                                if obj:
                                    keys = set((obj.get("data") or {})) | set((obj.get("stringData") or {}))
                                    for key in sorted(keys):
                                        if pattern.search(key):
                                            candidates.append(value(obj, [key]))
                    except (KeyError, TypeError, AttributeError, ValueError):
                        raise CollectionError("CCF deployment password references are invalid.") from None
                if len(candidates) > 1:
                    raise CollectionError("CCF deployment password references are ambiguous.")
                if candidates:
                    password = candidates[0]
                    source = "CCF API deployment environment"
            if not isinstance(email, str) or not email or not isinstance(password, str) or not password:
                raise CollectionError("CCF bootstrap credentials are incomplete; provide a private admin state file if available.")
            selected["ccf"] = {"username": email, "password": password, "source": source,
                               "verification": "bootstrap-not-verified"}
    if "grafana" in p["services"]:
        candidates = [(p["grafana_namespace"], p["grafana_secret"])] if p["grafana_namespace"] else [
            (ns, name) for ns in ("taikun-monitoring", "monitoring", "prometheus")
            for name in ("grafana-admin", "kube-prometheus-stack-grafana", "prometheus-grafana", "grafana")]
        matches = []
        for namespace, name in candidates:
            found = pair(secret(namespace, name), ["admin-user", "adminUser", "username"],
                         ["admin-password", "adminPassword", "password"])
            if found:
                matches.append({**found, "source": "secret %s/%s" % (namespace, name)})
        if len(matches) != 1:
            raise CollectionError("Grafana credential Secret is missing or ambiguous; specify its exact namespace and name.")
        selected["grafana"] = matches[0]
    if "tekton" in p["services"]:
        matches = []
        if p["tekton_credential_file"]:
            fd = os.open(p["tekton_credential_file"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                private_file(stream.fileno())
                raw = stream.read(65537)
            try:
                if len(raw) > 65536:
                    raise ValueError
                entries = {}
                for line in raw.decode("utf-8").splitlines():
                    key, separator, item = line.partition("=")
                    if separator and key in ("username", "pass"):
                        if key in entries or not item:
                            raise ValueError
                        entries[key] = item
                if set(entries) != {"username", "pass"}:
                    raise ValueError
                matches.append({"username": entries["username"], "password": entries["pass"],
                                "source": "local Tekton credential file"})
            except (ValueError, UnicodeError):
                raise CollectionError("The Tekton credential file is invalid.") from None
        else:
            candidates = [(p["tekton_namespace"], p["tekton_secret"])] if p["tekton_namespace"] else [
                ("tekton", "tekton-dashboard-basic-auth-cred"),
                ("tekton-pipelines", "tekton-dashboard-basic-auth-cred")]
            for namespace, name in candidates:
                found = pair(secret(namespace, name), ["username"], ["password"])
                if found:
                    matches.append({**found, "source": "secret %s/%s" % (namespace, name)})
        if len(matches) != 1:
            raise CollectionError("Tekton credential Secret is missing or ambiguous; specify its exact namespace and name.")
        selected["tekton"] = matches[0]
    if p["vault_init_file"]:
        fd = os.open(p["vault_init_file"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        vault_init = read_json(fd)
        if not isinstance(vault_init, dict) or not vault_init:
            raise CollectionError("The Vault initialization file must contain a nonempty JSON object.")
        selected["vault_init"] = {
            "data": vault_init, "source": "local installer initialization file",
            "verification": "not-verified",
        }
    return selected


def main():
    module = AnsibleModule(
        argument_spec={
            "origin": {"type": "str", "required": True, "no_log": True},
            "scope": {"type": "str", "required": True, "no_log": True},
            "environment": {"type": "str", "required": True, "no_log": True},
            "kubeconfig": {"type": "path", "required": True},
            "context": {"type": "str", "required": True},
            "expected_cluster_uid": {"type": "str", "required": True},
            "services": {"type": "list", "elements": "str", "choices": ["ccf", "grafana", "tekton"],
                         "default": ["ccf", "grafana", "tekton"]},
            "admin_state_file": {"type": "path"},
            "grafana_namespace": {"type": "str"}, "grafana_secret": {"type": "str"},
            "tekton_namespace": {"type": "str"}, "tekton_secret": {"type": "str"},
            "tekton_credential_file": {"type": "path"},
            "vault_init_file": {"type": "path"},
            "home": {"type": "path"},
        },
        required_together=[["grafana_namespace", "grafana_secret"], ["tekton_namespace", "tekton_secret"]],
        mutually_exclusive=[["tekton_credential_file", "tekton_namespace"]],
        supports_check_mode=True,
    )
    p = module.params
    parent = lock = None
    temp = None
    try:
        if module.check_mode:
            raise CollectionError("Check mode is not supported for runtime credential collection.")
        identity = {"origin": canonical_origin(p["origin"]), "scope": p["scope"], "environment": p["environment"]}
        for key in ("scope", "environment"):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}", p[key]):
                raise CollectionError("Scope and environment must be stable, non-secret identifiers.")
        if (not os.path.isabs(p["kubeconfig"]) or not p["context"] or p["context"].startswith("-")
                or not re.fullmatch(r"[A-Za-z0-9-]{1,128}", p["expected_cluster_uid"])
                or (not p["services"] and not p["vault_init_file"])
                or len(set(p["services"])) != len(p["services"])):
            raise CollectionError("Supply an absolute kubeconfig, explicit context, cluster UID and unique services or a Vault initialization file.")
        for key in ("admin_state_file", "tekton_credential_file", "vault_init_file"):
            if p[key] and (not os.path.isabs(p[key]) or os.path.normpath(p[key]) != p[key]):
                raise CollectionError("Credential source files must have normalized absolute paths.")
        for key in ("grafana_namespace", "grafana_secret", "tekton_namespace", "tekton_secret"):
            if p[key] is not None and not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", p[key]):
                raise CollectionError("Secret names and namespaces must be valid Kubernetes names.")
        home = p["home"] or os.environ.get("CLDR_MANIFEST_HOME") or os.path.expanduser("~")
        if not os.path.isabs(home) or os.path.normpath(home) != home or home == "/":
            raise CollectionError("Credential home must be an existing absolute user-owned directory.")
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        filename = digest + ".json"
        path = os.path.join(home, ".cldr-awc-automation", "runtime-credentials", filename)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open("/", flags)
        for name in home.split("/")[1:]:
            child = os.open(name, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise CollectionError("Credential home must be user-owned and not group- or world-writable.")
        for name in (".cldr-awc-automation", "runtime-credentials"):
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
                os.fsync(parent)
            except FileExistsError:
                pass
            child = os.open(name, flags, dir_fd=parent)
            info = os.fstat(child)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                os.close(child)
                raise CollectionError("Credential directories must be user-owned with mode 0700.")
            os.close(parent)
            parent = child
        try:
            lock = os.open(digest + ".lock", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            os.fchmod(lock, 0o600)
        except FileExistsError:
            lock = os.open(digest + ".lock", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        private_file(lock)
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            previous = None
        else:
            previous = read_json(fd)
            if (not isinstance(previous, dict) or previous.get("version") != 1
                    or previous.get("identity") != identity or previous.get("cluster_uid") != p["expected_cluster_uid"]
                    or not isinstance(previous.get("services"), dict)):
                raise CollectionError("Stored credentials do not match the selected deployment and Kubernetes cluster.")
        observed = run_collection(p)
        services = {**(previous["services"] if previous else {}), **observed}
        result = {"version": 1, "identity": identity, "cluster_uid": p["expected_cluster_uid"], "services": services}
        changed = result != previous
        if changed:
            data = (json.dumps(result, indent=2, sort_keys=True) + "\n").encode()
            if len(data) > 1024 * 1024:
                raise CollectionError("Collected credentials are unexpectedly large.")
            temp = "." + digest + "." + uuid.uuid4().hex + ".tmp"
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, filename, src_dir_fd=parent, dst_dir_fd=parent)
            temp = None
            os.fsync(parent)
        module.exit_json(changed=changed, path=path)
    except (AwcCredentialError, CollectionError) as error:
        module.fail_json(msg=str(error))
    except OSError:
        module.fail_json(msg="Cannot safely access local credential storage or source files; inspect permissions and paths.")
    finally:
        if temp is not None and parent is not None:
            try:
                os.unlink(temp, dir_fd=parent)
            except FileNotFoundError:
                pass
        if lock is not None:
            os.close(lock)
        if parent is not None:
            os.close(parent)


if __name__ == "__main__":
    main()
