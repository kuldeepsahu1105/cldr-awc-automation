#!/usr/bin/env python3
"""Resolve explicit DNS hostnames and optionally require expected addresses."""
import argparse
import ipaddress
import re
import socket
import sys


def hostname(value):
    value = value.rstrip(".")
    if (len(value) > 253 or not value or
            any(not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in value.split("."))):
        raise ValueError("supply DNS hostnames, not URLs or IP addresses")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    raise ValueError("supply DNS hostnames, not URLs or IP addresses")


def resolve(host):
    results = socket.getaddrinfo(hostname(host), None, type=socket.SOCK_STREAM)
    return {str(ipaddress.ip_address(result[4][0])) for result in results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hosts", nargs="+", help="DNS hostnames to resolve")
    parser.add_argument("--expect", action="append", default=[], help="Require every host to resolve to each specified IP")
    args = parser.parse_args()
    try:
        expected = {str(ipaddress.ip_address(value)) for value in args.expect}
        failed = False
        for host in args.hosts:
            try:
                actual = resolve(host)
                if not actual or not expected.issubset(actual):
                    print(f"{hostname(host)}: missing expected addresses or no addresses", file=sys.stderr)
                    failed = True
                else:
                    print(f"{hostname(host)}: {', '.join(sorted(actual))}")
            except socket.gaierror:
                print(f"{hostname(host)}: DNS lookup failed", file=sys.stderr)
                failed = True
        return int(failed)
    except ValueError as error:
        print(f"DNS verification failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
