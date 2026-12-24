#!/usr/bin/env python3
import json
import os
import sys


def main():
    if len(sys.argv) != 2 or sys.argv[1] != "get":
        print("Unsupported credential helper operation", file=sys.stderr)
        return 1
    requested = sys.stdin.readline().strip()
    for scheme in ("https://", "http://"):
        if requested.startswith(scheme):
            requested = requested[len(scheme):]
    if requested.rstrip("/") != os.environ["AWC_HELM_REGISTRY_HOST"]:
        print("Credentials are unavailable for this registry", file=sys.stderr)
        return 1
    print(json.dumps({"Username": os.environ["AWC_HELM_REGISTRY_USERNAME"],
                      "Secret": os.environ["AWC_HELM_REGISTRY_PASSWORD"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
