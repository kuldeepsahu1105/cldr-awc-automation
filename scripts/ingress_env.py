"""Read explicit ingress CIDRs from a protected, literal AWC environment file."""
import importlib.util
import ipaddress
import os
from pathlib import Path
import stat


spec = importlib.util.spec_from_file_location("read_env", Path(__file__).with_name("read-env.py"))
env_reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(env_reader)


class IngressError(ValueError):
    pass


def load(path):
    if not path:
        return {}
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise IngressError("Ingress environment must be a private user-owned regular file")
        raw = source.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise IngressError("Ingress environment file is too large")
    try:
        values = env_reader.parse_env(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise IngressError("Ingress environment file contains invalid assignments") from None
    return {key: os.environ.get(key, values.get(key, "")) for key in
            ("EXTERNAL_CIDRS", "BASTION_SSH_ALLOWED_CIDRS", "INFRA_KUBERNETES_ACCESS_HOSTS")}


def cidrs(value):
    if not isinstance(value, str) or not value.strip():
        raise IngressError("Ingress CIDRs must be a nonempty comma-separated list")
    result = []
    for item in value.split(","):
        item = item.strip()
        if "/" not in item:
            raise IngressError("Ingress sources must use CIDR notation")
        try:
            network = ipaddress.ip_network(item, strict=False)
        except ValueError:
            raise IngressError("Ingress sources must be valid CIDRs") from None
        if network.prefixlen == 0:
            raise IngressError("World-open ingress is not permitted")
        result.append(str(network))
    if len(set(result)) != len(result):
        raise IngressError("Ingress CIDRs must be unique")
    return result


def selected(values, key):
    common = cidrs(values["EXTERNAL_CIDRS"]) if values.get("EXTERNAL_CIDRS") else []
    specific = cidrs(values[key]) if values.get(key) else []
    if common and specific:
        allowed = [ipaddress.ip_network(item) for item in common]
        if any(not any(source.version == network.version and source.subnet_of(network)
                       for network in allowed)
               for source in (ipaddress.ip_network(item) for item in specific)):
            raise IngressError("Specific ingress CIDRs must be within EXTERNAL_CIDRS")
    return specific or common
