#!/usr/bin/python
"""Connect an existing Vault backend to AWC with a durable write journal."""

DOCUMENTATION = r"""
---
module: awc_vault_backend
short_description: Connect or verify an AWC Vault backend
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Connects an existing Vault backend using the observed AWC Secrets Service PUT contract.
  - An explicitly approved first connection may replace an existing backend.
  - A private journal records uncertain writes and prevents automatic replay.
  - A visible canary verifies Secrets Service access, not the identity of the remote backend.
options:
  api_url:
    type: str
    required: true
    description: HTTPS origin of the AWC Console.
  token:
    type: str
    description: Existing AWC bearer token.
  client_id:
    type: str
    description: Existing AWC access-key client ID.
  client_secret:
    type: str
    description: Existing AWC access-key client secret.
  ca_path:
    type: path
    description: Trusted AWC Console CA bundle.
  backend:
    type: dict
    required: true
    description: Vault backend payload, protected with Ansible Vault.
    suboptions:
      address:
        type: str
        required: true
        description: HTTPS Vault origin.
      admin_token:
        type: str
        required: true
        description: Vault administrative token.
      ca_pem:
        type: str
        required: true
        description: PEM trust bundle for Vault.
      namespace:
        type: str
        default: ""
        description: Vault namespace.
      jwt_role_token_ttl:
        type: str
        default: 5m
        description: Vault JWT role token TTL.
      quota_max_payload_bytes:
        type: int
        default: 65536
        description: Maximum secret payload size.
      quota_per_owner_limit:
        type: int
        default: 1000
        description: Maximum number of secrets per owner.
  test_secret_prefix:
    type: str
    required: true
    description: Prefix for the owned verification secret.
  journal_path:
    type: path
    description:
      - Absolute path in an existing owner-only directory on the controller.
      - Defaults to a Console-scoped file in an owner-only directory under the controller home.
  initial_connect:
    type: bool
    default: false
    description: Explicitly authorize one potentially replacing PUT if the journal does not exist.
  recovery:
    type: str
    choices: [none, confirm_existing, retry_secret]
    default: none
    description:
      - C(confirm_existing) records the operator's inspected backend after verifying an owned canary, without a PUT.
      - C(retry_secret) explicitly retries an uncertain canary creation after inspection, without another backend PUT.
      - Neither option proves the remote backend identity; inspect AWC and confirm no request remains in flight first.
"""

EXAMPLES = r"""
- name: Connect the intended Vault backend once
  cldr.automation.awc_vault_backend:
    api_url: https://console.example.com
    token: "{{ awc_token }}"
    backend: "{{ awc_vault_backend }}"
    test_secret_prefix: team
    journal_path: /secure/awc/vault-connection.json
    initial_connect: true
"""

RETURN = r"""
phase:
  description: Journal phase after successful verification.
  type: str
  returned: success
"""

import fcntl
import hashlib
import json
import os
import re
import ssl
import stat
import tempfile
import time
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApi, AwcApiError
from ansible_collections.cldr.automation.plugins.module_utils.awc_secrets import secret_is_owned


def private_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        os.close(fd)
        raise ValueError("Journal and lock must be owner-only regular files owned by the current user.")
    return fd


def read_journal(path):
    try:
        fd = private_file(path)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        value = json.load(stream)
    if (not isinstance(value, dict) or value.get("version") != 1
            or not re.fullmatch(r"[0-9a-f]{64}", str(value.get("fingerprint", "")))
            or value.get("phase") not in ("in-flight", "accepted", "secret-in-flight", "verified")):
        raise ValueError("Invalid Vault journal; inspect the backend before proceeding.")
    return value


def save_journal(path, fingerprint, phase):
    directory = os.path.dirname(path)
    fd, temporary = tempfile.mkstemp(prefix=".awc-vault-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "fingerprint": fingerprint, "phase": phase}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "client_id": {"type": "str", "no_log": True},
            "client_secret": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
            "backend": {"type": "dict", "required": True, "no_log": True, "options": {
                "address": {"type": "str", "required": True},
                "admin_token": {"type": "str", "required": True, "no_log": True},
                "ca_pem": {"type": "str", "required": True, "no_log": True},
                "namespace": {"type": "str", "default": ""},
                "jwt_role_token_ttl": {"type": "str", "default": "5m"},
                "quota_max_payload_bytes": {"type": "int", "default": 65536},
                "quota_per_owner_limit": {"type": "int", "default": 1000},
            }},
            "test_secret_prefix": {"type": "str", "required": True},
            "journal_path": {"type": "path"},
            "initial_connect": {"type": "bool", "default": False},
            "recovery": {"type": "str", "choices": ["none", "confirm_existing", "retry_secret"], "default": "none"},
        },
        supports_check_mode=True,
    )
    args = module.params
    if args["initial_connect"] and args["recovery"] != "none":
        module.fail_json(msg="initial_connect cannot be combined with a recovery operation.")
    backend = args["backend"]
    address = urlsplit(backend["address"])
    if (address.scheme != "https" or not address.hostname or address.username or address.password
            or address.path not in ("", "/") or address.query or address.fragment
            or not backend["admin_token"].strip() or not backend["jwt_role_token_ttl"].strip()
            or backend["quota_max_payload_bytes"] <= 0 or backend["quota_per_owner_limit"] <= 0):
        module.fail_json(msg="Provide a valid Vault HTTPS origin, token, TTL and positive quotas.")
    try:
        ssl.create_default_context(cadata=backend["ca_pem"])
    except (ValueError, ssl.SSLError):
        module.fail_json(msg="Vault ca_pem must contain a valid PEM CA bundle.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", args["test_secret_prefix"]):
        module.fail_json(msg="Provide a valid Vault test-secret prefix.")
    if not args["token"] and not (args["client_id"] and args["client_secret"]):
        module.fail_json(msg="Use an existing AWC token or client credentials; admin SSO is not supported.")
    if bool(args["client_id"]) != bool(args["client_secret"]):
        module.fail_json(msg="Provide both AWC client ID and client secret.")
    path = args["journal_path"]
    if path and (not os.path.isabs(path) or not os.path.basename(path)):
        module.fail_json(msg="journal_path must be an absolute file path.")
    attempted = False
    changed = False
    lock_fd = None
    try:
        api = AwcApi(module)
        if not path:
            parsed = api.parsed_url
            origin = "%s://%s:%d" % (parsed.scheme, parsed.hostname.lower(), parsed.port or 443)
            identity = hashlib.sha256(origin.encode("utf-8")).hexdigest()
            home = os.path.expanduser("~")
            root = os.path.join(home, ".cldr-awc-automation")
            directory_path = os.path.join(root, "vault")
            for directory_name in (root, directory_path):
                if not os.path.lexists(directory_name) and not module.check_mode:
                    os.mkdir(directory_name, 0o700)
                if os.path.lexists(directory_name):
                    info = os.stat(directory_name, follow_symlinks=False)
                    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                        raise ValueError("The default Vault journal directories must be owner-only and owned by the current user.")
            path = os.path.join(directory_path, identity + ".json")
        if not os.path.exists(os.path.dirname(path)) and module.check_mode and not args["journal_path"]:
            directory = None
        else:
            directory = os.stat(os.path.dirname(path), follow_symlinks=False)
        if directory is not None and (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid() or directory.st_mode & 0o077):
            raise ValueError("The journal directory must be owner-only and owned by the current user.")
        api.authenticate()
        _, identity = api.request("GET", "/api/v1/auth/me")
        username = identity.get("username")
        if not isinstance(username, str) or not username:
            raise AwcApiError("AWC did not return the authenticated identity; no backend request was sent.")
        api.request("GET", "/api/v1/console/clusters?limit=1&offset=0")
        payload = {
            "type": "vault",
            "quota_max_payload_bytes": backend["quota_max_payload_bytes"],
            "quota_per_owner_limit": backend["quota_per_owner_limit"],
            "vault": {key: backend[key] for key in ("address", "admin_token", "ca_pem", "namespace", "jwt_role_token_ttl")},
        }
        binding = {"console": api.base_url, "username": username, "prefix": args["test_secret_prefix"],
                   "method": "PUT", "payload": payload}
        fingerprint = hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        secret_name = args["test_secret_prefix"] + "-vault-secret-test"
        if module.check_mode:
            state = read_journal(path)
            recovery = args["recovery"]
            if state and state["fingerprint"] != fingerprint:
                raise ValueError("Vault connection inputs or AWC identity changed; no backend write was sent.")
            if recovery == "confirm_existing":
                if not secret_is_owned(api, secret_name):
                    raise ValueError("An owned Vault canary is required to confirm an existing backend.")
                module.exit_json(changed=not state or state["phase"] != "verified" or state["fingerprint"] != fingerprint,
                                 msg="Existing backend confirmation would be recorded; remote identity was not read.")
            if state is None and not args["initial_connect"]:
                raise ValueError("No Vault journal exists; explicit initial_connect approval is required.")
            if state and state["fingerprint"] != fingerprint:
                raise ValueError("Vault connection inputs or AWC identity changed; no backend write was sent.")
            if state and state["phase"] == "in-flight":
                raise ValueError("A prior backend PUT has an uncertain outcome; inspect AWC before recovery.")
            if recovery == "retry_secret" and (not state or state["phase"] != "secret-in-flight"):
                raise ValueError("retry_secret requires a matching uncertain test-secret journal.")
            if state:
                found = secret_is_owned(api, secret_name)
                if not found and state["phase"] != "accepted" and recovery != "retry_secret":
                    raise ValueError("Vault canary is missing after a previous verification or uncertain write; inspect AWC.")
            module.exit_json(changed=not state or state["phase"] != "verified",
                             msg="Vault connection check completed without writes.")

        lock_path = path + ".lock"
        lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        lock_info = os.fstat(lock_fd)
        if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid()
                or lock_info.st_mode & 0o077 or lock_info.st_nlink != 1):
            raise ValueError("Vault journal lock must be an owner-only regular file.")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another Vault connection operation holds the journal lock.") from None
        state = read_journal(path)
        if state and state["fingerprint"] != fingerprint:
            raise ValueError("Vault connection inputs or AWC identity changed; no backend write was sent.")
        if args["recovery"] == "confirm_existing":
            if not secret_is_owned(api, secret_name):
                raise ValueError("An owned Vault canary is required to confirm an existing backend.")
            if not state or state["fingerprint"] != fingerprint or state["phase"] != "verified":
                save_journal(path, fingerprint, "verified")
                changed = True
            module.exit_json(changed=changed, phase="verified",
                             msg="Operator-confirmed backend recorded; remote backend identity was not read.")
        if args["recovery"] == "retry_secret" and (
                not state or state["fingerprint"] != fingerprint or state["phase"] != "secret-in-flight"):
            raise ValueError("retry_secret requires a matching uncertain test-secret journal.")
        if state is None:
            if not args["initial_connect"]:
                raise ValueError("No Vault journal exists; explicit initial_connect approval is required.")
            save_journal(path, fingerprint, "in-flight")
            changed = True
            attempted = True
            status, _, _ = api._raw_request("PUT", "/api/v1/secret-service/config/backend", payload)
            if not 200 <= status < 300:
                raise AwcApiError("Vault backend PUT returned HTTP %d; its outcome requires inspection." % status)
            save_journal(path, fingerprint, "accepted")
            state = {"phase": "accepted", "fingerprint": fingerprint}
        elif state["fingerprint"] != fingerprint:
            raise ValueError("Vault connection inputs or AWC identity changed; no backend write was sent.")
        elif state["phase"] == "in-flight":
            raise ValueError("A prior backend PUT has an uncertain outcome; inspect AWC before recovery.")

        found = secret_is_owned(api, secret_name)
        if not found and state["phase"] != "accepted" and args["recovery"] != "retry_secret":
            raise ValueError("Vault canary is missing after a previous verification or uncertain write; inspect AWC.")
        if not found:
            save_journal(path, fingerprint, "secret-in-flight")
            attempted = True
            _, result = api.request(
                "POST", "/api/v1/secret-service/secrets",
                {"name": secret_name, "values_string": {"status": "awc-validation"},
                 "sharing_policy": "RESTRICTED_SHARE"}, statuses=(201,),
            )
            if result.get("name") != secret_name:
                raise AwcApiError("Vault canary creation was not confirmed; inspect AWC before retrying.")
            for attempt in range(4):
                if secret_is_owned(api, secret_name):
                    found = True
                    break
                if attempt < 3:
                    time.sleep(1)
            if not found:
                raise AwcApiError("Vault canary was not visible after creation; inspect AWC before retrying.")
        if state["phase"] != "verified":
            save_journal(path, fingerprint, "verified")
            changed = True
        module.exit_json(changed=changed, phase="verified",
                         msg="Vault canary is visible; backend identity cannot be independently read.")
    except (AwcApiError, OSError, ValueError, json.JSONDecodeError) as error:
        message = str(error) if isinstance(error, (AwcApiError, ValueError)) else "Vault journal operation failed; inspect local state before retrying."
        module.fail_json(msg=message, changed=changed or attempted)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == "__main__":
    main()
