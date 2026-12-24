#!/usr/bin/env python3
"""Copy explicitly selected artifacts into a new private directory."""
import argparse
import os
import re
import stat
import sys

from artifact_paths import new_target_directory


def collect(destination, selections, target):
    files = []
    seen = set()
    for selection in selections:
        name, separator, source = selection.partition("=")
        if (not separator or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
                or not source or name in seen):
            raise ValueError("use unique NAME=PATH selections with simple file names")
        seen.add(name)
        files.append((name, source))
    if not files:
        raise ValueError("at least one artifact must be selected")
    destination = new_target_directory(destination, target)
    for name, source in files:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(source, flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_size == 0:
                raise ValueError("each source must be a nonempty regular file")
            output_fd = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.fchmod(output_fd, 0o600)
            with os.fdopen(output_fd, "wb") as target, os.fdopen(fd, "rb", closefd=False) as src:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    target.write(chunk)
        finally:
            os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True, help="Existing absolute root directory")
    parser.add_argument("--target", required=True, help="Unique deployment/environment identifier")
    parser.add_argument("--file", action="append", default=[], metavar="NAME=PATH", help="Repeat for each selected artifact")
    args = parser.parse_args()
    try:
        collect(args.destination, args.file, args.target)
    except (OSError, ValueError) as error:
        print(f"Artifact collection failed: {error}", file=sys.stderr)
        return 1
    print(f"Collected {len(args.file)} artifact(s) in a private directory.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
