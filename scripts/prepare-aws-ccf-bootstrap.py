#!/usr/bin/env python3
"""Render AWS managed-CCF bootstrap inputs from the shared environment."""

import argparse
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import sys

import yaml
import ingress_env


sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    "prerequisite_handoff", Path(__file__).with_name("prepare-prerequisite-handoff.py"))
handoff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handoff)

# Keys emitted by the AWS E2E reference's bootstrap renderer and upstream
# installer input mapping. Infrastructure identity below is derived, not overridden.
ALLOWED = set("""FLUX_OCI_URL FLUX_OCI_TAG FLUX_NAMESPACE CCF_LICENSE_SHA256 REGISTRY_SERVER
REGISTRY_USERNAME REGISTRY_PASSWORD DNS_PROVIDER CLOUDFLARE_API_TOKEN
ROUTE53_ACCESS_KEY_ID ROUTE53_SECRET_ACCESS_KEY ROUTE53_REGION
ROUTE53_PUBLIC_HOSTED_ZONE_ID ROUTE53_PUBLIC_HOSTED_ZONE_ENABLED
ROUTE53_PRIVATE_HOSTED_ZONE_ID ROUTE53_PRIVATE_HOSTED_ZONE_ENABLED
CERT_ISSUER ACME_EMAIL VAULT_UNSEAL_MODE VAULT_SEAL_MIGRATE VAULT_ROOT_TOKEN
BOOTSTRAP_KUBECONFIG_FROM_ADMIN_CONF WAIT_TIMEOUT_SECONDS BASE_HOST
CLUSTER_VAR_default_host CLUSTER_VAR_cluster_env CLUSTER_VAR_env_name
CLUSTER_VAR_ingress_svc_type CLUSTER_VAR_traefik_lb CLUSTER_VAR_storage_class
CLUSTER_VAR_dns_server_first CLUSTER_VAR_dns_server_second CLUSTER_VAR_base_registry
CLUSTER_VAR_taikun_ui_host CLUSTER_VAR_taikun_api_host CLUSTER_VAR_grafana_host
CLUSTER_VAR_prometheus_host CLUSTER_VAR_taikun_eks_proxy_host CLUSTER_VAR_ccf_agent_host
CLUSTER_VAR_ccf_mailbox_host CLUSTER_VAR_ccf_mcp_host CLUSTER_VAR_taikun_storybook_host
CLUSTER_VAR_tekton_dashboard_host
DB_S3_BACKUP_REPO_NAME CLUSTER_VAR_db_s3_backup_repo_endpoint
CLUSTER_VAR_db_s3_backup_repo_region CLUSTER_VAR_db_s3_backup_repo_bucket
SECRET_S3_ACCESS_KEY SECRET_S3_SECRET_KEY
CCF_AWS_ACCESS_KEY_ID CCF_AWS_SECRET_ACCESS_KEY CCF_AWS_DEFAULT_REGION
EMAIL_SENDER EMAIL_FROM SMTP_EMAIL_FORM SMTP_EMAIL_FROM SMTP_EMAIL_SERVER
SMTP_EMAIL_PORT SMTP_EMAIL_USERNAME SMTP_EMAIL_PASS SMTP_EMAIL_SELECTOR
SMTP_EMAIL_DOMAIN SMTP_EMAIL_PATH SECRET_POSTMARK_API_KEY SECRET_SENDGRID_API_KEY
INFRA_CLUSTER_NAME INFRA_KUBERNETES_VERSION INFRA_KUBERNETES_NETWORK_PLUGIN INFRA_KUBERNETES_ACCESS_HOSTS
INFRA_CONTROL_PLANE_COUNT INFRA_WORKER_COUNT INFRA_CONTROL_PLANE_FLAVOR INFRA_WORKER_FLAVOR
INFRA_TERRAFORM_VARS_FILE INFRA_CLOUD_CREDENTIALS_FILE INFRA_SSH_PUBLIC_KEY_PATH
INFRA_SSH_PRIVATE_KEY_PATH INFRA_WORK_DIR INFRA_KUBECONFIG
INFRA_CONTROL_PLANE_DISK_SIZE INFRA_WORKER_DISK_SIZE INFRA_VOLUME_TYPE
INFRA_IMAGE_ID INFRA_BASTION_FLAVOR INFRA_AWS_PERMISSIONS_BOUNDARY_ARN
INFRA_TERRAFORM_TEMPLATES_PATH INFRA_TERRAFORM_TEMPLATES_TAG INFRA_BOOTSTRAP_PATH
INFRA_BOOTSTRAP_TAG INFRA_KUBEVAP_PATH INFRA_KUBEVAP_TAG INFRA_KUBEVAP_BINARIES_TAG""".split())

REQUIRED = set("""FLUX_OCI_URL FLUX_OCI_TAG REGISTRY_USERNAME
REGISTRY_PASSWORD DNS_PROVIDER BASE_HOST INFRA_CLUSTER_NAME
INFRA_KUBERNETES_ACCESS_HOSTS
INFRA_CLOUD_CREDENTIALS_FILE INFRA_SSH_PUBLIC_KEY_PATH INFRA_SSH_PRIVATE_KEY_PATH
INFRA_WORK_DIR INFRA_KUBECONFIG""".split())


def reference_defaults(values, defaults, outputs, region):
    handoff.require(isinstance(defaults, dict) and set(defaults) <= {
        "service_hosts", "aws_s3_from_outputs", "email", "certificate_from_dns", "route53_zone"},
        "Unsupported bootstrap defaults")
    for key in ("service_hosts", "aws_s3_from_outputs", "email", "certificate_from_dns"):
        handoff.require(key not in defaults or type(defaults[key]) is bool, "Bootstrap default switches must be boolean")
    result = dict(values)
    if "REGISTRY_SERVER" not in result:
        handoff.require(result["FLUX_OCI_URL"].startswith("oci://container.repository.cloudera.com/"),
                        "A non-default Flux registry requires an explicit registry server")
    for key, value in {
        "REGISTRY_SERVER": "container.repository.cloudera.com/awc",
        "EMAIL_SENDER": "smtp",
        "CLUSTER_VAR_dns_server_first": "1.1.1.1",
        "CLUSTER_VAR_dns_server_second": "8.8.8.8",
        "INFRA_KUBERNETES_VERSION": "v1.36.6",
        "INFRA_KUBERNETES_NETWORK_PLUGIN": "calico",
        "INFRA_CONTROL_PLANE_COUNT": "1",
        "INFRA_WORKER_COUNT": "3",
        "INFRA_CONTROL_PLANE_DISK_SIZE": "50",
        "INFRA_WORKER_DISK_SIZE": "100",
    }.items():
        result.setdefault(key, value)
    if "INFRA_TERRAFORM_VARS_FILE" not in result:
        result.setdefault("INFRA_CONTROL_PLANE_FLAVOR", "c5.2xlarge")
        result.setdefault("INFRA_WORKER_FLAVOR", "c5.2xlarge")
    if defaults.get("service_hosts"):
        domain = handoff.dns_domain(result["BASE_HOST"])
        handoff.require("." in domain, "BASE_HOST must be a DNS name for service host defaults")
        for suffix, label in {
            "taikun_ui": "app", "taikun_api": "api", "grafana": "grafana",
            "prometheus": "prometheus", "tekton_dashboard": "tekton",
            "taikun_eks_proxy": "eks-proxy", "taikun_storybook": "storybook",
            "ccf_agent": "agent", "ccf_mailbox": "mailbox", "ccf_mcp": "mcp",
        }.items():
            host = handoff.dns_domain(label + "." + domain)
            result.setdefault("CLUSTER_VAR_" + suffix + "_host", host)
    if defaults.get("aws_s3_from_outputs"):
        bucket = handoff.output(outputs, "s3_bucket_name", str)
        handoff.require(handoff.text(bucket), "A created S3 bucket output is required")
        handoff.require("CLUSTER_VAR_db_s3_backup_repo_bucket" not in result
                        or result["CLUSTER_VAR_db_s3_backup_repo_bucket"] == bucket,
                        "S3 backup bucket conflicts with Terraform output")
        s3_region = result.get("CLUSTER_VAR_db_s3_backup_repo_region", region)
        handoff.require(re.fullmatch(r"[a-z0-9-]+", s3_region) is not None, "Invalid S3 region")
        result.setdefault("CLUSTER_VAR_db_s3_backup_repo_bucket", bucket)
        result.setdefault("CLUSTER_VAR_db_s3_backup_repo_region", s3_region)
        result.setdefault("CLUSTER_VAR_db_s3_backup_repo_endpoint", "s3." + s3_region + ".amazonaws.com")
        result.setdefault("DB_S3_BACKUP_REPO_NAME", "repo2")
    if defaults.get("email"):
        sender, address = result.get("EMAIL_SENDER"), result.get("EMAIL_FROM")
        handoff.require(sender in ("smtp", "postmark", "sendgrid") and handoff.text(address),
                        "Email defaults require explicit EMAIL_SENDER and EMAIL_FROM")
        result.setdefault("SMTP_EMAIL_FROM", address)
        result.setdefault("SMTP_EMAIL_FORM", address)
        if sender == "smtp":
            result.setdefault("SMTP_EMAIL_PORT", "587")
            result.setdefault("SMTP_EMAIL_PATH", "/etc/config/email-key")
    if defaults.get("certificate_from_dns") and "CERT_ISSUER" not in result:
        if result["DNS_PROVIDER"] in ("route53", "cloudflare"):
            result["CERT_ISSUER"] = "acme"
    handoff.require("CERT_ISSUER" not in result or result["CERT_ISSUER"] in ("acme", "ca", "selfsigned"),
                    "Unsupported certificate issuer")
    if result.get("CERT_ISSUER") == "acme":
        handoff.require(handoff.text(result.get("ACME_EMAIL")), "ACME certificate requires an explicit email")
    if "route53_zone" in defaults:
        zone = defaults["route53_zone"]
        handoff.require(result["DNS_PROVIDER"] == "route53" and isinstance(zone, dict)
                        and set(zone) == {"zone", "domain"} and zone["zone"] in ("public", "private"),
                        "Route53 output mapping requires explicit zone and domain")
        expected = handoff.dns_domain(zone["domain"])
        host = handoff.dns_domain(result["BASE_HOST"])
        data = handoff.output(outputs, "route53_" + zone["zone"] + "_zone", dict)
        handoff.require(handoff.dns_domain(data.get("name")) == expected
                        and (host == expected or host.endswith("." + expected))
                        and handoff.text(data.get("id")) and re.fullmatch(r"[A-Z0-9]+", data["id"]),
                        "Route53 output or bootstrap domain does not match the selected zone")
        for key, value in (("ROUTE53_" + zone["zone"].upper() + "_HOSTED_ZONE_ID", data["id"]),
                           ("ROUTE53_" + zone["zone"].upper() + "_HOSTED_ZONE_ENABLED", "1")):
            handoff.require(key not in result or result[key] == value, "Route53 bootstrap value conflicts with output")
            result[key] = value
    return result


def load_private(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, encoding="utf-8") as file:
        info = os.fstat(file.fileno())
        handoff.require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077,
                        "Shared environment must be a private regular file")
        return yaml.load(file, Loader=handoff.EnvironmentLoader)


def render(environment, outputs, verified_vpc, confirmed, ingress=None):
    handoff.require(isinstance(environment, dict) and isinstance(environment.get("awc"), dict)
                    and set(environment) <= {"prerequisites", "awc", "terraform", "dns", "ccf_bootstrap"},
                    "Shared environment requires prerequisites and awc mappings")
    selection = environment.get("prerequisites")
    handoff.require(handoff.settings(selection) == "aws", "AWS prerequisites are required")
    handoff.require(confirmed, "AWS account, region and state identity must be independently confirmed")
    handoff.require(isinstance(outputs, dict), "Terraform outputs must be an object")
    vpc = handoff.output(outputs, "vpc_id", str)
    handoff.require(handoff.text(verified_vpc) and verified_vpc == vpc,
                    "Independently verified VPC ID must match Terraform output")
    network = handoff.aws(outputs, selection)
    if "terraform" in environment:
        tfvars = handoff.terraform_variables(
            selection, "aws", handoff.ingress_terraform_variables(environment["terraform"], "aws", ingress or {}))
        handoff.verify_subnet_outputs(selection, "aws", tfvars, outputs)
    else:
        handoff.require("vpc_id" in selection, "New AWS VPC requires shared Terraform configuration")

    bootstrap = environment.get("ccf_bootstrap")
    handoff.require(isinstance(bootstrap, dict)
                    and {"private_subnet", "availability_zone", "env"} <= set(bootstrap)
                    and set(bootstrap) <= {"private_subnet", "availability_zone", "env", "defaults"},
                    "ccf_bootstrap requires private_subnet, availability_zone and env")
    key = "private_subnet_names" if "private_subnet_names" in selection else "private_subnet_ids"
    chosen = bootstrap["private_subnet"]
    handoff.require(handoff.text(chosen) and chosen in selection[key],
                    "Bootstrap subnet must be one selected private subnet")
    private = [entry["awsSubnetId"] for entry in network["ccf_cloud_subnets"]
               if entry["subnetType"] == "Private"]
    subnet = private[selection[key].index(chosen)]
    region, zone = selection["region"], bootstrap["availability_zone"]
    handoff.require(re.fullmatch(r"[a-z0-9-]+", region) is not None
                    and handoff.text(zone) and re.fullmatch(r"[a-z0-9-]+", zone) is not None
                    and re.fullmatch(re.escape(region) + r"(?:[a-z]|-[a-z0-9-]+)", zone) is not None,
                    "Availability zone must be explicitly supplied for the AWS region")

    values = bootstrap["env"]
    handoff.require(isinstance(values, dict), "Bootstrap env must be a mapping")
    values = dict(values)
    cidrs = ingress_env.selected(ingress or {}, "INFRA_KUBERNETES_ACCESS_HOSTS")
    if cidrs:
        if "INFRA_KUBERNETES_ACCESS_HOSTS" in values:
            handoff.require(ingress_env.cidrs(values["INFRA_KUBERNETES_ACCESS_HOSTS"]) == cidrs,
                            "Kubernetes access CIDRs conflict with the environment file")
        values["INFRA_KUBERNETES_ACCESS_HOSTS"] = ",".join(cidrs)
    handoff.require(isinstance(values, dict) and set(values) <= ALLOWED and REQUIRED <= set(values),
                    "Bootstrap env is missing required keys or contains unsupported keys")
    handoff.require(all(isinstance(value, str) and value.strip()
                        and not any(c in value for c in "\x00\r\n")
                        and "{{" not in value and "{%" not in value for value in values.values()),
                    "Bootstrap values must be nonempty literal single-line strings")
    handoff.require(values["DNS_PROVIDER"] in ("route53", "cloudflare", "none"),
                    "Unsupported bootstrap DNS provider")
    sources = values["INFRA_KUBERNETES_ACCESS_HOSTS"].split(",")
    try:
        networks = [ipaddress.ip_network(source.strip(), strict=False)
                    for source in sources if "/" in source]
    except ValueError:
        networks = []
    handoff.require(len(networks) == len(sources) and all(network.prefixlen > 0 for network in networks),
                    "INFRA_KUBERNETES_ACCESS_HOSTS must contain restricted CIDRs; world-open sources are forbidden")
    handoff.require("CCF_LICENSE_SHA256" not in values
                    or re.fullmatch(r"[a-f0-9]{64}", values["CCF_LICENSE_SHA256"]) is not None,
                    "Invalid CCF license digest")
    values = reference_defaults(values, bootstrap.get("defaults", {}), outputs, region)
    handoff.require(all(re.fullmatch(r"[1-9][0-9]*", values[key])
                        for key in ("INFRA_CONTROL_PLANE_COUNT", "INFRA_WORKER_COUNT")),
                    "Infrastructure counts must be positive integers")
    handoff.require("INFRA_TERRAFORM_VARS_FILE" in values
                    or {"INFRA_CONTROL_PLANE_FLAVOR", "INFRA_WORKER_FLAVOR"} <= set(values),
                    "Supply a Terraform variables file or both infrastructure flavors")
    for key in ("INFRA_CLOUD_CREDENTIALS_FILE", "INFRA_SSH_PUBLIC_KEY_PATH",
                "INFRA_SSH_PRIVATE_KEY_PATH", "INFRA_WORK_DIR", "INFRA_KUBECONFIG",
                "INFRA_TERRAFORM_VARS_FILE"):
        if key in values:
            path = values[key]
            handoff.require(not path.startswith("/") and all(part not in ("", ".", "..")
                            for part in path.split("/")), "Infrastructure paths must stay inside the config directory")

    derived = {
        "CCF_CLUSTER_MODE": "managed", "DEPLOY_INFRA": "true", "INFRA_TERRAFORM_PROVIDER": "aws",
        "INFRA_AWS_REGION": region, "INFRA_AWS_VPC_ID": vpc, "INFRA_AWS_SUBNET_ID": subnet,
        "INFRA_AWS_AVAILABILITY_ZONE": zone, "INFRA_AWS_BASTION_PUBLIC_IP": "false",
        "INFRA_AWS_BASTION_SUBNET_ID": subnet,
    }

    def quote(value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`") + '"'

    return "".join(f"{key}={quote(value)}\n" for key, value in {**values, **derived}.items())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", required=True, help="Protected shared YAML file")
    parser.add_argument("--destination", required=True, help="New bootstrap.env path")
    parser.add_argument("--verified-aws-vpc-id", required=True)
    parser.add_argument("--confirm-aws-state-identity", action="store_true")
    parser.add_argument("--ingress-env-file", default=os.environ.get("AWC_ENV_FILE"),
                        help="Private awc.env containing optional ingress CIDRs")
    args = parser.parse_args()
    try:
        environment = load_private(args.environment)
        outputs = json.load(sys.stdin)
        data = render(environment, outputs, args.verified_aws_vpc_id, args.confirm_aws_state_identity,
                      ingress_env.load(args.ingress_env_file))
        fd = os.open(args.destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(data)
    except (handoff.HandoffError, OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as error:
        message = str(error) if isinstance(error, (handoff.HandoffError, ingress_env.IngressError)) else "Cannot read inputs or create destination"
        print("AWS CCF bootstrap: " + message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
