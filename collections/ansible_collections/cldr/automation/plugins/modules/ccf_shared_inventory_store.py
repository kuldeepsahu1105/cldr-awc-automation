#!/usr/bin/python
"""Safely write a target-bound shared-service inventory."""

DOCUMENTATION = r"""
---
module: ccf_shared_inventory_store
short_description: Store a target-bound shared-service inventory
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Refuses to replace an inventory belonging to another target or an unbound legacy file.
options:
  path:
    type: path
    required: true
    description: Absolute inventory path on the controller.
  origin:
    type: str
    required: true
    description: HTTPS CCF origin.
  organization_id:
    type: int
    required: true
    description: CCF organization ID.
  project_id:
    type: int
    required: true
    description: CCF project ID.
  content:
    type: str
    required: true
    description: Rendered Ansible inventory without its target binding header.
  create_parents:
    type: bool
    default: false
    description: Create missing parent directories privately for the default inventory location.
"""

EXAMPLES = r"""
- name: Save a shared-service inventory
  cldr.automation.ccf_shared_inventory_store:
    path: /home/example/.local/share/inventory/shared.yml
    origin: https://ccf.example.com
    organization_id: 12
    project_id: 34
    content: "{{ lookup('template', 'shared-services-inventory.yml.j2') }}"
"""

RETURN = r"""
path:
  description: Private inventory file path.
  returned: always
  type: str
"""

import fcntl
import json
import os
import stat
import uuid

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_credentials import canonical_origin, AwcCredentialError


class InventoryError(Exception):
    pass


def check_file(fd):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise InventoryError("Inventory and lock files must be user-owned regular files with mode 0600 and no hard links.")


def main():
    module = AnsibleModule(
        argument_spec={
            "path": {"type": "path", "required": True},
            "origin": {"type": "str", "required": True, "no_log": True},
            "organization_id": {"type": "int", "required": True},
            "project_id": {"type": "int", "required": True},
            "content": {"type": "str", "required": True, "no_log": True},
            "create_parents": {"type": "bool", "default": False},
        },
        supports_check_mode=False,
    )
    p = module.params
    parent = lock = None
    temp = None
    try:
        path = p["path"]
        if not os.path.isabs(path) or os.path.normpath(path) != path or path == "/":
            raise InventoryError("Inventory path must be a normalized absolute file path.")
        if p["organization_id"] <= 0 or p["project_id"] <= 0:
            raise InventoryError("Inventory organization and project IDs must be positive.")
        identity = {"origin": canonical_origin(p["origin"]), "organization_id": p["organization_id"],
                    "project_id": p["project_id"]}
        header = "# cldr-shared-inventory-v1: " + json.dumps(identity, sort_keys=True, separators=(",", ":")) + "\n"
        content = (header + p["content"].rstrip("\n") + "\n").encode("utf-8")
        if len(content) > 4 * 1024 * 1024:
            raise InventoryError("Shared inventory is unexpectedly large.")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open("/", flags)
        parts = path.split("/")[1:]
        name = parts[-1]
        for component in parts[:-1]:
            try:
                child = os.open(component, flags, dir_fd=parent)
            except FileNotFoundError:
                if not p["create_parents"]:
                    raise
                try:
                    os.mkdir(component, 0o700, dir_fd=parent)
                    os.fsync(parent)
                except FileExistsError:
                    pass
                child = os.open(component, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise InventoryError("Inventory directory must be user-owned and not group- or world-writable.")
        lock_name = "." + name + ".lock"
        try:
            lock = os.open(lock_name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            os.fchmod(lock, 0o600)
        except FileExistsError:
            lock = os.open(lock_name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        check_file(lock)
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            previous = None
        else:
            with os.fdopen(fd, "rb") as stream:
                check_file(stream.fileno())
                previous = stream.read(4 * 1024 * 1024 + 1)
            if len(previous) > 4 * 1024 * 1024 or not previous.startswith(header.encode()):
                raise InventoryError("Existing inventory has a different or unverifiable target; choose another path or migrate it explicitly.")
        changed = previous != content
        if changed:
            temp = "." + uuid.uuid4().hex + ".tmp"
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
            temp = None
            os.fsync(parent)
        module.exit_json(changed=changed, path=path)
    except (AwcCredentialError, InventoryError) as error:
        module.fail_json(msg=str(error))
    except OSError:
        module.fail_json(msg="Cannot safely write the inventory; inspect its path, ownership and permissions.")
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
