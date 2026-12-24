#!/usr/bin/python
"""Store one-time CCF robot credentials without overwriting existing files."""

DOCUMENTATION = r"""
---
module: ccf_robot_store
short_description: Safely persist CCF robot credentials on the Ansible controller
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Uses a private directory, target-specific filenames, exclusive file creation, and a pending marker.
  - The pending marker prevents automatic retries after an uncertain creation.
  - Reuses an older unscoped credential file only when its saved target identity matches.
  - Check mode is not supported.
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
  api_url:
    type: str
    required: true
    description: HTTPS origin of the target CCF API.
  domain_id:
    type: int
    required: true
    description: Authenticated CCF domain ID.
  operation:
    type: str
    required: true
    choices: [inspect, reserve, save, release]
    description: Local credential storage operation.
  credentials:
    type: dict
    description:
      - One-time credential data to save.
      - Required for O(operation=save).
      - Use V(no_log=true) on tasks that read or save credentials.
"""

EXAMPLES = r"""
- name: Inspect locally saved robot credentials
  cldr.automation.ccf_robot_store:
    directory: /home/example/.local/share/cldr-awc-automation/credentials
    name: example-robot
    organization_id: 7
    api_url: https://ccf.example.com
    domain_id: 2
    operation: inspect
  register: robot_store
  no_log: true

- name: Reserve the robot credential file before creating the robot
  cldr.automation.ccf_robot_store:
    directory: /home/example/.local/share/cldr-awc-automation/credentials
    name: example-robot
    organization_id: 7
    api_url: https://ccf.example.com
    domain_id: 2
    operation: reserve
  no_log: true
"""

RETURN = r"""
path:
  description: Path to the matching scoped or verified legacy robot credential file.
  returned: On success.
  type: str
exists:
  description: Whether the credential file exists.
  returned: When operation is inspect.
  type: bool
pending:
  description: Whether a creation reservation exists.
  returned: When operation is inspect.
  type: bool
target_verified:
  description: Whether saved metadata matches the selected CCF target.
  returned: When operation is inspect.
  type: bool
credentials:
  description: Saved robot credentials, if present. Treat this value as secret.
  returned: When operation is inspect.
  type: dict
"""

import hashlib
import json
import os
import re
import stat
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(
        argument_spec={
            "directory": {"type": "path", "required": True},
            "name": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "api_url": {"type": "str", "required": True},
            "domain_id": {"type": "int", "required": True},
            "operation": {"type": "str", "choices": ["inspect", "reserve", "save", "release"], "required": True},
            "credentials": {"type": "dict", "no_log": True},
        },
        supports_check_mode=False,
    )
    directory = os.path.normpath(module.params["directory"])
    name = module.params["name"]
    org_id = module.params["organization_id"]
    domain_id = module.params["domain_id"]
    operation = module.params["operation"]
    def normalized_origin(value):
        if not isinstance(value, str):
            return None
        try:
            url = urlsplit(value)
            if (url.scheme.lower() != "https" or not url.hostname or url.username or url.password
                    or url.path not in ("", "/") or url.query or url.fragment or url.port == 0):
                return None
            host = url.hostname.lower()
            if ":" in host:
                host = "[" + host + "]"
            port = "" if url.port in (None, 443) else ":" + str(url.port)
            return "https://" + host + port
        except (ValueError, TypeError):
            return None

    origin = normalized_origin(module.params["api_url"])
    if (not os.path.isabs(directory) or directory == "/" or not 0 < org_id <= 2147483647
            or not 0 < domain_id <= 2147483647
            or not origin or not re.fullmatch(r"[a-z][a-z0-9-]{1,28}[a-z0-9]", name)):
        module.fail_json(msg="Invalid credential directory, robot name, or CCF target identity.")
    target = json.dumps([origin, domain_id, org_id, name], separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(target.encode("utf-8")).hexdigest()
    filename = f"{name}-org-{org_id}-{digest}.json"
    legacy_filename = f"{name}-org-{org_id}.json"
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

        def parse_credentials(data):
            if data is not None:
                try:
                    credentials = json.loads(data)
                except (ValueError, UnicodeError):
                    module.fail_json(msg="Credential file is invalid. Resolve the saved credentials before retrying.")
                if not isinstance(credentials, dict):
                    module.fail_json(msg="Credential file is invalid. Resolve the saved credentials before retrying.")
                return credentials
            return None

        def matches_target(credentials):
            return (isinstance(credentials, dict)
                    and normalized_origin(credentials.get("api_url")) == origin
                    and type(credentials.get("domain_id")) is int and credentials["domain_id"] == domain_id
                    and type(credentials.get("organization_id")) is int and credentials["organization_id"] == org_id
                    and credentials.get("name") == name)

        if operation in ("inspect", "reserve"):
            data = secure_read(filename)
            credentials = parse_credentials(data)
            if data is not None and not matches_target(credentials):
                module.fail_json(msg="Saved credentials do not match the selected CCF target.")
            is_pending = secure_read(pending) is not None
            selected = filename
            legacy = False
            if data is None and not is_pending:
                legacy_pending = secure_read(legacy_filename + ".pending") is not None
                legacy_data = secure_read(legacy_filename)
                legacy_credentials = parse_credentials(legacy_data)
                if legacy_pending:
                    module.fail_json(msg="An unscoped robot reservation exists. Inspect CCF and the legacy pending file before proceeding.")
                if matches_target(legacy_credentials):
                    data, credentials, selected, legacy = legacy_data, legacy_credentials, legacy_filename, True
            if operation == "inspect":
                module.exit_json(changed=False, exists=data is not None, pending=is_pending,
                                 credentials=credentials, path=os.path.join(directory, selected),
                                 legacy=legacy, target_verified=data is not None and matches_target(credentials))
            if data is not None:
                module.fail_json(msg="Credentials for this CCF target already exist; refusing to reserve a new pair.")
        if operation == "reserve":
            secure_create(pending, b"Robot creation pending; inspect CCF and credentials before removing this file.\n")
        elif operation == "save":
            credentials = module.params["credentials"]
            if not isinstance(credentials, dict) or not credentials.get("accessKey") or not credentials.get("secretKey"):
                module.fail_json(msg="CCF did not return a complete robot credential pair.")
            if not matches_target(credentials):
                module.fail_json(msg="Robot credentials do not match the selected CCF target.")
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
