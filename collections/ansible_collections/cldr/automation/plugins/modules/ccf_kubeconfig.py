#!/usr/bin/python
"""Ensure a project kubeconfig and download it securely."""

DOCUMENTATION = r"""
---
module: ccf_kubeconfig
short_description: Ensure and download a CCF project kubeconfig
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Creates or reuses a named, project-wide cluster-admin kubeconfig.
  - Downloads it to the module execution host using an atomic, mode 0600 file.
  - Validates the downloaded kubeconfig before replacing the destination.
  - Existing named kubeconfigs with incompatible role, scope or namespace are rejected.
  - Check mode is not supported.
requirements:
  - PyYAML on the module execution host
options:
  api_url:
    type: str
    required: true
    description: HTTPS URL of the CCF API, without a path.
  project_id:
    type: int
    required: true
    description: Project ID.
  name:
    type: str
    required: true
    description: Kubeconfig display name.
  dest:
    type: path
    required: true
    description: Destination on the module execution host; parent directory must exist.
  token:
    type: str
    description: CCF user token, mutually exclusive with robot credentials.
  access_key:
    type: str
    description: CCF robot access key.
  secret_key:
    type: str
    description: CCF robot secret key.
  ca_path:
    type: path
    description: Trusted CA bundle on the execution host.
"""

EXAMPLES = r"""
- name: Create and download a project kubeconfig
  cldr.automation.ccf_kubeconfig:
    api_url: https://ccf.example.com
    project_id: 42
    name: team-kubeconfig
    dest: /secure/path/kubeconfig
    token: "{{ ccf_token }}"
  delegate_to: localhost
  no_log: true
"""

RETURN = r"""
kubeconfig_id:
  description: ID of the matching CCF kubeconfig.
  returned: success
  type: int
dest:
  description: Destination path on the execution host.
  returned: success
  type: str
"""

import json
import os
import re
import secrets
import stat
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url

try:
    import yaml
except ImportError:
    yaml = None


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "project_id": {"type": "int", "required": True},
            "name": {"type": "str", "required": True},
            "dest": {"type": "path", "required": True},
            "token": {"type": "str", "no_log": True},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_together=[["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=False,
    )
    args = module.params
    if yaml is None:
        module.fail_json(msg="PyYAML is required on the module execution host.")
    parsed = urlsplit(args["api_url"])
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        module.fail_json(msg="Provide an HTTPS CCF API URL without a path.")
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide one complete CCF authentication method.")
    name, project_id = args["name"], args["project_id"]
    if (project_id <= 0 or not 3 <= len(name) <= 63
            or not re.fullmatch(r"[a-z](?!.*--)[a-z0-9-]*[a-z0-9]", name)):
        module.fail_json(msg="Provide a positive project ID and a valid kubeconfig name.")

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " The kubeconfig may have changed; inspect CCF and the destination before retrying."
        module.fail_json(msg=message, changed=write_attempted)

    def request(method, path, body=None, raw=False):
        headers = {"Accept": "text/plain" if raw else "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        try:
            with open_url(args["api_url"].rstrip("/") + path, data=data, headers=headers,
                          method=method, timeout=20, validate_certs=True, ca_path=args["ca_path"],
                          url_username=key or None, url_password=secret or None,
                          force_basic_auth=bool(key), follow_redirects="none",
                          unredirected_headers=["Authorization"], use_netrc=False) as response:
                status = response.getcode()
                content = response.read(10 * 1024 * 1024 + 1)
        except HTTPError as error:
            fail("CCF kubeconfig request failed (HTTP status %s)." % error.code)
        except (URLError, OSError, ValueError):
            fail("CCF kubeconfig request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 10 * 1024 * 1024 or not content:
            fail("CCF returned an invalid kubeconfig response.")
        if raw:
            return content
        try:
            return json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid kubeconfig data.")

    def inventory():
        items, seen, expected = [], set(), None
        for _ in range(100):
            query = urlencode({"ProjectId": project_id, "Limit": 100, "Offset": len(items)})
            result = request("GET", "/api/v1/kubeconfig?" + query)
            if not isinstance(result, dict):
                fail("CCF returned an invalid kubeconfig inventory.")
            batch, total = result.get("data"), result.get("totalCount")
            if ("data" not in result or not isinstance(batch, (list, type(None))) or type(total) is not int or total < 0
                    or (expected is not None and total != expected)):
                fail("CCF returned an incomplete or inconsistent kubeconfig inventory.")
            batch = batch or []
            if len(batch) > 100 or len(items) + len(batch) > total or (not batch and len(items) < total):
                fail("CCF returned an incomplete or inconsistent kubeconfig inventory.")
            for item in batch:
                if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                        or item.get("projectId") != project_id or not isinstance(item.get("displayName"), str)
                        or item["id"] in seen):
                    fail("CCF returned invalid or duplicate kubeconfig inventory data.")
                seen.add(item["id"])
                items.append(item)
            expected = total
            if len(items) == total:
                return items
        fail("CCF kubeconfig inventory exceeded the safe pagination limit.")

    def match():
        matches = [item for item in inventory() if item["displayName"] == name]
        if len(matches) > 1:
            fail("Multiple kubeconfigs have the requested name in the project.")
        if matches:
            item = matches[0]
            if (item.get("kubeConfigRoleName") != "cluster-admin"
                    or item.get("isAccessibleForAll") is not True
                    or "namespace" not in item or item["namespace"] not in (None, "")
                    or item.get("canDownload") is not True):
                fail("Existing kubeconfig has an incompatible role, scope, namespace or download permission.")
            return item
        return None

    item = match()
    changed = False
    if item is None:
        roles = request("GET", "/api/v1/kubeconfigrole")
        if (not isinstance(roles, dict) or not isinstance(roles.get("data"), list)
                or type(roles.get("totalCount")) is not int or roles["totalCount"] != len(roles["data"])):
            fail("CCF returned an incomplete kubeconfig role inventory.")
        matches = [role for role in roles["data"] if isinstance(role, dict) and role.get("name") == "cluster-admin"]
        if len(matches) != 1 or type(matches[0].get("id")) is not int or matches[0]["id"] <= 0:
            fail("The cluster-admin kubeconfig role must match exactly one role.")
        write_attempted = True
        result = request("POST", "/api/v1/kubeconfig", {
            "name": name, "projectId": project_id, "isAccessibleForAll": True,
            "kubeConfigRoleId": matches[0]["id"],
        })
        if not isinstance(result, dict) or result.get("isError") is not False:
            fail("CCF rejected the kubeconfig creation.")
        for attempt in range(5):
            item = match()
            if item is not None:
                break
            if attempt < 4:
                time.sleep(2)
        if item is None or (result.get("id") is not None and str(item["id"]) != str(result["id"])):
            fail("CCF accepted the kubeconfig creation, but it could not be verified.")
        changed = True

    content = request("POST", "/api/v1/kubeconfig/download",
                      {"id": item["id"], "projectId": project_id}, raw=True)
    try:
        config = yaml.safe_load(content)
    except (yaml.YAMLError, UnicodeError, ValueError, RecursionError):
        fail("CCF returned an invalid kubeconfig document.")
    if not isinstance(config, dict) or config.get("apiVersion") != "v1" or config.get("kind") != "Config":
        fail("CCF returned an invalid kubeconfig document.")
    clusters, contexts = config.get("clusters"), config.get("contexts")
    if (not isinstance(clusters, list) or not clusters or not isinstance(contexts, list) or not contexts
            or any(not isinstance(c, dict) or not isinstance(c.get("name"), str) or not c["name"]
                   or not isinstance(c.get("cluster"), dict)
                   or not isinstance(c["cluster"].get("server"), str) or not c["cluster"]["server"]
                   for c in clusters)):
        fail("CCF returned an invalid kubeconfig document.")
    cluster_names = {c["name"] for c in clusters}
    if any(not isinstance(c, dict) or not isinstance(c.get("name"), str) or not c["name"]
           or not isinstance(c.get("context"), dict) or not isinstance(c["context"].get("cluster"), str)
           or c["context"]["cluster"] not in cluster_names for c in contexts):
        fail("CCF returned an invalid kubeconfig document.")
    dest = os.path.abspath(args["dest"])
    parent, leaf = os.path.split(dest)
    temporary = None
    try:
        try:
            fd = os.open(dest, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            current, mode = None, None
        else:
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    fail("Kubeconfig destination must be a regular file with one link, not a symlink or special file.")
                current = stream.read(10 * 1024 * 1024 + 1)
                mode = stat.S_IMODE(info.st_mode)
                if current == content and mode != 0o600:
                    write_attempted = True
                    os.fchmod(stream.fileno(), 0o600)
                    changed = True
        if current != content:
            temporary = os.path.join(parent, "." + leaf + "." + secrets.token_hex(16))
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fchmod(stream.fileno(), 0o600)
            write_attempted = True
            os.replace(temporary, dest)
            temporary = None
            changed = True
    except (OSError, ValueError):
        fail("Unable to safely write the kubeconfig destination.")
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
    module.exit_json(changed=changed, kubeconfig_id=item["id"], dest=dest)


if __name__ == "__main__":
    main()
