#!/usr/bin/env python3
"""Generate provider-neutral cost allocation tags as JSON; no resources are changed."""
import argparse
import json
import re
import sys


def make_tags(prefix, owner, environment, additions):
    tags = {"Prefix": prefix, "Owner": owner, "Environment": environment, "ManagedBy": "awc-automation"}
    for item in additions:
        key, separator, value = item.partition("=")
        if not separator or key in tags:
            raise ValueError("additional tags must be unique KEY=VALUE pairs and cannot replace identity tags")
        tags[key] = value
    for key, value in tags.items():
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/=+@-]{0,127}", key)
                or key.lower().startswith("aws:") or not value.strip()
                or value != value.strip() or len(value) > 256 or any(ord(char) < 32 for char in value)):
            raise ValueError("invalid tag key or value")
    return tags


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--tag", action="append", default=[], metavar="KEY=VALUE")
    args = parser.parse_args()
    try:
        tags = make_tags(args.prefix, args.owner, args.environment, args.tag)
    except ValueError as error:
        print(f"Tag generation failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(tags, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
