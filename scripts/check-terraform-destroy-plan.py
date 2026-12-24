#!/usr/bin/env python3
"""Verify an explicit allowlist and ownership tags in an offline Terraform destroy plan."""
import argparse
import json
import sys

from terraform_ingress_policy import check_change


def check(plan, prefix, targets):
    if not isinstance(prefix, str) or not prefix.strip() or prefix != prefix.strip():
        raise ValueError("a nonempty exact prefix is required")
    if (not isinstance(targets, list) or not targets or
            any(not isinstance(target, str) or not target.strip() for target in targets) or
            len(targets) != len(set(targets))):
        raise ValueError("the target file must contain a nonempty array of unique addresses")
    if not isinstance(plan, dict) or plan.get("errored") is not False or plan.get("complete") is False:
        raise ValueError("plan must be non-errored and complete")
    changes = plan.get("resource_changes")
    if not isinstance(changes, list):
        raise ValueError("plan has no resource_changes array")
    deleted = set()
    for resource in changes:
        if not isinstance(resource, dict) or resource.get("mode") not in ("managed", "data"):
            raise ValueError("invalid resource change")
        change = resource.get("change")
        if not isinstance(change, dict) or not isinstance(change.get("actions"), list):
            raise ValueError("invalid resource action")
        actions = change["actions"]
        if resource["mode"] == "data" and actions in (["read"], ["no-op"]):
            continue
        if resource["mode"] != "managed":
            raise ValueError("unexpected data-source action")
        check_change(resource)
        if actions == ["no-op"]:
            continue
        address = resource.get("address")
        before = change.get("before")
        if (actions != ["delete"] or resource.get("deposed") or
                not isinstance(address, str) or address not in targets or address in deleted or
                not isinstance(before, dict) or not isinstance(before.get("id"), str) or
                not before["id"] or not isinstance(before.get("tags"), dict) or
                before["tags"].get("Prefix") != prefix):
            raise ValueError("unexpected, unowned, or unverifiable resource deletion")
        deleted.add(address)
    if deleted != set(targets):
        raise ValueError("planned deletions do not exactly match the target allowlist")
    return len(deleted)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", required=True, help="Exact expected Prefix tag")
    parser.add_argument("--targets", required=True, help="JSON file containing exact resource addresses")
    parser.add_argument("plan", help="Terraform plan JSON file, or - for stdin")
    args = parser.parse_args()
    try:
        with open(args.targets, encoding="utf-8") as source:
            targets = json.load(source)
        if args.plan == "-":
            plan = json.load(sys.stdin)
        else:
            with open(args.plan, encoding="utf-8") as source:
                plan = json.load(source)
        count = check(plan, args.prefix, targets)
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        print(f"Destroy plan check failed: {error}", file=sys.stderr)
        return 1
    print(f"Verified {count} tagged resource deletion(s) against the explicit allowlist.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
