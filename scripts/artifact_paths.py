"""Create a new private artifact directory for an explicitly selected target."""
import os
from pathlib import Path
import re
import stat


def new_target_directory(root, target):
    if not isinstance(target, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", target):
        raise ValueError("target must contain 1-63 letters, digits, dots, underscores or hyphens")
    root = Path(root)
    if not root.is_absolute():
        raise ValueError("destination root must be an absolute path")
    if not stat.S_ISDIR(os.lstat(root).st_mode):
        raise ValueError("destination root must be an existing directory, not a symlink")
    directory = root / target
    os.mkdir(directory, 0o700)
    os.chmod(directory, 0o700)
    return directory
