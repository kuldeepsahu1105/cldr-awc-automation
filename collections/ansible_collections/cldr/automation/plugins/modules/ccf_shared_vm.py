#!/usr/bin/python
"""Reconcile a standalone CCF VM using the public API."""

DOCUMENTATION = r"""
---
module: ccf_shared_vm
short_description: Reconcile one standalone shared-service VM
description:
  - Uses the public standalone VM inventory, create and commit APIs.
  - The project, standalone profile, image and flavor bindings, and quota must already exist.
  - Reuse requires explicit expected public-inventory flavor ID, image name and volume value.
  - The public VM inventory does not expose cloud-init, username, or image ID for verification.
    Existing VMs cannot be reused when cloud-init, username or metadata is supplied unless
    the caller explicitly accepts that these creation-only settings cannot be verified.
  - An existing VM in Waiting state is not committed automatically.
  - The commit API is project-scoped. Deployments in a project must be serialized, and
    no other VM may be waiting when this module commits a newly created VM.
  - Check mode is not supported.
options:
  api_url:
    type: str
    required: true
    description: HTTPS CCF API origin.
  organization_id:
    type: int
    required: true
    description: Organization containing the project.
  project_id:
    type: int
    required: true
    description: Existing shared-service project ID.
  name:
    type: str
    required: true
    description: Exact standalone VM name.
  flavor_name:
    type: str
    required: true
    description: Flavor name passed to the create API.
  expected_flavor_id:
    type: str
    required: true
    description: Expected flavorId in the public VM inventory.
  image:
    type: str
    required: true
    description: Image name or ID passed to the create API.
  expected_image_name:
    type: str
    required: true
    description: Expected imageName in the public VM inventory.
  volume_size:
    type: int
    required: true
    description: Root volume size in GiB passed to the create API.
  expected_volume_size:
    type: int
    required: true
    description: Expected volumeSize value in the public VM inventory.
  standalone_profile_id:
    type: int
    required: true
    description: Existing standalone profile ID.
  public_ip:
    type: bool
    default: false
    description: Whether to request a public IP.
  volume_type:
    type: str
    description: Optional volume type.
  username:
    type: str
    description: Optional initial VM username; cannot be verified on reuse.
  cloud_init:
    type: str
    description: Optional cloud-init data; cannot be verified on reuse.
  metadata:
    type: dict
    default: {}
    description: Optional key-value VM metadata; cannot be verified on reuse.
  allow_unverified_reuse:
    type: bool
    default: false
    description: Explicitly accept unverifiable creation-only settings when reusing an existing VM.
  retries:
    type: int
    default: 30
    description: Number of VM readiness checks.
  delay:
    type: int
    default: 60
    description: Seconds between readiness checks.
  access_key:
    type: str
    description: CCF robot access key.
  secret_key:
    type: str
    description: CCF robot secret key.
  token:
    type: str
    description: CCF bearer token.
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
"""

EXAMPLES = r"""
- name: Manage one shared-service VM
  cldr.automation.ccf_shared_vm:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    name: idp
    flavor_name: medium
    expected_flavor_id: medium
    image: image-id
    expected_image_name: ubuntu
    volume_size: 100
    expected_volume_size: 100
    standalone_profile_id: 9
    token: "{{ ccf_token }}"
"""

RETURN = r"""
vm:
  description: Verified public-inventory VM summary.
  returned: success
  type: dict
"""

import ipaddress
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


MAX_RESPONSE = 8 * 1024 * 1024
PENDING = {"Waiting", "Updating", "Repairing"}
STATUSES = PENDING | {"Ready", "Failure", "Deleting"}


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "project_id": {"type": "int", "required": True},
            "name": {"type": "str", "required": True},
            "flavor_name": {"type": "str", "required": True},
            "expected_flavor_id": {"type": "str", "required": True},
            "image": {"type": "str", "required": True},
            "expected_image_name": {"type": "str", "required": True},
            "volume_size": {"type": "int", "required": True},
            "expected_volume_size": {"type": "int", "required": True},
            "standalone_profile_id": {"type": "int", "required": True},
            "public_ip": {"type": "bool", "default": False},
            "volume_type": {"type": "str"},
            "username": {"type": "str"},
            "cloud_init": {"type": "str", "no_log": True},
            "metadata": {"type": "dict", "default": {}, "no_log": True},
            "allow_unverified_reuse": {"type": "bool", "default": False},
            "retries": {"type": "int", "default": 30},
            "delay": {"type": "int", "default": 60},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "token": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_together=[["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=True,
    )
    a = module.params
    if module.check_mode:
        module.fail_json(msg="Check mode is not supported for standalone VM changes.")
    try:
        parsed = urlsplit(a["api_url"])
        valid_url = (parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password
                     and parsed.path in ("", "/") and not parsed.query and not parsed.fragment and parsed.port != 0)
    except ValueError:
        valid_url = False
    token, key, secret = (a[field] or "" for field in ("token", "access_key", "secret_key"))
    if not valid_url or not ((token and not key and not secret) or (key and secret and not token)):
        module.fail_json(msg="Provide an HTTPS CCF API origin and one complete authentication method.")
    if (any(not 1 <= a[field] <= 2147483647 for field in
            ("organization_id", "project_id", "standalone_profile_id"))
            or not re.fullmatch(r"[a-z](?!.*--)[a-z0-9-]*", a["name"])
            or a["name"].endswith("-") or not 1 <= a["volume_size"] <= 4095
            or a["expected_volume_size"] < 1 or not 1 <= a["retries"] <= 120
            or not 0 <= a["delay"] <= 300):
        module.fail_json(msg="Provide valid organization, project, profile, VM and readiness settings.")
    for field in ("flavor_name", "expected_flavor_id", "image", "expected_image_name"):
        if not a[field] or a[field] != a[field].strip():
            module.fail_json(msg="Provide exact nonempty flavor and image settings.")
    if a["cloud_init"] is not None and not 1 <= len(a["cloud_init"]) <= 10000:
        module.fail_json(msg="Cloud-init must contain 1 to 10000 characters.")
    if any(not isinstance(k, str) or not k or not isinstance(v, str) for k, v in a["metadata"].items()):
        module.fail_json(msg="VM metadata must contain nonempty string keys and string values.")

    changed = False

    def fail(message):
        if changed:
            message += " The VM or deployment may have changed; inspect CCF before retrying."
        module.fail_json(msg=message, changed=changed)

    def request(method, path, body=None):
        nonlocal changed
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        if method != "GET":
            changed = True
        try:
            response = open_url(
                a["api_url"].rstrip("/") + path, method=method, headers=headers, data=data,
                timeout=20, validate_certs=True, ca_path=a["ca_path"],
                url_username=key or None, url_password=secret or None,
                force_basic_auth=bool(key), follow_redirects="none",
                unredirected_headers=["Authorization"], use_netrc=False,
            )
            with response:
                status = response.getcode()
                content = response.read(MAX_RESPONSE + 1)
        except HTTPError as error:
            fail("CCF VM request failed (HTTP %s)." % error.code)
        except (URLError, OSError, ValueError):
            fail("CCF VM request failed; check connectivity and TLS.")
        if status != 200 or len(content) > MAX_RESPONSE:
            fail("CCF returned an invalid VM response.")
        if not content and method != "GET":
            return {}
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid VM data.")
        if not isinstance(result, dict):
            fail("CCF returned an invalid VM response.")
        return result

    def inventory():
        items, identifiers, expected = [], set(), None
        for _ in range(100):
            query = urlencode({"ProjectId": a["project_id"], "OrganizationId": a["organization_id"],
                               "Offset": len(items), "Limit": 100})
            page = request("GET", "/api/v1/standalone?" + query)
            batch, total, offset, more = (page.get(k) for k in ("data", "totalCount", "offset", "hasMore"))
            if (not isinstance(batch, list) and batch is not None or "data" not in page
                    or type(total) is not int or total < 0 or type(offset) is not int or offset != len(items)
                    or type(more) is not bool or expected is not None and total != expected):
                fail("CCF returned an incomplete or inconsistent VM inventory.")
            batch = batch or []
            count = len(items) + len(batch)
            if (len(batch) > 100 or count > total or more != (count < total)
                    or more and (not batch or page.get("nextOffset") != count)):
                fail("CCF returned an incomplete or inconsistent VM inventory.")
            for item in batch:
                if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                        or item["id"] in identifiers or type(item.get("projectId")) is not int
                        or item["projectId"] != a["project_id"]
                        or type(item.get("organizationId")) is not int or item["organizationId"] != a["organization_id"]
                        or not isinstance(item.get("name"), str) or not item["name"]
                        or not isinstance(item.get("status"), str) or item["status"] not in STATUSES):
                    fail("CCF returned invalid or duplicate VM inventory data.")
                identifiers.add(item["id"])
                items.append(item)
            expected = total
            if not more:
                return items
        fail("CCF VM inventory exceeded the pagination limit.")

    def select(items):
        found = [item for item in items if item["name"] == a["name"]]
        if len(found) > 1:
            fail("Multiple VMs have the requested name.")
        return found[0] if found else None

    def verify(item):
        profile = item.get("standAloneProfile")
        if (item.get("flavorId") != a["expected_flavor_id"]
                or item.get("imageName") != a["expected_image_name"]
                or type(item.get("volumeSize")) is not int or item["volumeSize"] != a["expected_volume_size"]
                or type(item.get("publicIpEnabled")) is not bool or item["publicIpEnabled"] != a["public_ip"]
                or not isinstance(profile, dict) or type(profile.get("id")) is not int
                or profile["id"] != a["standalone_profile_id"]
                or a["volume_type"] is not None and item.get("volumeType") != a["volume_type"]):
            fail("Existing VM settings differ or cannot be verified from the public inventory.")

    items = inventory()
    vm = select(items)
    if vm:
        verify(vm)
        if a["cloud_init"] is not None or a["username"] is not None or a["metadata"]:
            if not a["allow_unverified_reuse"]:
                fail("Cloud-init, username and metadata cannot be verified for an existing VM.")
            module.warn("Cloud-init, username and metadata were not verified on the existing VM.")
        if vm["status"] == "Waiting":
            fail("An existing VM is waiting for commit; inspect the project before committing it.")
    else:
        if any(item["status"] == "Waiting" for item in items):
            fail("Another VM is waiting in the project; the project-scoped commit cannot be isolated.")
        body = {"name": a["name"], "flavorName": a["flavor_name"], "volumeSize": a["volume_size"],
                "publicIpEnabled": a["public_ip"], "image": a["image"],
                "standAloneProfileId": a["standalone_profile_id"], "projectId": a["project_id"], "count": 1}
        for source, target in (("volume_type", "volumeType"), ("username", "username"), ("cloud_init", "cloudInit")):
            if a[source] is not None:
                body[target] = a[source]
        if a["metadata"]:
            body["standAloneMetaDatas"] = [{"key": k, "value": v} for k, v in sorted(a["metadata"].items())]
        created = request("POST", "/api/v1/standalone/create", body)
        if created.get("isError") is not False:
            fail("CCF rejected or did not confirm the VM creation.")
        for attempt in range(a["retries"]):
            items = inventory()
            vm = select(items)
            if any(item["status"] == "Waiting" and item["name"] != a["name"] for item in items):
                fail("Another VM is waiting in the project; the project-scoped commit cannot be isolated.")
            if vm:
                verify(vm)
                if vm["status"] != "Waiting":
                    fail("The newly created VM is not waiting for commit.")
                break
            if attempt + 1 < a["retries"]:
                time.sleep(a["delay"])
        else:
            fail("The newly created VM was not found before the project-scoped commit.")
        commit = request("POST", "/api/v1/project-deployment/commit-vm", {"projectId": a["project_id"]})
        if commit.get("isError", False) is not False:
            fail("CCF rejected the VM deployment commit.")

    for attempt in range(a["retries"]):
        vm = select(inventory())
        if vm:
            verify(vm)
            if vm["status"] in ("Failure", "Deleting"):
                fail("CCF reported a failed or deleting VM.")
            if vm["status"] == "Ready" and vm.get("ipAddress"):
                try:
                    if not isinstance(vm["ipAddress"], str):
                        raise ValueError
                    ipaddress.ip_address(vm["ipAddress"])
                except ValueError:
                    fail("CCF returned an invalid VM IP address.")
                module.exit_json(changed=changed, vm={"id": vm["id"], "name": vm["name"],
                                 "status": vm["status"], "ip_address": vm["ipAddress"]})
        if attempt + 1 < a["retries"]:
            time.sleep(a["delay"])
    fail("The requested VM did not become ready with an IP address.")


if __name__ == "__main__":
    main()
