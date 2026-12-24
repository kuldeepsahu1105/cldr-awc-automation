#!/usr/bin/env python3
"""Read a limited dotenv file without executing it or expanding shell values."""
import json
from pathlib import Path
import re
import shlex
import sys

def parse_env(text):
    values = {}
    for number, line in enumerate(text.splitlines(), 1):
        try:
            parts = shlex.split(line, comments=True)
        except ValueError:
            raise ValueError(f"Invalid quoting on line {number}") from None
        if not parts:
            continue
        if parts[0] == "export":
            parts = parts[1:]
        if len(parts) != 1 or "=" not in parts[0]:
            raise ValueError(f"Expected KEY=value on line {number}")
        key, value = parts[0].split("=", 1)
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise ValueError(f"Unsupported setting on line {number}")
        if key in values:
            raise ValueError(f"Duplicate setting {key} on line {number}")
        values[key] = value
    return values


def read_env(path):
    return parse_env(Path(path).read_text(encoding="utf-8"))


if __name__ == "__main__":
    try:
        print(json.dumps(read_env(sys.argv[1])))
    except (OSError, UnicodeError, ValueError, IndexError) as error:
        print(f"Cannot read CCF environment file: {error}", file=sys.stderr)
        sys.exit(1)
