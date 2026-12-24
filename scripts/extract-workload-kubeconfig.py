#!/usr/bin/env python3
"""Extract a workload kubeconfig from an identity-matched Kubernetes Secret JSON."""
import argparse
import base64
import binascii
import json
import os
import re
import sys

from artifact_paths import new_target_directory


LABEL = "hub.ecosystem.awc.cloudera.com/"


def extract(remote, secret, cluster):
    if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,218}[a-z0-9])?", cluster):
        raise ValueError("invalid cluster name")
    if (not isinstance(remote, dict) or remote.get("kind") != "RemoteCluster" or
            not isinstance(secret, dict) or secret.get("kind") != "Secret"):
        raise ValueError("expected RemoteCluster and Secret objects")
    remote_meta = remote.get("metadata")
    secret_meta = secret.get("metadata")
    if not isinstance(remote_meta, dict) or not isinstance(secret_meta, dict):
        raise ValueError("resource metadata is missing")
    remote_labels = remote_meta.get("labels")
    secret_labels = secret_meta.get("labels")
    if not isinstance(remote_labels, dict) or not isinstance(secret_labels, dict):
        raise ValueError("resource identity labels are missing")
    if (remote_meta.get("name") != cluster or remote_meta.get("namespace") != "ace-hub-system" or
            remote_meta.get("deletionTimestamp") or
            remote_labels.get(LABEL + "cluster") != cluster or
            secret_meta.get("name") != cluster + "-kubeconfig" or
            secret_meta.get("namespace") != "ace-hub-system" or secret_meta.get("deletionTimestamp")):
        raise ValueError("cluster or Secret identity mismatch")
    expected = {"cluster": cluster, "kubeconfig": cluster}
    for key in ("blueprint-deployment-id", "service"):
        value = remote_labels.get(LABEL + key)
        if not isinstance(value, str) or not value:
            raise ValueError("RemoteCluster deployment identity is missing")
        expected[key] = value
    if any(secret_labels.get(LABEL + key) != value for key, value in expected.items()):
        raise ValueError("Secret labels do not match the RemoteCluster")
    data = secret.get("data")
    encoded = data.get("kubeconfig") if isinstance(data, dict) else None
    if not isinstance(encoded, str) or not encoded or len(encoded) > 14 * 1024 * 1024:
        raise ValueError("Secret kubeconfig is missing or too large")
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Secret kubeconfig is not valid base64") from None
    if not decoded or len(decoded) > 10 * 1024 * 1024:
        raise ValueError("Secret kubeconfig is empty or too large")
    return decoded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cluster", required=True)
    parser.add_argument("--remote-cluster", required=True, help="RemoteCluster JSON file")
    parser.add_argument("--destination", required=True, help="Existing absolute root directory")
    parser.add_argument("--target", required=True, help="Unique deployment/environment identifier")
    args = parser.parse_args()
    try:
        with open(args.remote_cluster, encoding="utf-8") as source:
            remote = json.load(source)
        secret = json.load(sys.stdin)
        data = extract(remote, secret, args.cluster)
        target = new_target_directory(args.destination, args.target)
        output = target / (args.cluster + "-kubeconfig")
        fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as target:
            os.fchmod(target.fileno(), 0o600)
            target.write(data)
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        print(f"Kubeconfig extraction failed: {error}", file=sys.stderr)
        return 1
    print("Wrote identity-matched kubeconfig to a private file.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
