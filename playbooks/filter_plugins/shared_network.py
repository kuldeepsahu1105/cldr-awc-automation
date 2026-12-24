from ipaddress import IPv4Address, IPv4Network


def ipv4_address(value):
    if not isinstance(value, str) or value.strip() != value:
        return False
    try:
        address = IPv4Address(value)
    except (ValueError, TypeError):
        return False
    return isinstance(address, IPv4Address)


def ipv4_network(value):
    if not isinstance(value, str) or value.strip() != value:
        return False
    if value == "*":
        return True
    try:
        network = IPv4Network(value, strict=False)
    except (ValueError, TypeError):
        return False
    return isinstance(network, IPv4Network)


class FilterModule:
    def filters(self):
        return {
            "shared_ipv4": ipv4_address,
            "shared_ipv4_network": ipv4_network,
        }
