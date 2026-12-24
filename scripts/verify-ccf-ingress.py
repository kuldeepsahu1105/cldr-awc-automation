#!/usr/bin/env python3
"""Read-only check of selected CCF ingress hosts and optional certificates."""

import argparse
import importlib.util
import json
from pathlib import Path
import re
import sys


sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("cluster_diagnostics", Path(__file__).with_name("diagnose-cluster.py"))
diagnostics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diagnostics)


def hostname(value):
    if not isinstance(value, str):
        raise ValueError("Invalid host")
    value = value.rstrip(".").lower()
    if len(value) > 253 or "." not in value or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in value.split(".")
    ):
        raise ValueError("Expected DNS hostnames")
    return value


def covers(pattern, host):
    if not isinstance(pattern, str):
        return False
    pattern = pattern.rstrip(".").lower()
    if pattern.startswith("*."):
        try:
            suffix = hostname(pattern[2:])
        except ValueError:
            return False
        return host.endswith("." + suffix) and host.count(".") == suffix.count(".") + 1
    try:
        return hostname(pattern) == host
    except ValueError:
        return False


def check_hosts(hosts, ingresses, certificates=None, issuer=None):
    certificates = certificates if certificates is not None else []
    results = []
    for host in hosts:
        found = False
        tls_ready = False
        for ingress in ingresses:
            metadata, body = ingress.get("metadata"), ingress.get("spec")
            if not isinstance(metadata, dict) or not isinstance(body, dict):
                raise ValueError("Invalid ingress data")
            namespace = metadata.get("namespace")
            if not isinstance(namespace, str) or not namespace or metadata.get("deletionTimestamp"):
                continue
            rules = body.get("rules", [])
            tls = body.get("tls", [])
            if not isinstance(rules, list) or not isinstance(tls, list):
                raise ValueError("Invalid ingress rules or TLS data")
            if not any(isinstance(rule, dict) and covers(rule.get("host"), host) for rule in rules):
                continue
            found = True
            if issuer is None:
                continue
            for entry in tls:
                if not isinstance(entry, dict) or not isinstance(entry.get("hosts", []), list):
                    raise ValueError("Invalid ingress TLS data")
                secret = entry.get("secretName")
                if not isinstance(secret, str) or not secret or not any(covers(pattern, host) for pattern in entry.get("hosts", [])):
                    continue
                for certificate in certificates:
                    meta, certspec, status = certificate.get("metadata"), certificate.get("spec"), certificate.get("status")
                    if not isinstance(meta, dict) or not isinstance(certspec, dict) or not isinstance(status, dict):
                        raise ValueError("Invalid certificate data")
                    reference = certspec.get("issuerRef", {})
                    names = certspec.get("dnsNames", [])
                    if not isinstance(reference, dict) or not isinstance(names, list):
                        raise ValueError("Invalid certificate issuer or DNS names")
                    if (meta.get("namespace") == namespace and not meta.get("deletionTimestamp")
                            and certspec.get("secretName") == secret
                            and reference.get("name") == issuer[0]
                            and reference.get("kind", "Issuer") == issuer[1]
                            and reference.get("group", "cert-manager.io") == "cert-manager.io"
                            and any(covers(pattern, host) for pattern in names)
                            and diagnostics.condition_health(meta, status, True) == "Ready"):
                        tls_ready = True
        results.append({"host": host, "ingress": "present" if found else "missing",
                        **({"certificate": "ready" if tls_ready else "not-ready"} if issuer else {})})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubeconfig", required=True)
    parser.add_argument("--context", required=True)
    parser.add_argument("--host", action="append", required=True, help="Expected DNS host; repeatable")
    parser.add_argument("--issuer-name", help="Require a ready cert-manager certificate from this issuer")
    parser.add_argument("--issuer-kind", choices=("Issuer", "ClusterIssuer"))
    args = parser.parse_args()
    try:
        if bool(args.issuer_name) != bool(args.issuer_kind):
            raise ValueError("Specify both issuer name and kind for certificate checks")
        hosts = [hostname(host) for host in args.host]
        if len(set(hosts)) != len(hosts):
            raise ValueError("Duplicate host")
        ingress = diagnostics.items(diagnostics.kubectl(
            args.kubeconfig, args.context, "ingresses.networking.k8s.io", "-A"))
        certs = diagnostics.items(diagnostics.kubectl(
            args.kubeconfig, args.context, "certificates.cert-manager.io", "-A")) if args.issuer_name else None
        issuer = (args.issuer_name, args.issuer_kind) if args.issuer_name else None
        rows = check_hosts(hosts, ingress, certs, issuer)
        print(json.dumps(rows, indent=2))
        return int(any(row["ingress"] != "present" or row.get("certificate", "ready") != "ready" for row in rows))
    except ValueError as error:
        print("CCF ingress verification: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
