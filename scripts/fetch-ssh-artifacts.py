#!/usr/bin/env python3
"""Fetch explicitly selected files over SSH into a new private directory."""
import argparse
import os
from pathlib import PurePosixPath
import re
import selectors
import shlex
import subprocess
import sys
import time

from artifact_paths import new_target_directory


def selections(values):
    results = []
    names = set()
    for value in values:
        name, separator, path = value.partition("=")
        if (not separator or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or
                name in names or not path.startswith("/") or
                any(ord(char) < 32 or ord(char) == 127 for char in path) or
                ".." in PurePosixPath(path).parts):
            raise ValueError("use unique NAME=/absolute/remote/path selections without parent traversal")
        names.add(name)
        results.append((name, path))
    if not results:
        raise ValueError("select at least one remote file")
    return results


def transfer(command, destination, max_bytes, timeout):
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, close_fds=True)
    deadline = time.monotonic() + timeout
    written = 0
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise ValueError("SSH transfer timed out")
                chunk = os.read(process.stdout.fileno(), min(65536, max_bytes + 1 - written))
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise ValueError("remote file exceeds the configured size limit")
                destination.write(chunk)
        if process.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
            raise ValueError("SSH transfer failed; check connectivity, host key, permissions, and source")
        if not written:
            raise ValueError("remote file is empty")
    except subprocess.TimeoutExpired:
        raise ValueError("SSH transfer timed out") from None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()


def fetch(host, user, port, destination, files, max_bytes, timeout, target):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host):
        raise ValueError("invalid SSH host")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", user):
        raise ValueError("invalid SSH user")
    if not 1 <= port <= 65535 or not 1 <= max_bytes <= 1024 * 1024 * 1024 or not 1 <= timeout <= 900:
        raise ValueError("invalid port, size limit, or timeout")
    files = selections(files)
    target_dir = new_target_directory(destination, target)
    for name, path in files:
        quoted = shlex.quote(path)
        remote_command = f"test -f {quoted} && test ! -L {quoted} && cat -- {quoted}"
        command = ["ssh", "-T", "-p", str(port), "-o", "BatchMode=yes",
                   "-o", "StrictHostKeyChecking=yes", "-o", "ClearAllForwardings=yes",
                   "-o", "PermitLocalCommand=no", "-o", "ConnectTimeout=15",
                   f"{user}@{host}", remote_command]
        fd = os.open(target_dir / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            transfer(command, stream, max_bytes, timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="SSH host with a preverified known_hosts entry")
    parser.add_argument("--user", required=True)
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--destination", required=True, help="Existing absolute root directory")
    parser.add_argument("--target", required=True, help="Unique deployment/environment identifier")
    parser.add_argument("--file", action="append", default=[], metavar="NAME=/REMOTE/PATH")
    parser.add_argument("--max-bytes", type=int, default=10 * 1024 * 1024, help="Maximum bytes per file")
    parser.add_argument("--timeout", type=int, default=60, help="Timeout per file, in seconds")
    args = parser.parse_args()
    try:
        fetch(args.host, args.user, args.port, args.destination, args.file, args.max_bytes, args.timeout, args.target)
    except (OSError, ValueError) as error:
        print(f"SSH artifact transfer failed: {error}", file=sys.stderr)
        return 1
    print(f"Fetched {len(args.file)} artifact(s) into a private directory.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
