#!/usr/bin/env python3
"""Stage reviewed AWS managed-CCF credentials, SSH keys and license."""

import argparse
import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

import yaml


sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("aws_ccf_bootstrap", Path(__file__).with_name("prepare-aws-ccf-bootstrap.py"))
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)
handoff = bootstrap.handoff
MAX_INPUT = 4 * 1024 * 1024


def read_source(path, private=True):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        handoff.require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_INPUT
                        and (not private or not info.st_mode & 0o077),
                        "Input must be a nonempty private regular file within the size limit")
        data = file.read(MAX_INPUT + 1)
        handoff.require(0 < len(data) <= MAX_INPUT, "Invalid input size")
        return data


def credential_data(data, expected_user, region):
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    columns = rows.fieldnames
    handoff.require(columns is not None and len(columns) == len(set(columns))
                    and {"User Name", "Access key ID", "Secret access key"} <= set(columns),
                    "Invalid IAM credentials CSV")
    all_rows = list(rows)
    handoff.require(len(all_rows) == 1 and None not in all_rows[0],
                    "IAM credentials CSV must contain exactly one row")
    row = all_rows[0]
    key, secret = row.get("Access key ID"), row.get("Secret access key")
    handoff.require(handoff.text(expected_user) and row.get("User Name") == expected_user
                    and isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9/+=]+", key)
                    and isinstance(secret, str) and re.fullmatch(r"[A-Za-z0-9/+=]+", secret),
                    "IAM credentials do not match the Terraform identity or are invalid")
    return f"AWS_ACCESS_KEY_ID={key}\nAWS_SECRET_ACCESS_KEY={secret}\nAWS_DEFAULT_REGION={region}\n".encode()


def verify_keypair(private, public):
    with tempfile.TemporaryDirectory(prefix="ccf-ssh-") as directory:
        key = Path(directory) / "key"
        fd = os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(private)
        try:
            result = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(key)],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise handoff.HandoffError("Cannot verify SSH keypair") from None
        expected = public.split()
        handoff.require(result.returncode == 0 and len(public.splitlines()) == 1 and len(expected) >= 2
                        and result.stdout.split()[:2] == expected[:2], "SSH keypair is invalid or does not match")


def open_root(path):
    resolved = Path(path)
    handoff.require(resolved.is_absolute() and resolved.resolve(strict=True) == resolved,
                    "Config directory must be an absolute path without symlinks")
    fd = os.open(resolved, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        os.close(fd)
        raise handoff.HandoffError("Config directory must be owned by the operator and private")
    return fd


def parent_fd(root, path):
    parts = path.split("/")
    fd = os.dup(root)
    try:
        for component in parts[:-1]:
            try:
                os.mkdir(component, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            handoff.require(info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                            "Config subdirectories must be operator-owned and private")
        return fd, parts[-1]
    except (OSError, handoff.HandoffError):
        os.close(fd)
        raise


def existing(parent, name, data):
    try:
        fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), dir_fd=parent)
    except FileNotFoundError:
        return False
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        handoff.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                        and not info.st_mode & 0o077 and info.st_size == len(data)
                        and file.read(MAX_INPUT + 1) == data,
                        "Existing staged file is different or not private; preserved")
    return True


def stage(config_dir, files):
    paths = list(files)
    handoff.require(len(paths) == len(set(paths))
                    and all(not a.startswith(b + "/") for a in paths for b in paths if a != b),
                    "Staged paths must be distinct and cannot contain one another")
    root = open_root(config_dir)
    handles = []
    try:
        for path, data in files.items():
            parent, name = parent_fd(root, path)
            handles.append((parent, name, data))
        present = [existing(parent, name, data) for parent, name, data in handles]
        handoff.require(present[0] or not any(present[1:-1]),
                        "Unbound existing staged files cannot be adopted automatically")
        missing = [item for item, exists in zip(handles, present) if not exists]
        for parent, name, data in missing:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=parent)
            with os.fdopen(fd, "wb") as file:
                file.write(data)
    finally:
        for parent, _, _ in handles:
            os.close(parent)
        os.close(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("environment", "environment-id", "config-dir", "iam-csv", "ssh-private-key", "ssh-public-key",
                     "license-file", "license-sha256", "verified-aws-vpc-id"):
        parser.add_argument("--" + argument, required=True)
    parser.add_argument("--confirm-aws-state-identity", action="store_true")
    parser.add_argument("--ingress-env-file", default=os.environ.get("AWC_ENV_FILE"),
                        help="Private awc.env containing optional ingress CIDRs")
    args = parser.parse_args()
    try:
        environment = bootstrap.load_private(args.environment)
        outputs = json.load(sys.stdin)
        rendered = bootstrap.render(
            environment, outputs, args.verified_aws_vpc_id, args.confirm_aws_state_identity,
            bootstrap.ingress_env.load(args.ingress_env_file)).encode()
        values = environment["ccf_bootstrap"]["env"]
        private, public = read_source(args.ssh_private_key), read_source(args.ssh_public_key, private=False)
        verify_keypair(private, public)
        license_data = read_source(args.license_file)
        handoff.require(re.fullmatch(r"[0-9a-f]{64}", args.license_sha256) is not None
                        and hashlib.sha256(license_data).hexdigest() == args.license_sha256,
                        "License digest mismatch")
        handoff.require("CCF_LICENSE_SHA256" not in values
                        or values["CCF_LICENSE_SHA256"] == args.license_sha256,
                        "License digest conflicts with bootstrap")
        credentials = credential_data(read_source(args.iam_csv),
                                      handoff.output(outputs, "iam_user_name", str),
                                      environment["prerequisites"]["region"])
        handoff.require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", args.environment_id) is not None
                        and Path(args.config_dir).name == args.environment_id,
                        "Config directory must end in the unique lowercase environment ID")
        selection = environment["prerequisites"]
        private_key = "private_subnet_names" if "private_subnet_names" in selection else "private_subnet_ids"
        selected = handoff.aws(outputs, selection)["ccf_cloud_subnets"]
        subnet = [row["awsSubnetId"] for row in selected if row["subnetType"] == "Private"][
            selection[private_key].index(environment["ccf_bootstrap"]["private_subnet"])]
        identity = (json.dumps({"version": 1, "environment_id": args.environment_id,
                                "account_id": selection["account_id"], "region": selection["region"],
                                "vpc_id": args.verified_aws_vpc_id, "subnet_id": subnet,
                                "cluster_name": values["INFRA_CLUSTER_NAME"]}, sort_keys=True) + "\n").encode()
        targets = [values["INFRA_CLOUD_CREDENTIALS_FILE"], values["INFRA_SSH_PUBLIC_KEY_PATH"],
                   values["INFRA_SSH_PRIVATE_KEY_PATH"], "license.txt", "bootstrap.env", ".ccf-environment.json"]
        handoff.require(len(set(targets)) == len(targets), "Staged paths must be distinct")
        staged = {targets[5]: identity, **dict(zip(targets[:5], (credentials, public, private, license_data, rendered)))}
        # bootstrap.env must already exist and match the reviewed rendered source.
        root = open_root(args.config_dir)
        try:
            handoff.require(existing(root, "bootstrap.env", rendered), "Reviewed bootstrap.env is missing")
            bound = existing(root, ".ccf-environment.json", identity)
            handoff.require(bound or set(os.listdir(root)) == {"bootstrap.env"},
                            "Unbound config directory must contain only the reviewed bootstrap")
        finally:
            os.close(root)
        stage(args.config_dir, staged)
    except (handoff.HandoffError, OSError, ValueError, TypeError, KeyError, UnicodeError,
            csv.Error, yaml.YAMLError) as error:
        message = str(error) if isinstance(error, (handoff.HandoffError, bootstrap.ingress_env.IngressError)) else "Cannot read, validate or stage inputs"
        print("AWS CCF input staging: " + message, file=sys.stderr)
        return 1
    print("AWS CCF inputs staged or already matched.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
