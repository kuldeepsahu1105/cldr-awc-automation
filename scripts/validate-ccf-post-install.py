#!/usr/bin/env python3
"""Validate post-install check targets without contacting external services."""

import importlib.util
import ipaddress
import json
from pathlib import Path
import sys


sys.dont_write_bytecode = True


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    try:
        settings = json.load(sys.stdin)
        if not isinstance(settings, dict):
            raise ValueError("invalid post-install check settings")
        ingress = load("ccf_ingress_validator", "verify-ccf-ingress.py")
        probe = load("ccf_https_validator", "probe-https.py")
        hosts = [ingress.hostname(host) for host in settings["hosts"]]
        namespaces = [ingress.diagnostics.identity(value) for value in settings["namespaces"]]
        if len(set(hosts)) != len(hosts) or len(set(namespaces)) != len(namespaces):
            raise ValueError("duplicate host or namespace")
        for value in settings["expected_ips"]:
            ipaddress.ip_address(value)
        for value in settings["urls"]:
            probe.validate_url(value)
        return 0
    except (ValueError, KeyError, TypeError):
        print("Invalid post-install host, namespace, expected IP, or HTTPS URL.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
