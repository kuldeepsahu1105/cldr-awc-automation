#!/usr/bin/env python3
"""Interactive terminal menu for the same fixed CCF and AWC operations as the UI."""

import importlib.util
from pathlib import Path
import subprocess
import sys


path = Path(__file__).with_name("operations-ui.py")
spec = importlib.util.spec_from_file_location("operations_ui", path)
operations_ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(operations_ui)


def main():
    if not sys.stdin.isatty():
        print("The operations menu requires a terminal.", file=sys.stderr)
        return 2
    operations = list(operations_ui.OPERATIONS.values())
    while True:
        print("\nCCF / AWC operations")
        for number, operation in enumerate(operations, 1):
            print(f"  {number:2}. [{operation['group']}] {operation['label']}")
        print("   0. Exit")
        choice = input("Choose an operation: ").strip()
        if choice == "0":
            return 0
        if not choice.isdigit() or not 1 <= int(choice) <= len(operations):
            print("Choose a listed operation.")
            continue
        operation = operations[int(choice) - 1]
        data = {"operation": operation["id"]}
        kind = operation["input"]
        if kind in ("env", "env-vars", "config"):
            data["config"] = input("Private configuration file: ").strip()
        if kind in ("vars", "env-vars", "method"):
            print("Enter private variables file paths, one per line; leave blank to finish.")
            data["vars"] = []
            while True:
                value = input("Variables file: ").strip()
                if not value:
                    break
                data["vars"].append(value)
                if kind in ("vars", "method"):
                    break
        if kind == "method":
            data["method"] = input("Installation method (catalog/helm): ").strip()
        if operation["modifies"]:
            data["confirmed"] = input("This can change infrastructure. Type yes to continue: ").strip().lower() == "yes"
        try:
            command, env = operations_ui.command_for(data)
            code = subprocess.call(command, cwd=operations_ui.ROOT, env=env)
            print(f"Operation finished with exit code {code}.")
        except (ValueError, OSError) as error:
            print(f"Cannot run operation: {error}", file=sys.stderr)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EOFError, KeyboardInterrupt):
        print()
        raise SystemExit(1)
