#!/usr/bin/python
"""Bind project images through the CCF public API."""

DOCUMENTATION = r"""
---
module: ccf_project_images
short_description: Bind images to a CCF project
description:
  - Binds missing image IDs without explicitly unbinding existing images.
  - Reads complete inventories and verifies bindings after a write.
  - Serialize project image changes because the API has no conditional update.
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
    description: Project receiving the image bindings.
  images:
    type: list
    elements: str
    required: true
    description: Exact CCF image IDs to bind.
  token:
    type: str
    description: CCF bearer token.
  access_key:
    type: str
    description: CCF robot access key.
  secret_key:
    type: str
    description: CCF robot secret key.
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
"""

EXAMPLES = r"""
- name: Bind VM images
  cldr.automation.ccf_project_images:
    api_url: https://ccf.example.com
    organization_id: 7
    project_id: 42
    images: [image-id]
    token: "{{ ccf_token }}"
"""

RETURN = r"""
images:
  description: Requested distinct image IDs.
  returned: success
  type: list
  elements: str
missing_images:
  description: Image IDs missing before reconciliation.
  returned: success
  type: list
  elements: str
"""

import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "project_id": {"type": "int", "required": True},
            "images": {"type": "list", "elements": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        required_together=[["access_key", "secret_key"]],
        mutually_exclusive=[["token", "access_key"], ["token", "secret_key"]],
        supports_check_mode=True,
    )
    a = module.params
    try:
        parsed = urlsplit(a["api_url"])
        valid_url = (parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password
                     and parsed.path in ("", "/") and not parsed.query and not parsed.fragment and parsed.port != 0)
    except ValueError:
        valid_url = False
    token, key, secret = (a[field] or "" for field in ("token", "access_key", "secret_key"))
    if (not valid_url or any(not 1 <= a[field] <= 2147483647 for field in ("organization_id", "project_id"))
            or not ((token and not key and not secret) or (key and secret and not token))):
        module.fail_json(msg="Provide an HTTPS origin, positive IDs and one complete authentication method.")
    if not a["images"] or any(not image or image != image.strip() for image in a["images"]):
        module.fail_json(msg="Provide nonempty exact image IDs without surrounding whitespace.")
    desired = list(dict.fromkeys(a["images"]))
    attempted = False

    def fail(message):
        if attempted:
            message += " Image bindings may have changed; inspect CCF before retrying."
        module.fail_json(msg=message, changed=attempted)

    def request(method, path, body=None):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        try:
            response = open_url(a["api_url"].rstrip("/") + path, method=method, headers=headers,
                                data=data, timeout=20, validate_certs=True, ca_path=a["ca_path"],
                                url_username=key or None, url_password=secret or None,
                                force_basic_auth=bool(key), follow_redirects="none",
                                unredirected_headers=["Authorization"], use_netrc=False)
            with response:
                status, content = response.getcode(), response.read(8 * 1024 * 1024 + 1)
        except HTTPError as error:
            fail("CCF image request failed (HTTP %s)." % error.code)
        except (URLError, OSError, ValueError):
            fail("CCF image request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid image response.")
        if not content and method == "POST":
            return {}
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid image data.")
        if not isinstance(result, dict):
            fail("CCF returned invalid image data.")
        return result

    def pages(path, query):
        items, identifiers, expected = [], set(), None
        for _ in range(100):
            page = request("GET", path + "?" + urlencode(dict(query, Limit=100, Offset=len(items))))
            batch, total = page.get("data"), page.get("totalCount")
            if ("data" not in page or not isinstance(batch, (list, type(None)))
                    or type(total) is not int or total < 0 or expected is not None and total != expected):
                fail("CCF returned an incomplete or inconsistent inventory.")
            batch = batch or []
            count = len(items) + len(batch)
            if (len(batch) > 100 or count > total or type(page.get("offset")) is not int
                    or page["offset"] != len(items) or type(page.get("hasMore")) is not bool
                    or page["hasMore"] != (count < total)
                    or count < total and (not batch or page.get("nextOffset") != count)):
                fail("CCF returned an incomplete or inconsistent inventory.")
            for item in batch:
                if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                        or item["id"] in identifiers):
                    fail("CCF returned invalid or duplicate inventory records.")
                identifiers.add(item["id"])
                items.append(item)
            expected = total
            if count == total:
                return items
        fail("CCF inventory exceeded the pagination limit.")

    org, project = a["organization_id"], a["project_id"]
    projects = pages("/api/v1/projects", {"OrganizationId": org, "Id": project})
    if (len(projects) != 1 or projects[0].get("id") != project
            or type(projects[0].get("organizationId")) is not int or projects[0]["organizationId"] != org):
        fail("Project was not uniquely verified in the selected organization.")

    def bound_images():
        items = pages("/api/v1/images/projects/list", {"OrganizationId": org, "ProjectId": project})
        images = set()
        for item in items:
            image = item.get("imageId")
            if (type(item.get("projectId")) is not int or item["projectId"] != project
                    or not isinstance(image, str) or not image or image in images):
                fail("CCF returned unverifiable or duplicate image bindings.")
            images.add(image)
        return images

    existing = bound_images()
    missing = [image for image in desired if image not in existing]
    if missing and not module.check_mode:
        attempted = True
        result = request("POST", "/api/v1/images/bind",
                         {"projectId": project, "images": sorted(existing) + missing})
        if result.get("isError", False) is not False:
            fail("CCF rejected the image binding.")
        for attempt in range(5):
            if (existing | set(desired)).issubset(bound_images()):
                break
            if attempt < 4:
                time.sleep(2)
        else:
            fail("CCF accepted image binding, but it could not be verified.")
    module.exit_json(changed=bool(missing), images=desired, missing_images=missing)


if __name__ == "__main__":
    main()
