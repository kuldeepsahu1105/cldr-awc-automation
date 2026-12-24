#!/usr/bin/env python3
"""Inspect local deployment markers without removing or skipping anything."""
import argparse
import json
import os
from pathlib import Path
import stat
import sys


MARKERS = {
    "installer": "awc_installer",
    "experience": "awc-experience",
    "workspace": "awc_installer_workspace",
    "awc-post-config": "awc_installer_workspace/awc/config/post-config.env",
    "awc-legacy-post-config": "awc_installer_workspace/awc/post-config.env",
    "awc-environment": "awc_installer_workspace/awc/.env",
    "checkpoints": "awc_installer_workspace/state/install-checkpoints.json",
    "csk-workspace": "awc_installer_workspace/csk-cluster",
    "csk-aws": "awc_installer_workspace/csk/aws",
    "ccf-bootstrap": "awc_installer_workspace/ccf/bootstrap.env",
    "ccf-config-bootstrap": "awc_installer_workspace/ccf/config/bootstrap.env",
    "ccf-kubeconfig": "awc_installer_workspace/ccf/kubeconfig.yaml",
    "ccf-infra-started": "awc_installer_workspace/ccf/.infra-create-started",
    "ccf-kubernetes-install": "awc_installer_workspace/ccf/.kubernetes-install",
}


def present(path):
    try:
        os.lstat(path)
        return True
    except FileNotFoundError:
        return False


def inspect(home):
    path = Path(home)
    if not path.is_absolute():
        raise ValueError("home must be an absolute path")
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("home must be a real directory, not a symlink")
    markers = [name for name, relative in MARKERS.items() if present(path / relative)]
    with os.scandir(path) as entries:
        if any("csk" in entry.name.lower() for entry in entries):
            markers.append("home-csk-artifacts")
    state = path / "awc_installer_workspace/state"
    if present(state):
        with os.scandir(state) as entries:
            if any(entry.name.startswith("ccf-cluster-mode-") for entry in entries):
                markers.append("ccf-cluster-mode")
    script = path / "awc-bastion-scripts/uninstall-best-effort.sh"
    if present(script):
        script_info = os.lstat(script)
        if not stat.S_ISREG(script_info.st_mode):
            raise ValueError("uninstall script must be a regular file, not a symlink")
        uninstaller = "present"
    else:
        uninstaller = "missing"
    assessment = "installation-evidence" if markers else "no-known-markers"
    if markers and uninstaller == "missing":
        assessment = "blocked-missing-uninstaller"
    return {
        "assessment": assessment,
        "uninstaller": uninstaller,
        "markers": sorted(markers),
        "notice": "Read-only marker inspection; absence of markers does not establish that teardown may be skipped.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, help="Absolute home directory of the target host")
    args = parser.parse_args()
    try:
        result = inspect(args.home)
    except (OSError, ValueError) as error:
        print(f"Teardown inspection failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 1 if result["assessment"] == "blocked-missing-uninstaller" else 0


if __name__ == "__main__":
    sys.exit(main())
