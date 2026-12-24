#!/usr/bin/env python3
"""Check Terraform show -json output for deletion, replacement, or unknown actions."""
import argparse
import json
import sys

from terraform_ingress_policy import check_change


def check(plan):
    if not isinstance(plan, dict) or plan.get("errored") is not False:
        raise ValueError("plan must be a non-errored Terraform plan")
    if plan.get("complete") is False:
        raise ValueError("incomplete Terraform plan cannot be checked")
    changes = plan.get("resource_changes")
    if not isinstance(changes, list):
        raise ValueError("plan is missing resource_changes")
    counts = {"create": 0, "update": 0, "no-op": 0, "read": 0}
    for resource in changes:
        if not isinstance(resource, dict) or resource.get("mode") not in ("managed", "data"):
            raise ValueError("plan contains an invalid resource change")
        change = resource.get("change")
        if not isinstance(change, dict) or not isinstance(change.get("actions"), list):
            raise ValueError("plan contains a change with invalid actions")
        actions = change["actions"]
        if len(actions) != 1 or actions[0] not in counts:
            raise ValueError("plan contains a deletion, replacement, or unsupported action")
        check_change(resource)
        counts[actions[0]] += 1
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan_json", help="Terraform plan JSON file, or - for stdin")
    args = parser.parse_args()
    try:
        if args.plan_json == "-":
            plan = json.load(sys.stdin)
        else:
            with open(args.plan_json, encoding="utf-8") as source:
                plan = json.load(source)
        counts = check(plan)
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        print(f"Plan check failed: {error}", file=sys.stderr)
        return 1
    print("Plan has no deletions, replacements, or world-open checked ingress: " +
          ", ".join(f"{name}={count}" for name, count in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
