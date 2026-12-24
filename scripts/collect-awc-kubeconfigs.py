#!/usr/bin/env python3
"""Collect identity-checked workload kubeconfigs from an AWC hub."""
import argparse
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import urlsplit

import yaml


LABEL = "hub.ecosystem.awc.cloudera.com/"
NAME = re.compile(r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$")
IDENTITY = re.compile(r"^[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?$")
LIMIT = 10 * 1024 * 1024


def kubeconfig(data):
    if not data or len(data) > LIMIT:
        raise ValueError("kubeconfig is empty or too large")
    try:
        config = yaml.safe_load(data)
    except (yaml.YAMLError, UnicodeError):
        raise ValueError("invalid kubeconfig YAML") from None
    if not isinstance(config, dict) or config.get("kind") != "Config":
        raise ValueError("invalid kubeconfig")
    current = config.get("current-context")
    contexts = config.get("contexts")
    clusters = config.get("clusters")
    if not isinstance(current, str) or not current or not isinstance(contexts, list) or not isinstance(clusters, list):
        raise ValueError("kubeconfig lacks a current context or cluster")
    matches = [item for item in contexts if isinstance(item, dict) and item.get("name") == current]
    if len(matches) != 1 or not isinstance(matches[0].get("context"), dict):
        raise ValueError("kubeconfig current context is ambiguous")
    cluster = matches[0]["context"].get("cluster")
    matches = [item for item in clusters if isinstance(item, dict) and item.get("name") == cluster]
    if len(matches) != 1 or not isinstance(matches[0].get("cluster"), dict):
        raise ValueError("kubeconfig cluster is ambiguous")
    server = matches[0]["cluster"].get("server")
    if not isinstance(server, str) or urlsplit(server).scheme != "https" or not urlsplit(server).hostname:
        raise ValueError("kubeconfig cluster server must use HTTPS")
    return server


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError(f"directory must be user-owned and private: {path}")


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(f"existing kubeconfig must be a private user-owned regular file: {path}")
        return stream.read(LIMIT + 1)


def get(hub, kind, name=None):
    command = ["kubectl", "--kubeconfig", str(hub), "-n", "ace-hub-system",
               "get", kind]
    if name:
        command.append(name)
    else:
        command.append("--chunk-size=0")
    result = subprocess.run(command + ["-o", "json"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise ValueError(f"cannot read {kind} from the AWC hub (kubectl exit {result.returncode})")
    if len(result.stdout) > LIMIT:
        raise ValueError(f"{kind} response is too large")
    try:
        return json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise ValueError(f"invalid {kind} response") from None


def collect(hub, console, root):
    parsed = urlsplit(console)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("AWC console URL must be an HTTPS origin")
    server = kubeconfig(read_private(hub))
    scope = hashlib.sha256((console.rstrip("/") + "\n" + server).encode()).hexdigest()[:24]
    inventory = get(hub, "remoteclusters")
    if (not isinstance(inventory, dict) or not isinstance(inventory.get("items"), list)
            or not isinstance(inventory.get("metadata", {}), dict)
            or inventory.get("metadata", {}).get("continue")):
        raise ValueError("incomplete RemoteCluster inventory")
    if not inventory["items"]:
        raise ValueError("no workload RemoteClusters found on the AWC hub; kubeconfigs were not collected")
    private_directory(root)
    scoped = root / scope
    private_directory(scoped)
    seen = set()
    for item in inventory["items"]:
        if not isinstance(item, dict):
            raise ValueError("invalid RemoteCluster inventory")
        metadata = item.get("metadata") or {}
        if not isinstance(metadata, dict) or not isinstance(metadata.get("labels"), dict):
            raise ValueError("RemoteCluster metadata is invalid")
        labels = metadata.get("labels") or {}
        cluster = metadata.get("name")
        deployment = labels.get(LABEL + "blueprint-deployment-id")
        service = labels.get(LABEL + "service")
        if (not isinstance(cluster, str) or len(cluster) > 220 or not NAME.fullmatch(cluster)
                or cluster in seen or labels.get(LABEL + "cluster") != cluster
                or not isinstance(deployment, str) or len(deployment) > 63 or not IDENTITY.fullmatch(deployment)
                or not isinstance(service, str) or not service or metadata.get("deletionTimestamp")):
            raise ValueError("RemoteCluster identity is invalid, duplicated or being deleted")
        seen.add(cluster)
        secret = get(hub, "secret", cluster + "-kubeconfig")
        if not isinstance(secret, dict) or not isinstance(secret.get("metadata"), dict):
            raise ValueError(f"invalid workload Secret for {cluster}")
        smeta = secret.get("metadata") or {}
        slabels = smeta.get("labels") or {}
        if not isinstance(slabels, dict) or not isinstance(secret.get("data"), dict):
            raise ValueError(f"invalid workload Secret for {cluster}")
        if (smeta.get("deletionTimestamp") or smeta.get("name") != cluster + "-kubeconfig"
                or any(slabels.get(LABEL + key) != value for key, value in (
                    ("cluster", cluster), ("kubeconfig", cluster),
                    ("blueprint-deployment-id", deployment), ("service", service)))):
            raise ValueError(f"workload Secret identity does not match RemoteCluster {cluster}")
        encoded = (secret.get("data") or {}).get("kubeconfig")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError, binascii.Error):
            raise ValueError(f"invalid kubeconfig encoding for {cluster}") from None
        kubeconfig(data)
        deployment_dir = scoped / deployment
        private_directory(deployment_dir)
        dest = deployment_dir / (cluster + ".yaml")
        try:
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            if read_private(dest) != data:
                raise ValueError(f"existing kubeconfig differs; inspect it before replacing: {dest}") from None
            print(f"Reused workload kubeconfig: {dest}")
        else:
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
            except BaseException:
                dest.unlink()
                raise
            print(f"Created workload kubeconfig: {dest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hub", type=Path, required=True)
    parser.add_argument("--console", required=True)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    if not args.root.is_absolute():
        raise ValueError("kubeconfig root must be an absolute path")
    collect(args.hub, args.console, args.root)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print(f"Cannot collect workload kubeconfigs: {error}", file=sys.stderr)
        sys.exit(1)
