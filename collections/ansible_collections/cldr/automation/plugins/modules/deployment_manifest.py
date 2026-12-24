#!/usr/bin/python
"""Persist non-secret connection information for a deployment."""

DOCUMENTATION = r"""
---
module: deployment_manifest
short_description: Store a private target-scoped deployment manifest
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Merges connection information into a locally stored manifest bound to an exact target identity.
  - Stores references to credential files, never credential values. Do not include secrets in paths or URLs.
options:
  origin:
    type: str
    required: true
    description: HTTPS origin identifying the deployment control plane.
  scope:
    type: str
    required: true
    description: Stable tenant or organization identifier.
  environment:
    type: str
    required: true
    description: Stable deployment or project identifier within the scope.
  files:
    type: dict
    default: {}
    description: Named absolute paths to useful files such as SSH private keys and inventories.
  credential_files:
    type: dict
    default: {}
    description: Named absolute paths to existing credential files; no secret values.
  urls:
    type: dict
    default: {}
    description: Named HTTPS, LDAP, or LDAPS endpoints without userinfo, query, or fragment.
  home:
    type: path
    description: Existing private-store home; defaults to CLDR_MANIFEST_HOME or the current user home.
"""

EXAMPLES = r"""
- name: Save connection details
  cldr.automation.deployment_manifest:
    origin: https://ccf.example.com
    scope: "organization:12"
    environment: "project:34"
    files:
      ssh_private_key: /home/example/.ssh/id_ed25519
    urls:
      console: https://console.example.com
"""

RETURN = r"""
path:
  description: Private manifest path on the controller.
  returned: always
  type: str
"""

import fcntl
import hashlib
import json
import os
import re
import stat
import uuid
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_credentials import canonical_origin, AwcCredentialError


class ManifestError(Exception):
    pass


def validate_values(values, is_url):
    if not isinstance(values, dict) or len(values) > 100:
        raise ManifestError("Manifest entries must be a mapping with at most 100 entries per category.")
    for label, value in values.items():
        if not isinstance(label, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", label):
            raise ManifestError("Manifest entry names must be lowercase identifiers.")
        if not isinstance(value, str) or not value or len(value) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ManifestError("Manifest values must be nonempty printable paths or URLs.")
        if is_url:
            try:
                parsed = urlsplit(value)
                if (parsed.scheme not in ("https", "ldap", "ldaps") or not parsed.hostname
                        or parsed.username is not None or parsed.password is not None
                        or parsed.query or parsed.fragment or parsed.port == 0
                        or any(c.isspace() for c in value)):
                    raise ValueError
            except ValueError:
                raise ManifestError("Manifest URLs must not contain credentials, query strings, or fragments.") from None
        elif not os.path.isabs(value) or os.path.normpath(value) != value or value == "/":
            raise ManifestError("Manifest file references must be normalized absolute paths.")
    return values


def check_file(fd):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise ManifestError("Manifest files must be user-owned regular files with mode 0600 and no hard links.")


def main():
    module = AnsibleModule(
        argument_spec={
            "origin": {"type": "str", "required": True, "no_log": True},
            "scope": {"type": "str", "required": True, "no_log": True},
            "environment": {"type": "str", "required": True, "no_log": True},
            "files": {"type": "dict", "default": {}, "no_log": True},
            "credential_files": {"type": "dict", "default": {}, "no_log": True},
            "urls": {"type": "dict", "default": {}, "no_log": True},
            "home": {"type": "path"},
        },
        supports_check_mode=True,
    )
    p = module.params
    parent = lock = None
    temp = None
    try:
        identity = {"origin": canonical_origin(p["origin"]), "scope": p["scope"], "environment": p["environment"]}
        for value in (p["scope"], p["environment"]):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}", value):
                raise ManifestError("Scope and environment must be stable, non-secret identifiers.")
        updates = {key: validate_values(p[key], key == "urls") for key in ("files", "credential_files", "urls")}
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        filename = digest + ".json"
        home = p["home"] or os.environ.get("CLDR_MANIFEST_HOME") or os.path.expanduser("~")
        if not os.path.isabs(home) or os.path.normpath(home) != home or home == "/":
            raise ManifestError("Manifest home must be an existing absolute user-owned directory.")
        path = os.path.join(home, ".cldr-awc-automation", "manifests", filename)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open("/", flags)
        for name in home.split("/")[1:]:
            child = os.open(name, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ManifestError("Manifest home must be user-owned and not group- or world-writable.")
        for name in (".cldr-awc-automation", "manifests"):
            try:
                child = os.open(name, flags, dir_fd=parent)
            except FileNotFoundError:
                if module.check_mode:
                    module.exit_json(changed=True, path=path)
                try:
                    os.mkdir(name, 0o700, dir_fd=parent)
                    os.fsync(parent)
                except FileExistsError:
                    pass
                child = os.open(name, flags, dir_fd=parent)
            info = os.fstat(child)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                os.close(child)
                raise ManifestError("Manifest directories must be user-owned with mode 0700.")
            os.close(parent)
            parent = child
        lock_name = digest + ".lock"
        if not module.check_mode:
            try:
                lock = os.open(lock_name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                os.fchmod(lock, 0o600)
            except FileExistsError:
                lock = os.open(lock_name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            check_file(lock)
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            previous = None
        else:
            with os.fdopen(fd, "rb") as stream:
                check_file(stream.fileno())
                data = stream.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ManifestError("Stored manifest is unexpectedly large.")
            try:
                previous = json.loads(data)
            except (ValueError, UnicodeError):
                raise ManifestError("Stored manifest is invalid; inspect it before retrying.") from None
            if (not isinstance(previous, dict) or previous.get("identity") != identity
                    or previous.get("version") != 1 or set(previous) != {"version", "identity", "files", "credential_files", "urls"}):
                raise ManifestError("Stored manifest identity or format does not match the selected target.")
            for key in updates:
                validate_values(previous[key], key == "urls")
        result = previous or {"version": 1, "identity": identity, "files": {}, "credential_files": {}, "urls": {}}
        result = {**result, **{key: {**result[key], **updates[key]} for key in updates}}
        for key in updates:
            validate_values(result[key], key == "urls")
        changed = previous != result
        if changed and not module.check_mode:
            data = (json.dumps(result, indent=2, sort_keys=True) + "\n").encode()
            if len(data) > 1024 * 1024:
                raise ManifestError("Manifest is unexpectedly large.")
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
    except (AwcCredentialError, ManifestError) as error:
        module.fail_json(msg=str(error))
    except OSError:
        module.fail_json(msg="Cannot safely access deployment manifest storage; inspect ownership, permissions, and local state.")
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
