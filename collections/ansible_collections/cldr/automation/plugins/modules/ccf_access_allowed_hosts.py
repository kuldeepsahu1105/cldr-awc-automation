#!/usr/bin/python
"""Reconcile explicitly requested CCF access-profile allowed hosts."""

DOCUMENTATION = r"""
---
module: ccf_access_allowed_hosts
short_description: Reconcile restricted CCF access-profile allowed hosts
author: [CCF and AWC automation contributors]
description:
  - Validates IPv4 CIDRs or adds missing allowed hosts to a selected access profile.
  - Never edits or deletes existing allowed hosts.
  - Refuses unrestricted or unverifiable existing hosts.
  - These CCF allowed hosts are not standalone-profile port-based security groups.
options:
  action:
    type: str
    choices: [validate, ensure]
    default: ensure
    description: Validate input only, or reconcile it against CCF.
  hosts:
    type: list
    elements: dict
    required: true
    description: Restricted IPv4 CIDRs and optional descriptions. Empty only for existing-host verification.
    suboptions:
      cidr:
        type: str
        required: true
        description: IPv4 CIDR with a nonzero prefix length.
      description:
        type: str
        description: Optional description of 3 to 100 characters.
  permitted_cidrs:
    type: list
    elements: str
    description: Optional common ingress boundary for requested and existing hosts.
  api_url:
    type: str
    description: CCF HTTPS origin, required for ensure.
  profile_id:
    type: int
    description: Selected access-profile ID, required for ensure.
  profile_name:
    type: str
    description: Exact selected access-profile name, required for ensure.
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
- name: Add an allowed source
  cldr.automation.ccf_access_allowed_hosts:
    api_url: https://ccf.example.com
    profile_id: 42
    profile_name: example-profile
    token: "{{ ccf_token }}"
    hosts:
      - cidr: 192.0.2.0/24
        description: Office network
"""

RETURN = r"""
hosts:
  description: Normalized allowed-host payloads for use during profile creation.
  returned: success
  type: list
  elements: dict
"""

import ipaddress
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def main():
    module = AnsibleModule(
        argument_spec={
            "action": {"type": "str", "choices": ["validate", "ensure"], "default": "ensure"},
            "hosts": {"type": "list", "elements": "dict", "required": True, "options": {
                "cidr": {"type": "str", "required": True}, "description": {"type": "str"},
            }},
            "permitted_cidrs": {"type": "list", "elements": "str"},
            "api_url": {"type": "str"},
            "profile_id": {"type": "int"},
            "profile_name": {"type": "str"},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "token": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        },
        supports_check_mode=False,
    )
    args = module.params
    permitted = []
    if args["permitted_cidrs"] is not None:
        if not args["permitted_cidrs"]:
            module.fail_json(msg="The common ingress CIDR list must not be empty.", changed=False)
        for cidr in args["permitted_cidrs"]:
            try:
                if "/" not in cidr:
                    raise ValueError()
                network = ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                module.fail_json(msg="Common ingress sources must be valid CIDRs.", changed=False)
            if network.prefixlen == 0:
                module.fail_json(msg="Unrestricted common ingress is not permitted.", changed=False)
            permitted.append(network)

    def within_boundary(network):
        return not permitted or any(network.version == bound.version and network.subnet_of(bound)
                                    for bound in permitted)

    if args["action"] == "validate" and not args["hosts"]:
        module.fail_json(msg="Provide at least one restricted allowed host, or omit the setting.", changed=False)
    desired = []
    seen = set()
    for host in args["hosts"]:
        try:
            if "/" not in host["cidr"]:
                raise ValueError()
            network = ipaddress.ip_network(host["cidr"], strict=False)
        except ValueError:
            module.fail_json(msg="Each allowed host must be a valid restricted IPv4 CIDR.", changed=False)
        if network.version != 4 or network.prefixlen == 0:
            module.fail_json(msg="Only restricted IPv4 CIDRs are supported; unrestricted and IPv6 sources are rejected.", changed=False)
        if not within_boundary(network):
            module.fail_json(msg="Requested allowed hosts must be within the common ingress CIDRs.", changed=False)
        if network in seen:
            module.fail_json(msg="Allowed host CIDRs must be unique.", changed=False)
        seen.add(network)
        description = host["description"]
        if description is not None and (description != description.strip() or not 3 <= len(description) <= 100):
            module.fail_json(msg="Allowed host descriptions must contain 3 to 100 characters.", changed=False)
        desired.append({"ipAddress": str(network.network_address), "maskBits": network.prefixlen,
                        "description": description})
    if args["action"] == "validate":
        module.exit_json(changed=False, hosts=desired)

    try:
        url = urlsplit(args["api_url"] or "")
        valid_url = (url.scheme == "https" and url.hostname and not url.username and not url.password
                     and url.path in ("", "/") and not url.query and not url.fragment and url.port != 0)
    except ValueError:
        valid_url = False
    token, key, secret = (args[x] or "" for x in ("token", "access_key", "secret_key"))
    if (not valid_url or not args["profile_id"] or not 0 < args["profile_id"] < 2 ** 31
            or not args["profile_name"] or args["profile_name"] != args["profile_name"].strip()
            or not ((token and not key and not secret) or (key and secret and not token))):
        module.fail_json(msg="Provide a valid CCF origin, profile identity, and one authentication method.", changed=False)

    write_attempted = False

    def fail(message):
        if write_attempted:
            message += " A write may have been applied; inspect CCF before retrying."
        module.fail_json(msg=message, changed=write_attempted)

    def request(method, path, body=None):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = open_url(
                args["api_url"].rstrip("/") + path,
                data=json.dumps(body).encode() if body is not None else None,
                method=method, headers=headers, timeout=20, validate_certs=True,
                ca_path=args["ca_path"], url_username=key or None, url_password=secret or None,
                force_basic_auth=bool(key), follow_redirects="none",
                unredirected_headers=["Authorization"], use_netrc=False,
            )
            content = response.read(8 * 1024 * 1024 + 1)
            if len(content) > 8 * 1024 * 1024:
                fail("CCF returned an oversized response.")
            return json.loads(content)
        except (HTTPError, URLError, OSError, ValueError):
            fail("CCF allowed-host request failed or returned invalid JSON.")

    def inventory():
        rows, ids, networks = [], set(), set()
        total = None
        while total is None or len(rows) < total:
            data = request("GET", "/api/v1/allowedhost/list/%s?Offset=%s&Limit=100" %
                           (args["profile_id"], len(rows)))
            if (not isinstance(data, dict) or type(data.get("totalCount")) is not int
                    or not 0 <= data["totalCount"] <= 10000 or not isinstance(data.get("data"), list)
                    or (total is not None and total != data["totalCount"])):
                fail("CCF returned an invalid or inconsistent allowed-host inventory.")
            total = data["totalCount"]
            page = data["data"]
            if len(rows) + len(page) > total or (not page and len(rows) < total):
                fail("CCF returned an incomplete allowed-host inventory.")
            for row in page:
                if (not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0
                        or row["id"] in ids or row.get("accessProfileId") != args["profile_id"]
                        or row.get("accessProfileName") != args["profile_name"]
                        or not isinstance(row.get("ipAddress"), str)
                        or type(row.get("maskBits")) is not int):
                    fail("CCF returned an invalid or ambiguous allowed-host record.")
                try:
                    ip = ipaddress.ip_address(row["ipAddress"])
                    network = ipaddress.ip_network("%s/%s" % (ip, row["maskBits"]), strict=False)
                except ValueError:
                    fail("CCF returned an invalid allowed-host address or mask.")
                if network.version != 4 or network.prefixlen == 0 or network in networks:
                    fail("CCF returned an unrestricted, unsupported, or duplicate allowed host; inspect the profile.")
                if not within_boundary(network):
                    fail("An existing allowed host is outside the common ingress CIDRs; restrict it before continuing.")
                ids.add(row["id"])
                networks.add(network)
            rows.extend(page)
        return networks

    existing = inventory()
    if not existing and not desired:
        fail("The profile has no verifiable allowed hosts; provide restricted sources before reuse.")
    for item in desired:
        network = ipaddress.ip_network("%s/%s" % (item["ipAddress"], item["maskBits"]))
        if network not in existing:
            write_attempted = True
            result = request("POST", "/api/v1/allowedhost/create",
                             dict(item, accessProfileId=args["profile_id"]))
            if (not isinstance(result, dict) or result.get("isError") is not False
                    or type(result.get("status")) is not int or result["status"] != 200):
                fail("CCF did not confirm allowed-host creation.")
    if write_attempted:
        current = inventory()
        if not existing.issubset(current) or not seen.issubset(current):
            fail("CCF did not return all requested and previously existing allowed hosts.")
    module.exit_json(changed=write_attempted, hosts=desired)


if __name__ == "__main__":
    main()
