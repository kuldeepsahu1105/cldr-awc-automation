#!/usr/bin/env python3
"""Summarize supplied cost records without contacting providers or inventing prices."""
import argparse
from decimal import Decimal, InvalidOperation, localcontext
import json
import re
import sys


def summarize(document):
    if not isinstance(document, dict) or document.get("schema_version") != 1 or not isinstance(document.get("entries"), list):
        raise ValueError("expected a version 1 document with an entries array")
    if len(document["entries"]) > 100000:
        raise ValueError("ledger exceeds 100000 entries")
    totals = {}
    seen = set()
    for entry in document["entries"]:
        if not isinstance(entry, dict):
            raise ValueError("each entry must be an object")
        identity, provider = entry.get("id"), entry.get("provider")
        currency, kind, amount = entry.get("currency"), entry.get("kind"), entry.get("amount")
        if (not isinstance(identity, str) or not identity.strip() or identity in seen or
                not isinstance(provider, str) or not provider.strip() or
                not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency) or
                kind not in ("actual", "estimate") or
                not isinstance(amount, (str, int)) or isinstance(amount, bool)):
            raise ValueError("each entry requires a unique id, provider, currency, kind, and decimal amount")
        seen.add(identity)
        try:
            number = Decimal(amount)
        except InvalidOperation:
            raise ValueError("invalid decimal amount") from None
        if not number.is_finite() or len(number.as_tuple().digits) > 24 or abs(number.as_tuple().exponent) > 12:
            raise ValueError("amount is non-finite or exceeds supported precision")
        key = (provider, currency, kind)
        with localcontext() as context:
            context.prec = 80
            totals[key] = totals.get(key, Decimal(0)) + number
    return [{"provider": provider, "currency": currency, "kind": kind, "amount": str(amount)}
            for (provider, currency, kind), amount in sorted(totals.items())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", help="JSON ledger path, or - for stdin")
    args = parser.parse_args()
    try:
        if args.ledger == "-":
            document = json.load(sys.stdin)
        else:
            with open(args.ledger, encoding="utf-8") as source:
                document = json.load(source)
        result = summarize(document)
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        print(f"Cost summary failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"schema_version": 1, "totals": result}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
