#!/usr/bin/env python3
"""Inspect exact AWC project IAM roles, profiles and enabled-region EC2 consumers."""
import argparse
import json
import os
import re
import subprocess
import sys


REGION = re.compile(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+")


def aws(region, *arguments, missing_ok=False):
    env = dict(os.environ, AWS_PAGER="", AWS_CLI_AUTO_PROMPT="off",
               AWS_IGNORE_CONFIGURED_ENDPOINT_URLS="true")
    try:
        result = subprocess.run(
            ["aws", "--no-cli-pager", "--region", region, "--output", "json", *arguments],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60, env=env, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("AWS CLI invocation failed or timed out") from None
    if result.returncode:
        if missing_ok and re.search(rb"\bNoSuchEntity\b", result.stderr):
            return None
        raise ValueError("AWS read failed; verify account, region, permissions and connectivity")
    try:
        value = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise ValueError("AWS returned invalid JSON") from None
    if not isinstance(value, dict) or value.get("IsTruncated") is True or value.get("NextToken") or value.get("Marker"):
        raise ValueError("AWS response is invalid or incomplete")
    return value


def array(document, key):
    value = document.get(key) if isinstance(document, dict) else None
    if not isinstance(value, list):
        raise ValueError("AWS response is missing an expected inventory list")
    return value


def record(document, key):
    value = document.get(key) if isinstance(document, dict) else None
    if not isinstance(value, dict):
        raise ValueError("AWS response is missing expected identity metadata")
    return value


def valid_iam_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9]{8,128}", value))


def inspect(account, project, region):
    if not re.fullmatch(r"[0-9]{12}", account):
        raise ValueError("account must be a 12-digit AWS account ID")
    if not isinstance(project, str) or not re.fullmatch(r"[A-Za-z0-9+=,.@_-]+", project) or len(project) + len("-kube-control_plane-profile") > 64:
        raise ValueError("project must form valid IAM names no longer than 64 characters")
    if not REGION.fullmatch(region):
        raise ValueError("invalid AWS discovery region")
    identity = aws(region, "sts", "get-caller-identity")
    arn = identity.get("Arn")
    match = re.fullmatch(r"arn:([a-z0-9-]+):(?:iam|sts)::([0-9]{12}):[^\s]+", arn or "")
    if identity.get("Account") != account or not match or match.group(2) != account:
        raise ValueError("AWS caller identity does not match the requested account")
    partition = match.group(1)
    plans = []
    for suffix in ("kube-control_plane-profile", "kube-node-profile"):
        name = f"{project}-{suffix}"
        role_response = aws(region, "iam", "get-role", "--role-name", name, missing_ok=True)
        profile_response = aws(region, "iam", "get-instance-profile", "--instance-profile-name", name, missing_ok=True)
        role = record(role_response, "Role") if role_response is not None else None
        profile = record(profile_response, "InstanceProfile") if profile_response is not None else None
        role_arn = f"arn:{partition}:iam::{account}:role/{name}"
        profile_arn = f"arn:{partition}:iam::{account}:instance-profile/{name}"
        if role is not None and (role.get("Arn") != role_arn or not valid_iam_id(role.get("RoleId"))):
            raise ValueError("role ARN or immutable ID does not match the expected identity")
        if profile is not None and (profile.get("Arn") != profile_arn or not valid_iam_id(profile.get("InstanceProfileId"))):
            raise ValueError("profile ARN or immutable ID does not match the expected identity")
        members = array(profile, "Roles") if profile is not None else []
        if len(members) > 1 or any(not isinstance(member, dict) or member.get("Arn") != role_arn for member in members):
            raise ValueError("instance profile contains unexpected roles")
        if members and role is None:
            raise ValueError("instance profile has an unverifiable role")
        attached, inline = [], []
        if role is not None:
            associations = array(aws(region, "iam", "list-instance-profiles-for-role", "--role-name", name), "InstanceProfiles")
            associated_arns = [entry.get("Arn") for entry in associations if isinstance(entry, dict)]
            expected = [profile_arn] if members else []
            if (len(associated_arns) != len(associations) or
                    any(not isinstance(value, str) for value in associated_arns) or
                    sorted(associated_arns) != expected):
                raise ValueError("role has unexpected instance profiles")
            attached = array(aws(region, "iam", "list-attached-role-policies", "--role-name", name), "AttachedPolicies")
            inline = array(aws(region, "iam", "list-role-policies", "--role-name", name), "PolicyNames")
            if (any(not isinstance(entry, dict) or not isinstance(entry.get("PolicyArn"), str) or
                    not re.fullmatch(r"arn:[A-Za-z0-9:/+=,.@_-]+", entry["PolicyArn"]) for entry in attached) or
                    any(not isinstance(entry, str) or not re.fullmatch(r"[A-Za-z0-9+=,.@_-]{1,128}", entry) for entry in inline)):
                raise ValueError("invalid IAM policy inventory")
        plans.append({
            "name": name, "role_arn": role_arn if role else None,
            "role_id": role["RoleId"] if role else None,
            "profile_arn": profile_arn if profile else None,
            "profile_id": profile["InstanceProfileId"] if profile else None,
            "profile_contains_role": bool(members),
            "attached_policies": sorted(entry["PolicyArn"] for entry in attached),
            "inline_policies": sorted(inline), "ec2_consumers": [],
        })
    if not any(item["profile_arn"] for item in plans):
        return {"account": account, "project": project, "identities": plans, "regions_checked": [],
                "notice": "No profiles found; ownership and non-EC2 consumers were not established."}
    regions = array(aws(region, "ec2", "describe-regions"), "Regions")
    names = [entry.get("RegionName") for entry in regions if isinstance(entry, dict)]
    if (len(names) != len(regions) or not names or len(names) != len(set(names)) or
            any(not isinstance(name, str) or not REGION.fullmatch(name) for name in names)):
        raise ValueError("enabled-region inventory is incomplete or invalid")
    for name in sorted(names):
        for item in plans:
            if not item["profile_arn"]:
                continue
            inventory = aws(name, "ec2", "describe-instances", "--filters",
                            f"Name=iam-instance-profile.arn,Values={item['profile_arn']}")
            for reservation in array(inventory, "Reservations"):
                for instance in array(reservation, "Instances"):
                    if not isinstance(instance, dict) or not isinstance(instance.get("State"), dict):
                        raise ValueError("invalid EC2 instance metadata")
                    instance_id = instance.get("InstanceId")
                    state = instance["State"].get("Name")
                    profile = instance.get("IamInstanceProfile")
                    if (not isinstance(instance_id, str) or not re.fullmatch(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})", instance_id) or
                            state not in ("pending", "running", "shutting-down", "terminated", "stopping", "stopped") or
                            not isinstance(profile, dict) or profile.get("Arn") != item["profile_arn"]):
                        raise ValueError("EC2 consumer identity could not be verified")
                    if state != "terminated":
                        item["ec2_consumers"].append({"region": name, "instance_id": instance_id, "state": state})
    return {"account": account, "project": project, "identities": plans, "regions_checked": sorted(names),
            "notice": "Read-only inventory; matching names and absent EC2 consumers do not prove ownership or orphan status. Disabled regions and non-EC2 consumers were not checked."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--region", required=True, help="Region used to discover enabled AWS regions")
    args = parser.parse_args()
    try:
        result = inspect(args.account, args.project, args.region)
    except (ValueError, TypeError) as error:
        print(f"IAM inspection failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
