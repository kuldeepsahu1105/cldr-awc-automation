"""Check planned security-group and firewall ingress without inspecting egress."""
import ipaddress


INLINE_GROUPS = {"aws_security_group", "aws_default_security_group"}
LEGACY_RULE = "aws_security_group_rule"
INGRESS_RULE = "aws_vpc_security_group_ingress_rule"
AZURE_GROUP = "azurerm_network_security_group"
AZURE_RULE = "azurerm_network_security_rule"
GCP_FIREWALL = "google_compute_firewall"
GCP_POLICY_RULES = {
    "google_compute_firewall_policy_rule",
    "google_compute_network_firewall_policy_rule",
    "google_compute_region_network_firewall_policy_rule",
}


def has_unknown(value):
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, dict):
        return any(has_unknown(item) for item in value.values())
    if isinstance(value, list):
        return any(has_unknown(item) for item in value)
    raise ValueError("invalid Terraform unknown-value metadata")


def check_cidr(value, version):
    if not isinstance(value, str):
        raise ValueError("invalid planned ingress CIDR")
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        raise ValueError("invalid planned ingress CIDR") from None
    if version is not None and network.version != version:
        raise ValueError("planned ingress CIDR has the wrong address family")
    if network.prefixlen == 0:
        raise ValueError("world-open security-group ingress is forbidden")


def known(after, unknown, field):
    if field not in after or has_unknown(unknown.get(field)):
        raise ValueError("planned ingress " + field + " is unknown")
    return after[field]


def optional(after, unknown, field):
    if has_unknown(unknown.get(field)):
        raise ValueError("planned ingress " + field + " is unknown")
    return after.get(field)


def rule_list(after, unknown, field):
    if field not in after:
        raise ValueError("planned ingress rules are unknown")
    rules = after[field]
    if not isinstance(rules, list):
        raise ValueError("planned ingress rules are unknown")
    unknown_rules = unknown.get(field)
    if unknown_rules is None or unknown_rules is False:
        unknown_rules = [{} for _ in rules]
    if not isinstance(unknown_rules, list) or len(unknown_rules) != len(rules):
        raise ValueError("planned ingress rules are unknown")
    for rule, rule_unknown in zip(rules, unknown_rules):
        if rule_unknown is None or rule_unknown is False:
            rule_unknown = {}
        if not isinstance(rule, dict) or not isinstance(rule_unknown, dict):
            raise ValueError("planned ingress rule is unknown")
        yield rule, rule_unknown


def values(value):
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) or not item or "*" in item for item in value):
        raise ValueError("invalid planned ingress sources")
    return list(value)


def azure_rule(after, unknown):
    direction = known(after, unknown, "direction")
    if not isinstance(direction, str) or direction.lower() not in ("inbound", "outbound"):
        raise ValueError("invalid Azure security rule direction")
    if direction.lower() == "outbound":
        return
    access = known(after, unknown, "access")
    if not isinstance(access, str) or access.lower() not in ("allow", "deny"):
        raise ValueError("invalid Azure security rule access")
    if access.lower() == "deny":
        return
    prefix = optional(after, unknown, "source_address_prefix")
    prefixes = values(optional(after, unknown, "source_address_prefixes"))
    groups = values(optional(after, unknown, "source_application_security_group_ids"))
    if prefix is not None:
        if not isinstance(prefix, str) or not prefix:
            raise ValueError("invalid Azure ingress source")
        prefixes.append(prefix)
    if not prefixes and not groups:
        raise ValueError("Azure ingress source is not verifiable")
    for source in prefixes:
        # Service tags are dynamic and cannot be verified from an offline plan.
        check_cidr(source, None)


def gcp_firewall(after, unknown):
    direction = known(after, unknown, "direction")
    if direction not in ("INGRESS", "EGRESS"):
        raise ValueError("GCP firewall direction is unknown")
    if direction == "EGRESS":
        return
    allow = known(after, unknown, "allow")
    if allow is None:
        allow = []
    if not isinstance(allow, list):
        raise ValueError("GCP firewall allow rules are unknown")
    if not allow:
        return
    disabled = optional(after, unknown, "disabled")
    if disabled is None:
        disabled = False
    if type(disabled) is not bool:
        raise ValueError("GCP firewall enabled state is unknown")
    if disabled:
        return
    ranges = values(known(after, unknown, "source_ranges"))
    tags = values(known(after, unknown, "source_tags"))
    accounts = values(known(after, unknown, "source_service_accounts"))
    if not ranges and not tags and not accounts:
        raise ValueError("GCP firewall has no verifiable ingress source")
    for source in ranges:
        check_cidr(source, None)


def gcp_policy_rule(after, unknown):
    direction = known(after, unknown, "direction")
    if direction not in ("INGRESS", "EGRESS"):
        raise ValueError("GCP firewall policy direction is unknown")
    if direction == "EGRESS":
        return
    action = known(after, unknown, "action")
    if action in ("deny", "goto_next"):
        return
    if action != "allow":
        raise ValueError("GCP firewall policy action cannot be verified")
    disabled = optional(after, unknown, "disabled")
    if disabled is None:
        disabled = False
    if type(disabled) is not bool:
        raise ValueError("GCP firewall policy enabled state is unknown")
    if disabled:
        return
    matches = list(rule_list(after, unknown, "match"))
    if len(matches) != 1:
        raise ValueError("GCP firewall policy match is unknown")
    match, match_unknown = matches[0]
    ranges = values(optional(match, match_unknown, "src_ip_ranges"))
    for field in ("src_address_groups", "src_fqdns", "src_region_codes", "src_threat_intelligences"):
        if values(optional(match, match_unknown, field)):
            raise ValueError("dynamic GCP firewall policy sources cannot be verified")
    tags = optional(match, match_unknown, "src_secure_tags")
    if tags is None:
        tags = []
    if (not isinstance(tags, list) or
            any(not isinstance(tag, dict) or not isinstance(tag.get("name"), str)
                or not tag["name"] or "*" in tag["name"] for tag in tags)):
        raise ValueError("GCP firewall policy source tags are unknown")
    for field in ("src_network_scope", "src_network_context", "src_networks"):
        # These selectors depend on network inventory not present in the plan.
        if optional(match, match_unknown, field) not in (None, "", [], "UNSPECIFIED"):
            raise ValueError("dynamic GCP firewall policy network sources cannot be verified")
    if not ranges and not tags:
        raise ValueError("GCP firewall policy has no verifiable ingress source")
    for source in ranges:
        check_cidr(source, None)


def check_fields(after, unknown, fields):
    if not isinstance(after, dict) or not isinstance(unknown, dict):
        raise ValueError("planned security-group ingress is not verifiable")
    for field, version, multiple in fields:
        if field not in after or has_unknown(unknown.get(field)):
            raise ValueError("planned security-group ingress CIDR is unknown")
        value = after[field]
        if value is None:
            continue
        if multiple:
            if not isinstance(value, list):
                raise ValueError("invalid planned security-group ingress CIDRs")
            for cidr in value:
                check_cidr(cidr, version)
        else:
            check_cidr(value, version)


def check_aws_prefix_lists(after, unknown, field, multiple):
    value = known(after, unknown, field)
    if multiple:
        if value is not None and not isinstance(value, list):
            raise ValueError("invalid AWS ingress prefix lists")
        if value:
            raise ValueError("AWS ingress prefix lists cannot be verified offline")
    elif value is not None:
        if not isinstance(value, str):
            raise ValueError("invalid AWS ingress prefix list")
        if value:
            raise ValueError("AWS ingress prefix lists cannot be verified offline")


def check_change(resource):
    if resource["mode"] != "managed":
        return
    kind = resource.get("type")
    if not isinstance(kind, str) or not kind:
        raise ValueError("managed resource type is missing")
    if kind not in INLINE_GROUPS | {LEGACY_RULE, INGRESS_RULE, AZURE_GROUP, AZURE_RULE, GCP_FIREWALL} | GCP_POLICY_RULES:
        return
    change = resource["change"]
    if change["actions"] == ["delete"]:
        return
    after = change.get("after")
    unknown = change.get("after_unknown")
    if not isinstance(after, dict) or not isinstance(unknown, dict):
        raise ValueError("planned security-group ingress is not verifiable")
    if kind == AZURE_GROUP:
        for rule, rule_unknown in rule_list(after, unknown, "security_rule"):
            azure_rule(rule, rule_unknown)
        return
    if kind == AZURE_RULE:
        azure_rule(after, unknown)
        return
    if kind == GCP_FIREWALL:
        gcp_firewall(after, unknown)
        return
    if kind in GCP_POLICY_RULES:
        gcp_policy_rule(after, unknown)
        return
    list_fields = (("cidr_blocks", 4, True), ("ipv6_cidr_blocks", 6, True))
    if kind == LEGACY_RULE:
        if "type" not in after or has_unknown(unknown.get("type")):
            raise ValueError("planned security-group rule direction is unknown")
        if after["type"] == "egress":
            return
        if after["type"] != "ingress":
            raise ValueError("invalid security-group rule direction")
        check_fields(after, unknown, list_fields)
        check_aws_prefix_lists(after, unknown, "prefix_list_ids", True)
    elif kind == INGRESS_RULE:
        check_fields(after, unknown, (("cidr_ipv4", 4, False), ("cidr_ipv6", 6, False)))
        check_aws_prefix_lists(after, unknown, "prefix_list_id", False)
    else:
        for rule, rule_unknown in rule_list(after, unknown, "ingress"):
            check_fields(rule, rule_unknown, list_fields)
            check_aws_prefix_lists(rule, rule_unknown, "prefix_list_ids", True)
