#!/usr/bin/env python3
"""Transfer explicitly selected artifacts via SSM and an operator-owned S3 bucket."""
import argparse
import ipaddress
import json
import os
from pathlib import PurePosixPath
import re
import shlex
import subprocess
import sys
import time
import uuid

from artifact_paths import new_target_directory


def aws(region, *arguments, allow_pending=False):
    env = dict(os.environ, AWS_PAGER="", AWS_CLI_AUTO_PROMPT="off", AWS_IGNORE_CONFIGURED_ENDPOINT_URLS="true")
    try:
        result = subprocess.run(
            ["aws", "--no-cli-pager", "--region", region, "--output", "json", *arguments],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60, env=env, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("AWS CLI failed or timed out") from None
    if result.returncode:
        if allow_pending and b"InvocationDoesNotExist" in result.stderr:
            return None
        raise ValueError("AWS request failed; verify identity, permissions, region, and connectivity")
    try:
        return json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise ValueError("AWS CLI returned invalid JSON") from None


def validate(region, account, instance, bucket, prefix, files, limit):
    if not re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+", region):
        raise ValueError("invalid AWS region")
    if not re.fullmatch(r"[0-9]{12}", account) or not re.fullmatch(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})", instance):
        raise ValueError("invalid AWS account or EC2 instance ID")
    if (not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) or
            ".." in bucket or ".-" in bucket or "-." in bucket):
        raise ValueError("invalid S3 bucket")
    try:
        ipaddress.ip_address(bucket)
    except ValueError:
        pass
    else:
        raise ValueError("invalid S3 bucket")
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/_=-]{0,255}", prefix) or
            any(part in ("", ".", "..") for part in prefix.split("/"))):
        raise ValueError("invalid S3 staging prefix")
    if not 1 <= limit <= 1024 * 1024 * 1024:
        raise ValueError("invalid maximum file size")
    selections = []
    seen = set()
    for row in files:
        name, separator, path = row.partition("=")
        if (not separator or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name) or name in seen or
                not path.startswith("/") or len(path) > 1024 or
                any(ord(char) < 32 or ord(char) == 127 for char in path) or
                ".." in PurePosixPath(path).parts):
            raise ValueError("use unique NAME=/absolute/remote/path selections without parent traversal")
        seen.add(name)
        selections.append((name, path))
    if not selections or len(selections) > 20:
        raise ValueError("select between one and twenty files")
    return selections


def upload_command(path, bucket, key, account, region, limit):
    path = shlex.quote(path)
    return (
        "set -eu; { "
        f"test -f {path}; test ! -L {path}; test -s {path}; "
        f"size=$(wc -c < {path} | tr -d '[:space:]'); case \"$size\" in ''|*[!0-9]*) exit 1;; esac; "
        f"test \"$size\" -le {limit}; "
        f"AWS_IGNORE_CONFIGURED_ENDPOINT_URLS=true AWS_PAGER='' AWS_CLI_AUTO_PROMPT=off "
        f"aws --no-cli-pager --region {shlex.quote(region)} s3api put-object "
        f"--bucket {shlex.quote(bucket)} --key {shlex.quote(key)} --body {path} "
        f"--server-side-encryption AES256 --expected-bucket-owner {account} "
        "--if-none-match '*' --query VersionId --output text; } 2>/dev/null"
    )


def wait_for_command(region, instance, command_id, *, timeout=300):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = aws(region, "ssm", "get-command-invocation", "--command-id", command_id,
                     "--instance-id", instance, allow_pending=True)
        if result is None:
            time.sleep(2)
            continue
        status = result.get("Status") if isinstance(result, dict) else None
        if status == "Success":
            version = result.get("StandardOutputContent")
            if (not isinstance(version, str) or not version.strip() or version.strip() == "None" or
                    len(version.strip()) > 1024 or any(ord(char) < 32 or ord(char) == 127 for char in version.strip())):
                raise ValueError("SSM did not return a valid S3 object version")
            return version.strip()
        if status not in ("Pending", "InProgress", "Delayed"):
            raise ValueError("SSM transfer command failed or returned an unknown status")
        time.sleep(2)
    raise ValueError("SSM transfer command timed out; its remote execution may still be running")


def fetch(region, account, instance, bucket, prefix, destination, files, limit, target):
    files = validate(region, account, instance, bucket, prefix, files, limit)
    caller = aws(region, "sts", "get-caller-identity")
    if not isinstance(caller, dict) or caller.get("Account") != account:
        raise ValueError("AWS caller account does not match the explicitly requested account")
    versioning = aws(region, "s3api", "get-bucket-versioning", "--bucket", bucket,
                     "--expected-bucket-owner", account)
    if not isinstance(versioning, dict) or versioning.get("Status") != "Enabled":
        raise ValueError("the staging bucket must have S3 versioning enabled")
    target_dir = new_target_directory(destination, target)
    staging = f"{prefix}/{target}/{uuid.uuid4().hex}"
    print(f"Encrypted S3 staging prefix: s3://{bucket}/{staging}", flush=True)
    for name, path in files:
        key = f"{staging}/{name}"
        payload = {
            "DocumentName": "AWS-RunShellScript",
            "InstanceIds": [instance],
            "TimeoutSeconds": 300,
            "Parameters": {"commands": [upload_command(path, bucket, key, account, region, limit)],
                           "executionTimeout": ["300"]},
        }
        response = aws(region, "ssm", "send-command", "--cli-input-json", json.dumps(payload))
        command = response.get("Command") if isinstance(response, dict) else None
        command_id = command.get("CommandId") if isinstance(command, dict) else None
        if not isinstance(command_id, str) or not re.fullmatch(r"[0-9a-f-]{36}", command_id):
            raise ValueError("SSM did not return a valid command ID")
        version = wait_for_command(region, instance, command_id)
        head = aws(region, "s3api", "head-object", "--bucket", bucket, "--key", key,
                   "--expected-bucket-owner", account, "--version-id", version)
        if not isinstance(head, dict):
            raise ValueError("S3 returned invalid object metadata")
        length, etag, encryption = head.get("ContentLength"), head.get("ETag"), head.get("ServerSideEncryption")
        if (not isinstance(length, int) or isinstance(length, bool) or not 1 <= length <= limit or
                not isinstance(etag, str) or not re.fullmatch(r'"[A-Za-z0-9-]{1,128}"', etag) or
                encryption not in ("AES256", "aws:kms") or head.get("VersionId") != version):
            raise ValueError("staged S3 object lacks valid size, ETag, or server-side encryption")
        output = target_dir / name
        previous_umask = os.umask(0o077)
        try:
            aws(region, "s3api", "get-object", "--bucket", bucket, "--key", key,
                "--expected-bucket-owner", account, "--if-match", etag, "--version-id", version, str(output))
        finally:
            os.umask(previous_umask)
        if not output.is_file() or output.is_symlink() or output.stat().st_size != length:
            raise ValueError("downloaded artifact is missing or has an unexpected size")
        os.chmod(output, 0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", required=True)
    parser.add_argument("--account", required=True, help="Expected 12-digit caller and bucket-owner account")
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--prefix", default="awc-parcels", help="Dedicated S3 staging prefix (default: awc-parcels)")
    parser.add_argument("--destination", required=True, help="Existing absolute root directory")
    parser.add_argument("--target", required=True, help="Unique deployment/environment identifier")
    parser.add_argument("--file", action="append", default=[], metavar="NAME=/REMOTE/PATH")
    parser.add_argument("--max-bytes", type=int, default=10 * 1024 * 1024)
    parser.add_argument("--acknowledge-s3-staging", action="store_true",
                        help="Acknowledge artifacts, potentially including credentials, persist in S3")
    args = parser.parse_args()
    if not args.acknowledge_s3_staging:
        parser.error("--acknowledge-s3-staging is required")
    try:
        fetch(args.region, args.account, args.instance_id, args.bucket, args.prefix,
              args.destination, args.file, args.max_bytes, args.target)
    except (OSError, ValueError) as error:
        print(f"SSM/S3 artifact transfer failed: {error}", file=sys.stderr)
        return 1
    print(f"Fetched {len(args.file)} artifact(s) into a private directory; S3 objects were not deleted.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
