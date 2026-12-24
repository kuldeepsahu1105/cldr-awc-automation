"""Private, target-scoped storage for one-time AWC access-key credentials."""

import fcntl
import hashlib
import ipaddress
import json
import os
import stat
from urllib.parse import urlsplit


class AwcCredentialError(Exception):
    """Credential storage error safe to show without secret values."""


def canonical_origin(value):
    try:
        if not isinstance(value, str) or any(ord(char) < 33 or ord(char) == 127 for char in value):
            raise ValueError
        url = urlsplit(value)
        if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
                or url.path not in ("", "/") or url.query or url.fragment or url.port == 0):
            raise ValueError
        host = url.hostname.rstrip(".")
        if not host:
            raise ValueError
        if ":" in host:
            host = "[" + ipaddress.IPv6Address(host).compressed + "]"
        else:
            host = host.encode("idna").decode("ascii").lower()
        port = "" if url.port in (None, 443) else ":%d" % url.port
        return "https://" + host + port
    except (ValueError, UnicodeError):
        raise AwcCredentialError("Provide a valid HTTPS AWC Console origin.") from None


class AwcCredentialStore:
    """Serialize access-key creation and persist its result under a private home."""

    def __init__(self, origin, admin_username):
        if (not isinstance(admin_username, str) or not admin_username or admin_username.strip() != admin_username
                or any(ord(char) < 32 or ord(char) == 127 for char in admin_username)):
            raise AwcCredentialError("Provide an exact, printable AWC admin identity.")
        self.identity = {"origin": canonical_origin(origin), "admin_username": admin_username}
        digest = hashlib.sha256(json.dumps(self.identity, sort_keys=True, ensure_ascii=True,
                                          separators=(",", ":")).encode("utf-8")).hexdigest()
        self.filename = digest + ".json"
        self.pending = digest + ".pending"
        self.lock_name = digest + ".lock"
        self.directory_fd = None
        self.lock_fd = None

    def __enter__(self):
        home = os.environ.get("AWC_CREDENTIAL_HOME") or os.path.expanduser("~")
        if not os.path.isabs(home) or os.path.normpath(home) == "/":
            raise AwcCredentialError("The AWC credential home must be an absolute user-owned directory.")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = None
        try:
            parent = os.open("/", flags)
            for name in os.path.normpath(home).split("/")[1:]:
                child = os.open(name, flags, dir_fd=parent)
                os.close(parent)
                parent = child
            info = os.fstat(parent)
            if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise AwcCredentialError("The AWC credential home must be user-owned and not group- or world-writable.")
            for name in (".cldr-awc-automation", "access-keys"):
                try:
                    os.mkdir(name, 0o700, dir_fd=parent)
                    os.fsync(parent)
                except FileExistsError:
                    pass
                child = os.open(name, flags, dir_fd=parent)
                info = os.fstat(child)
                if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                    os.close(child)
                    raise AwcCredentialError("AWC credential directories must be user-owned with mode 0700.")
                os.close(parent)
                parent = child
            self.directory_fd, parent = parent, None
            self.lock_fd = self._open_lock()
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX)
            return self
        except OSError:
            self._close()
            raise AwcCredentialError("Cannot safely open AWC credential storage; inspect its ownership and permissions.") from None
        except AwcCredentialError:
            self._close()
            raise
        finally:
            if parent is not None:
                os.close(parent)

    def __exit__(self, exc_type, exc, traceback):
        self._close()

    def _close(self):
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None
        if self.directory_fd is not None:
            os.close(self.directory_fd)
            self.directory_fd = None

    def _check_file(self, fd):
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise AwcCredentialError("AWC credential files must be private, user-owned regular files without hard links.")

    def _open_lock(self):
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(self.lock_name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=self.directory_fd)
        except FileExistsError:
            fd = os.open(self.lock_name, flags, dir_fd=self.directory_fd)
        else:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                os.close(fd)
                raise
        try:
            self._check_file(fd)
            return fd
        except (AwcCredentialError, OSError):
            os.close(fd)
            raise

    def _read(self, name):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.directory_fd)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            self._check_file(stream.fileno())
            data = stream.read(65537)
        if len(data) > 65536:
            raise AwcCredentialError("An AWC credential file is unexpectedly large.")
        try:
            value = json.loads(data)
        except (ValueError, UnicodeError):
            raise AwcCredentialError("An AWC credential file is invalid; inspect local state before retrying.") from None
        if not isinstance(value, dict) or value.get("identity") != self.identity:
            raise AwcCredentialError("Stored AWC credential identity does not match the selected target.")
        return value

    def _create(self, name, value):
        data = (json.dumps(value, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")
        if len(data) > 65536:
            raise AwcCredentialError("AWC returned oversized access-key credentials.")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=self.directory_fd)
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(self.directory_fd)

    def load(self):
        try:
            credentials = self._read(self.filename)
            pending = self._read(self.pending)
            if pending is not None and pending.get("state") != "creation-pending":
                raise AwcCredentialError("An AWC credential reservation is invalid; inspect local state before retrying.")
            if credentials is None:
                if pending is not None:
                    raise AwcCredentialError(
                        "A prior AWC access-key creation has an uncertain outcome; inspect AWC and local state before retrying."
                    )
                return None
            if (not isinstance(credentials.get("client_id"), str) or not credentials["client_id"]
                    or not isinstance(credentials.get("client_secret"), str) or not credentials["client_secret"]):
                raise AwcCredentialError("Saved AWC access-key credentials are invalid; inspect local state before retrying.")
            if pending is not None:
                os.unlink(self.pending, dir_fd=self.directory_fd)
                os.fsync(self.directory_fd)
            return credentials["client_id"], credentials["client_secret"]
        except OSError:
            raise AwcCredentialError("Cannot safely read AWC credential storage; inspect local state before retrying.") from None

    def reserve(self):
        try:
            self._create(self.pending, {"identity": self.identity, "state": "creation-pending"})
        except OSError:
            raise AwcCredentialError("Cannot reserve AWC credential storage; inspect local state before retrying.") from None

    def save(self, client_id, client_secret):
        try:
            self._create(self.filename, {"identity": self.identity, "client_id": client_id,
                                         "client_secret": client_secret})
            os.unlink(self.pending, dir_fd=self.directory_fd)
            os.fsync(self.directory_fd)
        except OSError:
            raise AwcCredentialError("Cannot safely save AWC credentials; inspect AWC and local state before retrying.") from None
