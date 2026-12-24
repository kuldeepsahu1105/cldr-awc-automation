#!/usr/bin/env python3
"""Summarize node or pod readiness from a Kubernetes JSON List."""
import argparse
import json
import sys


def inspect(document):
    if not isinstance(document, dict) or document.get("kind") not in ("PodList", "NodeList"):
        raise ValueError("expected a Kubernetes PodList or NodeList JSON document")
    items = document.get("items")
    metadata = document.get("metadata")
    if not isinstance(items, list) or not isinstance(metadata, dict) or metadata.get("continue"):
        raise ValueError("resource list is missing or paginated")
    results = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("invalid resource in list")
        meta = item.get("metadata")
        status = item.get("status")
        if not isinstance(meta, dict) or not isinstance(status, dict):
            raise ValueError("resource metadata or status is missing")
        name, namespace = meta.get("name"), meta.get("namespace", "")
        conditions = status.get("conditions")
        if (not isinstance(name, str) or not name or not isinstance(namespace, str)
                or not isinstance(conditions, list)
                or any(not isinstance(condition, dict) for condition in conditions)):
            raise ValueError("resource identity or readiness conditions are missing")
        readiness = [condition.get("status") for condition in conditions if condition.get("type") == "Ready"]
        if len(readiness) > 1 or any(value not in ("True", "False", "Unknown") for value in readiness):
            raise ValueError("invalid Ready conditions")
        results.append({"name": name, "namespace": namespace, "ready": readiness[0] if readiness else "Unknown"})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="Kubernetes JSON file, or - for stdin")
    args = parser.parse_args()
    try:
        if args.input == "-":
            document = json.load(sys.stdin)
        else:
            with open(args.input, encoding="utf-8") as source:
                document = json.load(source)
        results = inspect(document)
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        print(f"Diagnostics failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(results, indent=2))
    return 0 if all(item["ready"] == "True" for item in results) and results else 1


if __name__ == "__main__":
    sys.exit(main())
