#!/usr/bin/python
"""Reconcile standalone profile security group rules."""

DOCUMENTATION = r"""
---
module: ccf_standalone_security_groups
short_description: Ensure standalone profile security group rules exist
description:
  - Adds missing rules without deleting or changing existing rules.
  - Fails on name conflicts rather than silently accepting different rules.
  - Rejects unrestricted IPv4 or IPv6 ingress in requested or existing rules.
  - Concurrent edits are not serialized by the API.
options:
  api_url:
    type: str
    required: true
    description: HTTPS CCF API origin.
  profile_id:
    type: int
    required: true
    description: Existing standalone profile ID.
  rules:
    type: list
    elements: dict
    required: true
    description: Security group rules to ensure.
    suboptions:
      name:
        type: str
        required: true
        description: Rule name.
      protocol:
        type: str
        required: true
        choices: [TCP, UDP, ICMP, tcp, udp, icmp]
        description: Rule protocol; lowercase and uppercase values are accepted.
      remote_ip_prefix:
        type: str
        required: true
        description: Source network in CIDR notation.
      port_min:
        type: int
        aliases: [min_port]
        description: Minimum port, required for TCP and UDP.
      port_max:
        type: int
        aliases: [max_port]
        description: Maximum port, required for TCP and UDP.
      enabled:
        type: bool
        default: true
        description: Whether to reconcile this rule.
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
- name: Allow SSH from an administrative subnet
  cldr.automation.ccf_standalone_security_groups:
    api_url: https://ccf.example.com
    profile_id: 9
    token: "{{ ccf_token }}"
    rules:
      - {name: ssh-access, protocol: TCP, remote_ip_prefix: 10.0.0.0/24, port_min: 22, port_max: 22}
"""

RETURN = r"""
missing_rules:
  description: Rules absent before reconciliation.
  returned: success
  type: list
  elements: str
"""

import ipaddress
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "profile_id": {"type": "int", "required": True},
            "rules": {"type": "list", "elements": "dict", "required": True, "options": {
                "name": {"type": "str", "required": True},
                "protocol": {"type": "str", "required": True,
                             "choices": ["TCP", "UDP", "ICMP", "tcp", "udp", "icmp"]},
                "remote_ip_prefix": {"type": "str", "required": True},
                "port_min": {"type": "int", "aliases": ["min_port"]},
                "port_max": {"type": "int", "aliases": ["max_port"]},
                "enabled": {"type": "bool", "default": True},
            }},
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
        url = urlsplit(a["api_url"])
        valid_url = (url.scheme == "https" and url.hostname and not url.username and not url.password
                     and url.path in ("", "/") and not url.query and not url.fragment and url.port != 0)
    except ValueError:
        valid_url = False
    token, key, secret = (a[field] or "" for field in ("token", "access_key", "secret_key"))
    if (not valid_url or not 1 <= a["profile_id"] <= 2147483647
            or not ((token and not key and not secret) or (key and secret and not token))):
        module.fail_json(msg="Provide an HTTPS origin, a positive profile ID and one complete authentication method.")
    desired = {}
    for rule in a["rules"]:
        if not rule["enabled"]:
            continue
        name, protocol = rule["name"], rule["protocol"].upper()
        try:
            source = ipaddress.ip_network(rule["remote_ip_prefix"], strict=False)
            if "/" not in rule["remote_ip_prefix"]:
                raise ValueError
        except ValueError:
            module.fail_json(msg="Security rule source must be a valid CIDR network.")
        if source.prefixlen == 0:
            module.fail_json(msg="Unrestricted security-group ingress is not permitted.")
        network = str(source)
        lower, upper = rule["port_min"], rule["port_max"]
        if (not 3 <= len(name) <= 30 or not re.fullmatch(r"[a-zA-Z](?!.*--)[a-zA-Z0-9-]*[a-zA-Z0-9]", name)
                or name in desired or (protocol == "ICMP" and (lower is not None or upper is not None))
                or (protocol != "ICMP" and (lower is None or upper is None or not 1 <= lower <= upper <= 65535))):
            module.fail_json(msg="Provide unique valid rule names and protocol-appropriate port ranges.")
        desired[name] = (protocol, network, lower, upper)

    attempted = False

    def fail(message):
        if attempted:
            message += " Rules may have changed; inspect CCF before retrying."
        module.fail_json(msg=message, changed=attempted)

    def request(method, path, body=None):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        try:
            response = open_url(a["api_url"].rstrip("/") + path, method=method, headers=headers,
                                data=data, timeout=20, validate_certs=True, ca_path=a["ca_path"],
                                url_username=key or None, url_password=secret or None,
                                force_basic_auth=bool(key), follow_redirects="none",
                                unredirected_headers=["Authorization"], use_netrc=False)
            with response:
                status, content = response.getcode(), response.read(8 * 1024 * 1024 + 1)
        except HTTPError as error:
            fail("CCF security-group request failed (HTTP %s)." % error.code)
        except (URLError, OSError, ValueError):
            fail("CCF security-group request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid security-group response.")
        try:
            return json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid security-group data.")

    def inventory():
        result = request("GET", "/api/v1/securitygroup/list/%s" % a["profile_id"])
        if not isinstance(result, list):
            fail("CCF returned invalid security-group inventory.")
        found, ids = {}, set()
        for item in result:
            if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                    or item["id"] in ids or not isinstance(item.get("name"), str)
                    or not item["name"] or item["name"] in found):
                fail("CCF returned invalid or duplicate security-group records.")
            try:
                source = ipaddress.ip_network(item.get("remoteIpPrefix", ""), strict=False)
            except ValueError:
                fail("Cannot verify an existing security-group source.")
            if source.prefixlen == 0:
                fail("Existing security-group ingress is unrestricted; restrict it before continuing.")
            ids.add(item["id"])
            found[item["name"]] = item
        return found

    def verify(found):
        for name, (protocol, network, lower, upper) in desired.items():
            if name not in found:
                continue
            item = found[name]
            try:
                actual_network = str(ipaddress.ip_network(item.get("remoteIpPrefix", ""), strict=False))
            except ValueError:
                fail("CCF returned an invalid security-group source.")
            ports = (item.get("portMinRange"), item.get("portMaxRange"))
            if (item.get("protocol") != protocol or actual_network != network
                    or (protocol != "ICMP" and ports != (lower, upper))):
                fail("An existing security rule differs from the requested rule.")

    existing = inventory()
    verify(existing)
    missing = [name for name in desired if name not in existing]
    if missing and not module.check_mode:
        for name in missing:
            protocol, network, lower, upper = desired[name]
            body = {"name": name, "protocol": protocol, "remoteIpPrefix": network,
                    "standAloneProfileId": a["profile_id"]}
            if protocol != "ICMP":
                body.update(portMinRange=lower, portMaxRange=upper)
            attempted = True
            response = request("POST", "/api/v1/securitygroup/create", body)
            if not isinstance(response, dict) or response.get("isError") is not False:
                fail("CCF rejected or did not confirm the security rule.")
        for attempt in range(5):
            current = inventory()
            verify(current)
            if set(desired).issubset(current):
                break
            if attempt < 4:
                time.sleep(2)
        else:
            fail("CCF accepted security rules, but they could not be verified.")
    module.exit_json(changed=bool(missing), missing_rules=missing)


if __name__ == "__main__":
    main()
