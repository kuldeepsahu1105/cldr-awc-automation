#!/usr/bin/python
"""Inspect local listeners without asserting network isolation."""

DOCUMENTATION = r"""
---
module: shared_network_exposure
short_description: Inspect shared-service listeners and fail closed on isolation
description:
  - Inspects Linux TCP and UDP listeners for selected ports.
  - Listener addresses do not establish firewall rules, routes, container forwarding,
    load balancers, or whether access is limited to Cloudera.
  - Isolation enforcement therefore always fails until an independently verifiable
    boundary is available.
options:
  action:
    type: str
    choices: [inspect, enforce]
    default: inspect
    description: Return diagnostic listeners or fail closed on unverifiable isolation.
  ports:
    type: list
    elements: int
    required: true
    description: Local TCP and UDP ports to inspect.
"""

EXAMPLES = r"""
- name: Inspect identity service listeners
  cldr.automation.shared_network_exposure:
    action: inspect
    ports: [389, 443, 636]
"""

RETURN = r"""
listeners:
  description: Matching local listeners; this is not a network-isolation assertion.
  returned: success
  type: list
  elements: dict
isolation_verified:
  description: Always false because listener inspection cannot prove access boundaries.
  returned: always
  type: bool
"""

import ipaddress

from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(
        argument_spec={
            "action": {"type": "str", "choices": ["inspect", "enforce"], "default": "inspect"},
            "ports": {"type": "list", "elements": "int", "required": True},
        },
        supports_check_mode=True,
    )
    ports = module.params["ports"]
    if not ports or any(not 1 <= port <= 65535 for port in ports):
        module.fail_json(msg="Provide one or more valid TCP or UDP port numbers.", isolation_verified=False)
    if module.params["action"] == "enforce":
        module.fail_json(
            msg="Cannot independently verify or enforce Cloudera-only network isolation from local listeners.",
            isolation_verified=False, changed=False,
        )

    binary = module.get_bin_path("ss", required=True)
    rc, stdout, _ = module.run_command([binary, "-H", "-l", "-n", "-t", "-u"],
                                       environ_update={"LC_ALL": "C"})
    if rc:
        module.fail_json(msg="Could not inspect local TCP and UDP listeners.", isolation_verified=False)
    listeners = []
    for line in stdout.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[0] not in ("tcp", "udp") or ":" not in fields[4]:
            module.fail_json(msg="The listener inventory has an unrecognized format.", isolation_verified=False)
        address, raw_port = fields[4].rsplit(":", 1)
        if not raw_port.isdigit() or not 1 <= int(raw_port) <= 65535:
            module.fail_json(msg="The listener inventory contains an invalid port.", isolation_verified=False)
        address = address.strip("[]")
        if address != "*":
            try:
                ipaddress.ip_address(address.split("%", 1)[0])
            except ValueError:
                module.fail_json(msg="The listener inventory contains an invalid address.", isolation_verified=False)
        if int(raw_port) in ports:
            listeners.append({"protocol": fields[0], "address": address, "port": int(raw_port)})
    listeners.sort(key=lambda item: (item["port"], item["protocol"], item["address"]))
    module.exit_json(changed=False, listeners=listeners, isolation_verified=False,
                     msg="Listener inspection does not establish a Cloudera-only network boundary.")


if __name__ == "__main__":
    main()
