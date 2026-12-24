#!/usr/bin/env python3
"""Probe selected HTTPS endpoints and optional OIDC discovery without printing bodies."""
import argparse
import json
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_url(value, *, query=False):
    try:
        parsed = urllib.parse.urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or
                parsed.password is not None or parsed.fragment or (parsed.query and not query) or
                parsed.port == 0 or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError
    except ValueError:
        raise ValueError("use HTTPS URLs without credentials, fragments, or query strings") from None
    return parsed


def probe(url, opener, *, discovery_issuer=None):
    parsed = validate_url(url)
    request = urllib.request.Request(url, method="GET" if discovery_issuer else "HEAD")
    try:
        with opener.open(request, timeout=15) as response:
            if not 200 <= response.status < 300:
                raise ValueError("unexpected HTTP status")
            if discovery_issuer:
                payload = response.read(1024 * 1024 + 1)
                if len(payload) > 1024 * 1024:
                    raise ValueError("OIDC discovery document exceeds the size limit")
                try:
                    document = json.loads(payload)
                except (ValueError, UnicodeError):
                    raise ValueError("OIDC discovery is not valid JSON") from None
                if not isinstance(document, dict) or document.get("issuer") != discovery_issuer:
                    raise ValueError("OIDC issuer differs from the requested issuer")
                endpoint = document.get("authorization_endpoint")
                if not isinstance(endpoint, str):
                    raise ValueError("OIDC authorization endpoint is missing")
                validate_url(endpoint, query=True)
            return {"host": parsed.hostname, "status": response.status,
                    "result": "discovery-valid" if discovery_issuer else "reachable"}
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        if not discovery_issuer and status in (401, 403):
            return {"host": parsed.hostname, "status": status, "result": "authentication-required"}
        raise ValueError(f"HTTPS request failed with status {status}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ValueError("HTTPS or TLS request failed") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", action="append", default=[], help="HTTPS endpoint to probe; repeatable")
    parser.add_argument("--oidc-issuer", help="Exact OIDC issuer URL to validate via discovery")
    parser.add_argument("--ca-file", help="Optional trusted CA bundle for TLS")
    args = parser.parse_args()
    if not args.url and not args.oidc_issuer:
        parser.error("supply at least one --url or --oidc-issuer")
    try:
        context = ssl.create_default_context(cafile=args.ca_file)
        opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=context))
        checks = [probe(url, opener) for url in args.url]
        if args.oidc_issuer:
            validate_url(args.oidc_issuer)
            discovery_url = args.oidc_issuer.rstrip("/") + "/.well-known/openid-configuration"
            checks.append(probe(discovery_url, opener, discovery_issuer=args.oidc_issuer))
    except (ValueError, OSError) as error:
        print(f"HTTPS probe failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(checks, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
