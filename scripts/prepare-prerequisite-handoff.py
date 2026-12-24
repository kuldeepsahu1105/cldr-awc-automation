#!/usr/bin/env python3
"""Combine a shared environment and selected Terraform outputs for AWC."""

import argparse
import hashlib
import ipaddress
import json
import os
import re
import sys

import yaml
import ingress_env


# Root variables verified against the deployer revisions listed in the guide.
TF_VARIABLES = {
    "aws": set("""prefix aws_region owner tags vpc_name create_vpc existing_vpc_id vpc_cidr
        private_subnet_name private_subnets enable_private_subnet_internal_elb_tag private_route_table_name
        create_public_subnet public_subnet_name public_subnets enable_public_subnet_elb_tag
        public_route_table_name nat_gateway_name security_group_intra_name create_bastion
        bastion_instance_type bastion_use_eip bastion_image_name bastion_apt_archive_mirrors
        bastion_apt_security_mirrors bastion_image_owner bastion_ssh_private_key_file
        bastion_ssh_allowed_cidrs bastion_include_current_ip
        bastion_operator_public_ip bastion_enable_ssm bastion_ssm_only bastion_require_imdsv2
        bastion_imds_hop_limit bastion_install_ccf_dns_scripts bastion_ccf_dns_install_user
        write_csk_prereqs_json write_cost_report cost_use_dynamic_pricing cost_pricing_region
        cost_assumed_nat_data_gb_month cost_assumed_efs_storage_gb cost_assumed_s3_storage_gb
        cost_bastion_hourly_usd create_s3_bucket s3_bucket_name s3_bucket_advanced_features
        prereqs_force_destroy create_iam_user create_iam_policies iam_additional_name_patterns
        enable_hosted_ccf_registration hosted_ccf_url hosted_ccf_domain hosted_ccf_robot_access_key
        hosted_ccf_robot_secret_key hosted_ccf_credential_name hosted_ccf_aws_account_id
        hosted_ccf_aws_region hosted_ccf_aws_access_key_id hosted_ccf_aws_secret_access_key
        hosted_ccf_transport_mode hosted_ccf_transport_command create_efs parent_hosted_zone
        create_public_hosted_zone create_parent_ns_delegation parent_hosted_zone_role_arn
        create_acm_certificate create_private_hosted_zone existing_public_hosted_zone_id
        existing_private_hosted_zone_id""".split()),
    "azure": set("""prefix location owner tags azure_authentication_mode azure_subscription_id azure_tenant_id
        azure_client_id azure_client_secret create_resource_group resource_group_name create_vnet vnet_name
        existing_vnet_name existing_vnet_resource_group_name vnet_address_space private_subnets public_subnets
        enable_nat_gateway nat_gateway_idle_timeout_minutes manage_subnet_nsg_associations
        retain_public_nsg_associations public_ingress_cidrs private_inbound_rules create_azure_bastion
        azure_bastion_subnet_cidr create_admin_vm bootstrap_admin_vm install_admin_vm_dns_toolkit
        admin_vm_subnet_key admin_vm_size admin_username admin_ssh_public_key admin_vm_public_ip
        bastion_enable_http bastion_http01_enabled admin_source_cidrs create_storage_account storage_account_name
        create_blob_container blob_container_name create_file_share file_share_quota_gb file_share_name
        create_nfs_file_share nfs_storage_account_name nfs_file_share_name nfs_file_share_quota_gb
        nfs_private_endpoint_subnet_key nfs_private_dns_zone_id storage_allowed_subnet_keys base_dns_domain
        create_private_dns_zones private_dns_zone_names create_public_dns_zone public_dns_zone_name
        dns_public_zone_resource_ids dns_private_zone_resource_ids create_parent_dns_delegation
        parent_dns_provider route53_region route53_access_key_id route53_secret_access_key route53_session_token
        parent_dns_zone_name parent_dns_resource_group_name delegation_record_name create_workload_identity
        workload_identity_display_name workload_identity_additional_owner_object_ids workload_identity_role_names
        workload_identity_scope create_workload_identity_secret workload_identity_secret_end_date_relative
        workload_identity_graph_propagation_delay workload_identity_secret_display_name
        write_local_azure_credentials enable_hosted_ccf_registration hosted_ccf_mode ccf_base_url ccf_domain
        ccf_robot_access_key ccf_robot_secret_key ccf_cloud_credential_name ccf_registration_path
        ccf_registration_method ccf_registration_headers_json ccf_registration_payload_json
        write_csk_prereqs_json write_cost_report artifact_directory""".split()),
    "gcp": set("""project_id create_project project_name billing_account organization_id folder_id region prefix
        labels impersonate_service_account enable_required_apis create_vpc existing_network network_project_id
        routing_mode subnets enable_cloud_nat nat_min_ports_per_vm enable_admin_ingress admin_source_cidrs
        enable_targeted_ingress targeted_ingress_source_cidrs targeted_ingress_target_tags admin_ports
        enable_internal_ingress enable_iap_ssh enable_bastion
        enable_bastion_bootstrap bastion_subnet_key bastion_machine_type bastion_zone bastion_assign_public_ip
        enable_os_login bastion_ssh_username
        bastion_ssh_private_key_file bastion_ssh_users create_service_account
        service_account_id existing_service_account_email service_account_project_roles create_service_account_key
        workload_identity_principals enable_storage storage_bucket_name storage_force_destroy storage_retention_days
        enable_filestore filestore_location filestore_tier filestore_connect_mode filestore_capacity_gb
        filestore_allowed_cidrs enable_ccf_public_dns enable_ccf_private_dns ccf_dns_base_domain dns_base_domain
        create_parent_dns_delegation parent_dns_provider parent_dns_zone_name route53_parent_zone_domain
        parent_dns_managed_zone parent_dns_project_id confirm_no_existing_parent_ns_or_ds route53_region
        route53_access_key_id route53_secret_access_key route53_session_token dns_zones write_artifacts
        artifacts_directory write_local_credential_bundle credential_bundle_filename enable_hosted_ccf_registration
        ccf_registration_mode ccf_base_url ccf_domain ccf_organization ccf_robot_access_key ccf_robot_secret_key
        ccf_cloud_credential_name ccf_gcp_service_account_key_json ccf_gcp_workload_identity ccf_transport_script
        ccf_api_path ccf_payload_template_path""".split()),
}


class HandoffError(ValueError):
    pass


class EnvironmentLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise HandoffError("Environment mapping keys must be unique strings")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def require(condition, message):
    if not condition:
        raise HandoffError(message)


def text(value):
    return isinstance(value, str) and bool(value) and value == value.strip() and "\n" not in value and "\r" not in value


def output(outputs, name, kind):
    entry = outputs.get(name)
    require(isinstance(entry, dict) and type(entry.get("value")) is kind, "Missing or invalid Terraform output: " + name)
    return entry["value"]


def selected(mapping, keys):
    require(isinstance(mapping, dict) and isinstance(keys, list) and bool(keys)
            and all(text(k) for k in keys) and len(set(keys)) == len(keys)
            and all(k in mapping for k in keys), "Invalid or missing subnet selection")
    return [mapping[k] for k in keys]


def settings(selection):
    require(isinstance(selection, dict), "Selection must be an object")
    provider = selection.get("provider")
    require(provider in ("aws", "azure", "gcp"), "Unsupported provider")
    common = {"provider", "region", "az_count", "ip_mode"}
    fields = {
        "aws": {"account_id", "private_only"},
        "azure": {"subscription_id", "tenant_id", "resource_group", "vnet_name", "subnet_keys",
                  "azure_client_id", "azure_client_secret"},
        "gcp": {"project_id", "network_name", "subnet_keys"},
    }
    if provider == "aws":
        names = {"private_subnet_names", "public_subnet_names"}
        ids = {"private_subnet_ids", "public_subnet_ids"}
        require((names <= set(selection)) != (ids <= set(selection)), "Select AWS subnets by names or IDs")
        allowed = common | fields[provider] | (names if names <= set(selection) else ids)
        require(allowed <= set(selection) and set(selection) <= allowed | {"vpc_id"},
                "Selection fields are missing or unsupported")
        require(text(selection["account_id"]) and re.fullmatch(r"\d{12}", selection["account_id"])
                and type(selection["private_only"]) is bool, "Invalid AWS identity or private_only")
        selected_keys = names if names <= set(selection) else ids
        private_key = "private_subnet_names" if selected_keys == names else "private_subnet_ids"
        public_key = "public_subnet_names" if selected_keys == names else "public_subnet_ids"
        private, public = selection[private_key], selection[public_key]
        require(isinstance(private, list) and isinstance(public, list) and (private or public)
                and all(text(x) for x in private + public)
                and len(set(private + public)) == len(private) + len(public)
                and not (selection["private_only"] and public), "Inconsistent AWS subnet selection")
        if selected_keys == ids:
            require(all(re.fullmatch(r"subnet-[A-Za-z0-9]+", x) for x in private + public),
                    "Invalid AWS subnet IDs")
        if "vpc_id" in selection:
            require(text(selection["vpc_id"]) and re.fullmatch(r"vpc-[A-Za-z0-9]+", selection["vpc_id"]),
                    "Invalid AWS VPC ID")
        else:
            require(names <= set(selection), "AWS ID selection requires an expected VPC ID")
    else:
        require(set(selection) == common | fields[provider], "Selection fields are missing or unsupported")
    require(text(selection["region"]) and type(selection["az_count"]) is int and selection["az_count"] > 0
            and selection["ip_mode"] in ("Ipv4", "DualStack"), "Invalid region, AZ count or IP mode")
    return provider


def aws(outputs, s):
    vpc = output(outputs, "vpc_id", str)
    require(text(vpc) and re.fullmatch(r"vpc-[A-Za-z0-9]+", vpc)
            and ("vpc_id" not in s or vpc == s["vpc_id"]),
            "AWS VPC does not match the selection")
    result = []
    by_name = "private_subnet_names" in s
    for kind in ("private", "public"):
        entries = output(outputs, kind + "_subnets", list)
        require(all(isinstance(e, dict) and text(e.get("id"))
                    and re.fullmatch(r"subnet-[A-Za-z0-9]+", e["id"])
                    and (not by_name or text(e.get("name"))) for e in entries), "Invalid AWS subnet outputs")
        ids = [e["id"] for e in entries]
        wanted = s[kind + ("_subnet_names" if by_name else "_subnet_ids")]
        require(isinstance(wanted, list) and all(text(x) for x in wanted)
                and len(set(wanted)) == len(wanted) and len(set(ids)) == len(ids), "Invalid AWS subnet selection")
        index = {e["name"] if by_name else e["id"]: e["id"] for e in entries}
        require(len(index) == len(entries) and set(wanted) <= set(index), "Invalid or ambiguous AWS subnet selection")
        result.extend({"awsSubnetId": index[x], "subnetType": kind.title()} for x in wanted)
    require(result and len({x["awsSubnetId"] for x in result}) == len(result)
            and not (s["private_only"] and any(x["subnetType"] == "Public" for x in result)),
            "Inconsistent AWS subnet selection")
    return {"ccf_cloud_provider": "aws", "ccf_cloud_aws_region": s["region"],
            "ccf_cloud_vpc_id": vpc, "ccf_cloud_vpc_mode": "Import",
            "ccf_cloud_private_only": s["private_only"], "ccf_cloud_subnets": result,
            "ccf_cloud_ip_mode": s["ip_mode"], "ccf_cloud_az_count": s["az_count"]}


def azure_id(value, subnet=False):
    pattern = (r"/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/Microsoft\.Network/"
               r"virtualNetworks/([^/]+)" + (r"/subnets/([^/]+)" if subnet else ""))
    require(text(value), "Invalid Azure resource ID")
    match = re.fullmatch(pattern, value, re.IGNORECASE)
    require(match is not None, "Invalid Azure resource ID")
    return match.groups()


def azure(outputs, s):
    for field in ("subscription_id", "tenant_id", "resource_group", "vnet_name"):
        require(text(s[field]) and "/" not in s[field], "Invalid Azure selection identity")
    require(output(outputs, "azure_subscription_id", str).lower() == s["subscription_id"].lower()
            and output(outputs, "azure_tenant_id", str).lower() == s["tenant_id"].lower()
            and output(outputs, "resource_group_name", str).lower() == s["resource_group"].lower(),
            "Azure subscription, tenant or resource group mismatch")
    expected = (s["subscription_id"], s["resource_group"], s["vnet_name"])
    network = azure_id(output(outputs, "vnet_id", str))
    require(tuple(x.lower() for x in network) == tuple(x.lower() for x in expected), "Azure VNet mismatch")
    private = output(outputs, "private_subnet_ids", dict)
    public = output(outputs, "public_subnet_ids", dict)
    require(not set(private) & set(public), "Ambiguous Azure subnet keys")
    ids = selected({**private, **public}, s["subnet_keys"])
    parsed = [azure_id(item, True) for item in ids]
    require(all(tuple(x.lower() for x in item[:3]) == tuple(x.lower() for x in network) for item in parsed),
            "Azure subnet belongs to a different VNet")
    names = [item[3] for item in parsed]
    require(len({x.lower() for x in names}) == len(names), "Duplicate Azure subnet names")
    require(text(s["azure_client_id"]) and text(s["azure_client_secret"]), "Azure client credentials are required")
    return {"ccf_cloud_provider": "azure", "ccf_cloud_provider_config": {
        "azureSubscriptionId": s["subscription_id"], "azureTenantId": s["tenant_id"],
        "azureClientId": s["azure_client_id"], "azureClientSecret": s["azure_client_secret"],
        "azureLocation": s["region"], "azCount": s["az_count"], "ipMode": s["ip_mode"],
        "vnetMode": "Import", "existingVirtualNetworkResourceGroupName": network[1],
        "existingVirtualNetworkName": network[2], "subnets": [{"subnetName": name} for name in names]}}


def gcp_link(value, kind):
    suffix = (r"global/networks/([^/]+)" if kind == "network"
              else r"regions/([^/]+)/subnetworks/([^/]+)")
    require(text(value), "Invalid GCP resource link")
    match = re.fullmatch(r"(?:https://www\.googleapis\.com/compute/v1/)?projects/([^/]+)/" + suffix, value)
    require(match is not None, "Invalid GCP resource link")
    return match.groups()


def gcp(outputs, s):
    require(text(s["project_id"]) and text(s["network_name"]) and "/" not in s["project_id"]
            and "/" not in s["network_name"], "Invalid GCP selection identity")
    require(output(outputs, "project_id", str) == s["project_id"], "GCP project mismatch")
    network = gcp_link(output(outputs, "network_self_link", str), "network")
    require(network == (s["project_id"], s["network_name"]),
            "GCP network mismatch or unsupported shared VPC host project")
    links = selected(output(outputs, "subnet_self_links", dict), s["subnet_keys"])
    subnets = [gcp_link(link, "subnet") for link in links]
    require(all(x[0] == s["project_id"] and x[1] == s["region"] for x in subnets),
            "GCP subnet project or region mismatch")
    names = [x[2] for x in subnets]
    require(len(set(names)) == len(names), "Duplicate GCP subnet names")
    return {"ccf_cloud_provider": "gcp", "ccf_cloud_provider_config": {
        "region": s["region"], "azCount": s["az_count"], "ipMode": s["ip_mode"],
        "importProject": True, "importedGcpProjectId": s["project_id"], "vpcMode": "Import",
        "importedVpcName": network[1], "subnets": names}}


def bind(values, name, value):
    require(name not in values or type(values[name]) is type(value) and values[name] == value,
            "Variable conflicts with shared selection: " + name)
    values[name] = value


def ingress_terraform_variables(variables, provider, ingress):
    values = dict(variables)
    if provider == "aws":
        cidrs = ingress_env.selected(ingress, "BASTION_SSH_ALLOWED_CIDRS")
    else:
        cidrs = []
    if cidrs:
        if "bastion_ssh_allowed_cidrs" in values:
            require(values["bastion_ssh_allowed_cidrs"] == cidrs,
                    "AWS bastion CIDRs conflict with the environment file")
        values["bastion_ssh_allowed_cidrs"] = cidrs
    return values


def contains_template(value):
    if isinstance(value, str):
        return "{{" in value or "{%" in value
    if isinstance(value, dict):
        return any(contains_template(k) or contains_template(v) for k, v in value.items())
    if isinstance(value, list):
        return any(contains_template(v) for v in value)
    return False


def terraform_variables(selection, provider, variables):
    require(isinstance(variables, dict) and set(variables) <= TF_VARIABLES[provider],
            "Unknown Terraform variable or invalid terraform mapping")
    require(not contains_template(variables), "Terraform variables cannot contain Ansible templates")
    values = dict(variables)
    require(text(values.get("prefix")) and "{{" not in values["prefix"],
            "Terraform prefix must be a literal nonempty string")
    bind(values, "enable_hosted_ccf_registration", False)
    if provider == "aws":
        bind(values, "aws_region", selection["region"])
        require(values.get("create_bastion", False) is False,
                "The supported AWS deployer exposes bastion HTTP ingress; bastion creation is blocked")
        bind(values, "create_bastion", False)
        cidrs = values.get("bastion_ssh_allowed_cidrs", [])
        require(isinstance(cidrs, list), "Invalid AWS bastion ingress CIDR list")
        for cidr in cidrs:
            require(isinstance(cidr, str), "Invalid AWS bastion ingress CIDR")
            try:
                network = ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                raise HandoffError("Invalid AWS bastion ingress CIDR") from None
            require(network.prefixlen > 0, "Unrestricted AWS bastion ingress is prohibited")
        operator_ip = values.get("bastion_operator_public_ip", "")
        require(isinstance(operator_ip, str), "Invalid AWS bastion operator address")
        if operator_ip:
            try:
                network = ipaddress.ip_network(operator_ip, strict=False)
            except ValueError:
                raise HandoffError("Invalid AWS bastion operator address") from None
            require(network.prefixlen > 0, "Unrestricted AWS bastion ingress is prohibited")
        require(type(values.get("create_vpc")) is bool, "Set Terraform create_vpc explicitly")
        if values["create_vpc"]:
            require("vpc_id" not in selection, "A new AWS VPC cannot have a preselected ID")
            bind(values, "existing_vpc_id", "")
        else:
            require("vpc_id" in selection, "AWS VPC reuse requires an expected VPC ID")
            bind(values, "existing_vpc_id", selection["vpc_id"])
        if "private_subnet_names" in selection:
            for kind in ("private", "public"):
                wanted = selection[kind + "_subnet_names"]
                require(isinstance(wanted, list) and all(text(x) for x in wanted)
                        and len(set(wanted)) == len(wanted), "Invalid AWS subnet names")
                configured = values.get(kind + "_subnets", [])
                require(isinstance(configured, list), "Invalid AWS subnet definitions")
                if configured:
                    require(all(isinstance(x, dict) and text(x.get("name")) for x in configured),
                            "AWS subnet definitions need explicit names")
                    names = [x["name"] for x in configured]
                else:
                    base = values.get(kind + "_subnet_name", "") or values["prefix"] + "-csk-" + kind
                    require(text(base), "Invalid AWS default subnet name")
                    names = [base + "-01"]
                require(len(set(names)) == len(names) and set(wanted) <= set(names),
                        "AWS selected subnet names conflict with Terraform definitions")
                if kind == "public" and wanted:
                    require(values.get("create_public_subnet", False) is True,
                            "Selected public subnets require create_public_subnet")
    elif provider == "azure":
        for key in ("subscription_id", "tenant_id", "resource_group", "vnet_name"):
            require(text(selection[key]) and "/" not in selection[key], "Invalid Azure selection identity")
        for key, value in (("location", selection["region"]), ("azure_subscription_id", selection["subscription_id"]),
                           ("azure_tenant_id", selection["tenant_id"]), ("resource_group_name", selection["resource_group"])):
            bind(values, key, value)
        require(type(values.get("create_vnet")) is bool, "Set Terraform create_vnet explicitly")
        if values["create_vnet"]:
            bind(values, "vnet_name", selection["vnet_name"])
            bind(values, "existing_vnet_name", "")
            bind(values, "existing_vnet_resource_group_name", "")
        else:
            bind(values, "existing_vnet_name", selection["vnet_name"])
            bind(values, "existing_vnet_resource_group_name", selection["resource_group"])
        private, public = values.get("private_subnets"), values.get("public_subnets")
        require(isinstance(private, dict) and isinstance(public, dict) and not set(private) & set(public),
                "Provide unambiguous Azure subnet maps")
        subnets = selected({**private, **public}, selection["subnet_keys"])
        for subnet in subnets:
            require(isinstance(subnet, dict), "Invalid Azure subnet definition")
            if subnet.get("existing_id"):
                identity = azure_id(subnet["existing_id"], True)
                expected = (selection["subscription_id"], selection["resource_group"], selection["vnet_name"])
                require(tuple(x.lower() for x in identity[:3]) == tuple(x.lower() for x in expected),
                        "Azure selected subnet belongs to a different VNet")
    else:
        require(text(selection["project_id"]) and text(selection["network_name"])
                and "/" not in selection["project_id"] and "/" not in selection["network_name"],
                "Invalid GCP selection identity")
        bind(values, "region", selection["region"])
        bind(values, "project_id", selection["project_id"])
        require(type(values.get("create_vpc")) is bool, "Set Terraform create_vpc explicitly")
        if values["create_vpc"]:
            require(selection["network_name"] == values["prefix"] + "-vpc", "GCP network name conflicts with prefix")
            bind(values, "existing_network", None)
        else:
            bind(values, "existing_network", selection["network_name"])
        require(values.get("network_project_id") in (None, selection["project_id"]),
                "GCP shared VPC host projects are unsupported")
        subnets = selected(values.get("subnets"), selection["subnet_keys"])
        require(all(isinstance(x, dict) and x.get("region", selection["region"]) in (None, selection["region"])
                    for x in subnets), "GCP selected subnet region conflicts with the shared region")
        for subnet in subnets:
            if subnet.get("create", True) is False:
                subnet_id = gcp_link(subnet.get("existing_self_link"), "subnet")
                require(subnet_id[:2] == (selection["project_id"], selection["region"]),
                        "GCP selected subnet project or region mismatch")
    return values


def verify_subnet_outputs(selection, provider, values, outputs):
    if provider == "azure":
        configured = {**values["private_subnets"], **values["public_subnets"]}
        actual = {**output(outputs, "private_subnet_ids", dict), **output(outputs, "public_subnet_ids", dict)}
        for key in selection["subnet_keys"]:
            subnet = configured[key]
            actual_id = actual.get(key)
            identity = azure_id(actual_id, True)
            if subnet.get("existing_id"):
                require(actual_id.lower() == subnet["existing_id"].lower(), "Azure subnet output differs from input")
            else:
                expected = subnet.get("name") or f"{values['prefix']}-awc-{key}-snet"
                require(identity[3].lower() == expected.lower(), "Azure subnet name differs from input")
    elif provider == "gcp":
        actual = output(outputs, "subnet_self_links", dict)
        for key in selection["subnet_keys"]:
            subnet = values["subnets"][key]
            result = gcp_link(actual.get(key), "subnet")
            if subnet.get("create", True) is False:
                require(result == gcp_link(subnet["existing_self_link"], "subnet"),
                        "GCP subnet output differs from input")
            else:
                name = values["prefix"] + "-" + key
                if len(name) > 63:
                    name = name[:54].strip("-") + "-" + hashlib.sha256(name.encode()).hexdigest()[:8]
                require(result[2] == name, "GCP subnet name differs from input")


def dns_domain(value):
    require(text(value), "Invalid DNS zone domain")
    domain = value.removesuffix(".").lower()
    require(len(domain) <= 253 and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in domain.split(".")), "Invalid DNS zone domain")
    return domain


def dns_selection(dns, provider, selection, awc):
    require(isinstance(dns, dict) and dns.get("provider") == provider,
            "DNS output mapping requires the selected deployer's own provider")
    expected = {"provider", "zone", "domain"} | ({"region"} if provider == "aws" else set())
    require(set(dns) == expected and dns["zone"] in (("public",) if provider == "azure" else ("public", "private")),
            "Invalid DNS output selection")
    dns_domain(dns["domain"])
    require(provider != "aws" or text(dns["region"]), "AWS DNS region must be explicitly supplied")
    require(type(awc.get("ccf_dns_use_lets_encrypt")) is bool,
            "DNS output mapping requires explicit ccf_dns_use_lets_encrypt")
    for key, value in (("ccf_dns_credential_action", "ensure"), ("ccf_dns_provider", provider),
                       ("ccf_dns_credential_domain", dns_domain(dns["domain"]))):
        require(key not in awc or awc[key] == value, "AWC DNS variable conflicts with output selection")
    require("ccf_dns_provider_config" not in awc or isinstance(awc["ccf_dns_provider_config"], dict),
            "Invalid DNS provider configuration")
    if provider == "aws":
        for key, value in (("ccf_dns_zone_type", dns["zone"]), ("ccf_dns_aws_region", dns["region"])):
            require(key not in awc or awc[key] == value, "AWC DNS variable conflicts with output selection")
    else:
        config = dict(awc.get("ccf_dns_provider_config", {}))
        if provider == "azure":
            bind(config, "azureSubscriptionId", selection["subscription_id"])
            bind(config, "azureTenantId", selection["tenant_id"])
            bind(config, "azureResourceGroup", selection["resource_group"])
        else:
            bind(config, "gcpProject", selection["project_id"])


def dns_outputs(dns, selection, outputs, awc):
    provider, domain = dns["provider"], dns_domain(dns["domain"])
    result = {"ccf_dns_credential_action": "ensure", "ccf_dns_provider": provider,
              "ccf_dns_credential_domain": domain}
    config = dict(awc.get("ccf_dns_provider_config", {}))
    if provider == "aws":
        zone = output(outputs, "route53_" + dns["zone"] + "_zone", dict)
        require(dns_domain(zone.get("name")) == domain and text(zone.get("id"))
                and re.fullmatch(r"[A-Z0-9]+", zone["id"]), "AWS DNS zone output mismatch")
        result.update(ccf_dns_zone_type=dns["zone"], ccf_dns_hosted_zone_id=zone["id"],
                      ccf_dns_aws_region=dns["region"])
    elif provider == "azure":
        identifier = output(outputs, "public_dns_zone_id", str)
        match = re.fullmatch(r"/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/Microsoft\.Network/"
                             r"dnsZones/([^/]+)", identifier, re.IGNORECASE)
        require(match is not None and match[1].lower() == selection["subscription_id"].lower()
                and match[2].lower() == selection["resource_group"].lower()
                and dns_domain(match[3]) == domain
                and dns_domain(output(outputs, "public_dns_zone_name", str)) == domain,
                "Azure public DNS zone identity mismatch")
        for key, value in (("azureSubscriptionId", selection["subscription_id"]),
                           ("azureTenantId", selection["tenant_id"]),
                           ("azureResourceGroup", selection["resource_group"])):
            bind(config, key, value)
    else:
        zones = output(outputs, "ccf_dns_zones", dict)
        zone = zones.get(dns["zone"])
        require(isinstance(zone, dict) and zone.get("visibility") == dns["zone"]
                and zone.get("project_id") == selection["project_id"]
                and dns_domain(zone.get("dns_name")) == domain, "GCP DNS zone identity mismatch")
        bind(config, "gcpProject", selection["project_id"])
    for key, value in result.items():
        require(key not in awc or awc[key] == value, "AWC DNS variable conflicts with output")
    if provider != "aws":
        result["ccf_dns_provider_config"] = config
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", required=True, help="Operator-reviewed shared YAML environment")
    parser.add_argument("--stage", choices=("terraform", "awc"), default="awc",
                        help="Generate deployer variables or consume Terraform outputs (default: awc)")
    parser.add_argument("--destination", required=True, help="New private JSON vars file")
    parser.add_argument("--verified-aws-vpc-id", help="Independently verified VPC ID after deployment")
    parser.add_argument("--confirm-aws-state-identity", action="store_true",
                        help="Confirm independent verification of AWS account, region and state")
    parser.add_argument("--ingress-env-file", default=os.environ.get("AWC_ENV_FILE"),
                        help="Private awc.env containing optional ingress CIDRs")
    args = parser.parse_args()
    try:
        with open(args.environment, encoding="utf-8") as file:
            environment = yaml.load(file, Loader=EnvironmentLoader)
        require(isinstance(environment, dict) and {"prerequisites", "awc"} <= set(environment)
                and set(environment) <= {"prerequisites", "awc", "terraform", "dns", "ccf_bootstrap"}
                and isinstance(environment["awc"], dict), "Environment requires prerequisites and awc mappings")
        selection = environment["prerequisites"]
        provider = settings(selection)
        if "dns" in environment:
            dns_selection(environment["dns"], provider, selection, environment["awc"])
        ingress = ingress_env.load(args.ingress_env_file)
        tfvars = (terraform_variables(selection, provider,
                                      ingress_terraform_variables(environment["terraform"], provider, ingress))
                  if "terraform" in environment else None)
        if args.stage == "terraform":
            require(tfvars is not None, "Terraform stage requires a terraform mapping")
            result = tfvars
        else:
            require(provider != "aws" or "vpc_id" in selection or tfvars is not None,
                    "A new AWS VPC requires the shared Terraform configuration")
            outputs = json.load(sys.stdin)
            require(isinstance(outputs, dict), "Terraform output must be an object")
            if provider == "aws" and "vpc_id" not in selection:
                require(args.confirm_aws_state_identity and text(args.verified_aws_vpc_id)
                        and args.verified_aws_vpc_id == output(outputs, "vpc_id", str),
                        "New AWS VPC requires independently verified VPC ID and state identity confirmation")
            generated = {"awc_cloud_credential_action": "ensure", **globals()[provider](outputs, selection)}
            if tfvars is not None:
                verify_subnet_outputs(selection, provider, tfvars, outputs)
            require(not set(environment["awc"]) & set(generated), "AWC variables conflict with the handoff")
            if "dns" in environment:
                generated.update(dns_outputs(environment["dns"], selection, outputs, environment["awc"]))
            result = {**environment["awc"], **generated}
            if provider == "gcp":
                file_key = "ccf_cloud_gcp_service_account_file"
                json_key = "ccf_cloud_gcp_service_account_json"
                require((file_key in result) != (json_key in result),
                        "GCP requires exactly one service-account file path or JSON string")
                if file_key in result:
                    require(text(result[file_key]), "Invalid GCP service-account file path")
                else:
                    require(isinstance(result[json_key], str) and bool(result[json_key].strip()),
                            "Invalid GCP service-account JSON string")
        data = (json.dumps(result, indent=2) + "\n").encode()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(args.destination, flags, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(data)
    except (HandoffError, OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as error:
        # Never echo input data or filesystem errors that may include secret paths.
        message = str(error) if isinstance(error, (HandoffError, ingress_env.IngressError)) else "Cannot read inputs or create destination"
        print("Prerequisite handoff: " + message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
