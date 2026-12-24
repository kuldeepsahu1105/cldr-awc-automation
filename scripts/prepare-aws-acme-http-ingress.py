#!/usr/bin/env python3
"""Prepare private Terraform inputs for optional AWS ACME HTTP ingress."""
import argparse
import json
import os
import re
import sys

import ingress_env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ingress-env-file", default=os.environ.get("AWC_ENV_FILE"),
                        help="Private awc.env containing EXTERNAL_CIDRS")
    parser.add_argument("--security-group-id", required=True, help="Existing challenge endpoint security group")
    parser.add_argument("--destination", required=True, help="New private Terraform JSON variables file")
    parser.add_argument("--enable-http-ingress", action="store_true",
                        help="Opt in to TCP port 80 from EXTERNAL_CIDRS")
    args = parser.parse_args()
    try:
        if not args.ingress_env_file:
            raise ingress_env.IngressError("Provide --ingress-env-file or AWC_ENV_FILE")
        if not re.fullmatch(r"sg-[0-9a-f]{8}([0-9a-f]{9})?", args.security_group_id):
            raise ingress_env.IngressError("Provide a valid AWS security-group ID")
        values = ingress_env.load(args.ingress_env_file)
        common = ingress_env.cidrs(values["EXTERNAL_CIDRS"]) if values["EXTERNAL_CIDRS"] else []
        if args.enable_http_ingress and not common:
            raise ingress_env.IngressError("Enabling HTTP ingress requires EXTERNAL_CIDRS")
        result = {"security_group_id": args.security_group_id,
                  "enable_http_ingress": args.enable_http_ingress,
                  "external_cidrs": common}
        data = (json.dumps(result, indent=2) + "\n").encode()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(args.destination, flags, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(data)
    except (OSError, ValueError, TypeError) as error:
        message = str(error) if isinstance(error, ingress_env.IngressError) else "Cannot read inputs or create destination"
        print("ACME HTTP ingress: " + message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
