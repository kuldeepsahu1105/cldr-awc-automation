#!/usr/bin/python
"""Store one-time CCF robot credentials without overwriting existing files."""

DOCUMENTATION = r"""
---
module: ccf_robot_store
short_description: Safely persist CCF robot credentials on the Ansible controller
description:
  - Uses a private directory, exclusive file creation, and a pending marker.
  - The pending marker prevents automatic retries after an uncertain creation.
options:
  directory:
    type: path
    required: true
    description: Private directory owned by the controller user with mode 0700.
  name:
    type: str
    required: true
    description: CCF robot name.
  organization_id:
    type: int
    required: true
    description: CCF organization ID used to distinguish credential files.
  operation:
    type: str
    required: true
    choices: [inspect, reserve, save, release]
    description: Local credential storage operation.
  credentials:
    type: dict
    description: One-time credential data to save; never logged.
"""

import json
import os
import re
import stat

from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(
        argument_spec={
            "directory": {"type": "path", "required": True},
            "name": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "operation": {"type": "str", "choices": ["inspect", "reserve", "save", "release"], "required": True},
            "credentials": {"type": "dict", "no_log": True},
        },
        supports_check_mode=False,
    )
    directory = os.path.normpath(module.params["directory"])
    name = module.params["name"]
    org_id = module.params["organization_id"]
    operation = module.params["operation"]
    if not os.path.isabs(directory) or directory == "/" or org_id <= 0 or not re.fullmatch(r"[a-z][a-z0-9-]{1,28}[a-z0-9]", name):
        module.fail_json(msg="Invalid credential directory, robot name, or organization ID.")
    filename = f"{name}-org-{org_id}.json"
    pending = filename + ".pending"
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        directory_fd = os.open(directory, flags)
        directory_stat = os.fstat(directory_fd)
        if not stat.S_ISDIR(directory_stat.st_mode) or directory_stat.st_uid != os.geteuid() or stat.S_IMODE(directory_stat.st_mode) != 0o700:
            module.fail_json(msg="Credential directory must be owned by the current user with mode 0700.")

        def secure_read(entry):
            try:
                fd = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
            except FileNotFoundError:
                return None
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
                    module.fail_json(msg="Credential or pending file must be owned by the current user with mode 0600.")
                content = stream.read(65537)
                if len(content) > 65536:
                    module.fail_json(msg="Credential or pending file is unexpectedly large.")
                return content

        def secure_create(entry, content):
            fd = os.open(entry, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(directory_fd)

        if operation == "inspect":
            data = secure_read(filename)
            is_pending = secure_read(pending) is not None
            if data is not None:
                try:
                    credentials = json.loads(data)
                except (ValueError, UnicodeError):
                    module.fail_json(msg="Credential file is invalid. Resolve the saved credentials before retrying.")
                if not isinstance(credentials, dict):
                    module.fail_json(msg="Credential file is invalid. Resolve the saved credentials before retrying.")
            else:
                credentials = None
            module.exit_json(changed=False, exists=data is not None, pending=is_pending,
                             credentials=credentials, path=os.path.join(directory, filename))
        if operation == "reserve":
            secure_create(pending, b"Robot creation pending; inspect CCF and credentials before removing this file.\n")
        elif operation == "save":
            credentials = module.params["credentials"]
            if not isinstance(credentials, dict) or not credentials.get("accessKey") or not credentials.get("secretKey"):
                module.fail_json(msg="CCF did not return a complete robot credential pair.")
            if secure_read(pending) is None:
                module.fail_json(msg="Robot creation reservation is missing.")
            secure_create(filename, (json.dumps(credentials, sort_keys=True) + "\n").encode("utf-8"))
        else:
            if secure_read(pending) is None or secure_read(filename) is None:
                module.fail_json(msg="Robot reservation or saved credentials are missing.")
            os.unlink(pending, dir_fd=directory_fd)
            os.fsync(directory_fd)
        module.exit_json(changed=True, path=os.path.join(directory, filename))
    except OSError as error:
        module.fail_json(msg=f"Credential storage operation failed: {error.strerror or 'filesystem error'}. Inspect CCF and local files before retrying.")


if __name__ == "__main__":
    main()
