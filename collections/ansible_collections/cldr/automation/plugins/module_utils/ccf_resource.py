#!/usr/bin/python
"""Reconcile certificate profiles and cloud and DNS credentials."""

import json
import re
import ssl
from email.mime.nonmultipart import MIMENonMultipart
from email.parser import BytesParser
from email.policy import HTTP
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url, prepare_multipart


def certificate_bundle_identity(bundle):
    if not isinstance(bundle, list) or not bundle or len(bundle) > 32:
        raise ValueError("Provide a nonempty certificate trust bundle with at most 32 entries.")
    identities = {}
    for item in bundle:
        if (not isinstance(item, dict) or set(item) != {"name", "pem_bundle"}
                or not isinstance(item["name"], str) or not item["name"].strip()
                or item["name"] != item["name"].strip() or item["name"] in identities
                or not isinstance(item["pem_bundle"], str) or len(item["pem_bundle"]) > 4 * 1024 * 1024):
            raise ValueError("Invalid or duplicate certificate trust bundle entry.")
        pem = item["pem_bundle"]
        blocks = re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", pem, re.S)
        if not blocks or re.sub(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", "", pem, flags=re.S).strip():
            raise ValueError("Trust bundles must contain PEM certificates only.")
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            for block in blocks:
                context.load_verify_locations(cadata=block)
            identities[item["name"]] = frozenset(ssl.PEM_cert_to_DER_cert(block) for block in blocks)
        except (ssl.SSLError, ValueError):
            raise ValueError("Trust bundle contains an invalid X.509 certificate.") from None
    return identities


def validate_certificate_inputs(action, issuer, email, server, bundle):
    if action not in ("ensure", "lookup"):
        raise ValueError("Certificate action must be ensure or lookup.")
    if action == "ensure" and not issuer:
        issuer = "letsencrypt"
    if not isinstance(issuer, str) or not issuer.strip():
        raise ValueError("A certificate issuer mode is required.")
    if action == "ensure" and issuer not in ("self-signed", "letsencrypt", "custom-ca", "venafi", "none"):
        raise ValueError("The certificate issuer is not supported for creation; use lookup for an existing profile.")
    if action == "ensure" and issuer == "letsencrypt":
        server = server or "production"
        if (not isinstance(email, str) or not re.fullmatch(r"[^@\s]+@[^@\s]+", email)
                or server not in ("production", "staging")):
            raise ValueError("Let's Encrypt requires an ACME email and production or staging server.")
        if not bundle:
            raise ValueError("Let's Encrypt requires an explicitly approved CA trust bundle.")
    identity = certificate_bundle_identity(bundle) if bundle is not None else None
    return issuer, server, identity


def main(resource_kind=None):
    argument_spec = {
            "api_url": {"type": "str", "required": True},
            "organization_id": {"type": "int", "required": True},
            "resource": {"type": "str", "required": resource_kind is None, "choices": ["certificate", "dns", "cloud"]},
            "name": {"type": "str", "required": True},
            "issuer_mode": {"type": "str"},
            "acme_email": {"type": "str"},
            "acme_server": {"type": "str", "choices": ["production", "staging"]},
            "trust_bundle": {"type": "list", "elements": "dict", "no_log": True, "options": {
                "name": {"type": "str", "required": True},
                "pem_bundle": {"type": "str", "required": True},
            }},
            "action": {"type": "str", "choices": ["ensure", "lookup"], "default": "ensure"},
            "provider": {"type": "str", "default": "aws"},
            "provider_config": {"type": "dict", "no_log": True},
            "gcp_service_account_file": {"type": "path", "no_log": True},
            "gcp_service_account_json": {"type": "str", "no_log": True},
            "domain": {"type": "str"},
            "zone_type": {"type": "str", "choices": ["public", "private"]},
            "use_lets_encrypt": {"type": "bool"},
            "hosted_zone_id": {"type": "str"},
            "aws_region": {"type": "str"},
            "aws_access_key": {"type": "str", "no_log": True},
            "aws_secret_key": {"type": "str", "no_log": True},
            "vpc_id": {"type": "str"},
            "vpc_mode": {"type": "str", "choices": ["Create", "Import"], "default": "Import"},
            "subnets": {"type": "list", "elements": "dict", "options": {
                "awsSubnetId": {"type": "str", "required": True},
                "subnetType": {"type": "str", "required": True, "choices": ["Private", "Public"]},
            }},
            "private_only": {"type": "bool"},
            "efs_id": {"type": "str"},
            "ip_mode": {"type": "str", "choices": ["Ipv4", "DualStack"]},
            "az_count": {"type": "int"},
            "access_key": {"type": "str", "no_log": True},
            "secret_key": {"type": "str", "no_log": True},
            "token": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
        }
    if resource_kind:
        common = {"api_url", "organization_id", "name", "access_key", "secret_key", "token", "ca_path"}
        aws = {"aws_region", "aws_access_key", "aws_secret_key"}
        specific = {
            "certificate": {"action", "issuer_mode", "acme_email", "acme_server", "provider_config", "trust_bundle"},
            "dns": aws | {"action", "domain", "zone_type", "use_lets_encrypt", "hosted_zone_id", "provider", "provider_config"},
            "cloud": aws | {"provider", "provider_config", "gcp_service_account_file", "gcp_service_account_json",
                            "vpc_id", "vpc_mode", "subnets", "private_only", "efs_id", "ip_mode", "az_count"},
        }
        argument_spec = {key: value for key, value in argument_spec.items()
                         if key in common | specific[resource_kind]}
        required = {"certificate": (), "dns": ("domain",),
                    "cloud": ()}
        for key in required[resource_kind]:
            argument_spec[key]["required"] = True
    module = AnsibleModule(argument_spec=argument_spec, supports_check_mode=True)
    a = module.params
    url = urlsplit(a["api_url"])
    if (url.scheme != "https" or not url.netloc or url.username or url.password or
            url.query or url.fragment or url.path not in ("", "/") or a["organization_id"] <= 0):
        module.fail_json(msg="A valid HTTPS CCF origin and positive organization ID are required.")
    if not a["name"] or a["name"] != a["name"].strip():
        module.fail_json(msg="Provide an exact nonempty resource name.")
    if bool(a["token"]) == bool(a["access_key"] and a["secret_key"]) or bool(a["access_key"]) != bool(a["secret_key"]):
        module.fail_json(msg="Provide exactly one complete CCF authentication method.")
    kind, org, name = resource_kind or a["resource"], a["organization_id"], a["name"]
    if kind == "cloud" and a.get("action", "ensure") != "ensure":
        module.fail_json(msg="Lookup action is not supported for cloud credentials.")
    dns_fields = {
        "cloudflare": ({"apiToken"}, set()),
        "pdns": ({"pdnsApiUrl", "pdnsApiKey"}, {"pdnsServerId"}),
        "rfc2136": ({"tsigKeyName", "tsigSecret", "tsigAlgorithm", "nameServer"}, set()),
        "azure": ({"azureTenantId", "azureSubscriptionId", "azureResourceGroup", "azureClientId", "azureClientSecret"}, set()),
        "gcp": ({"gcpProject", "gcpServiceAccountJson"}, set()),
    }
    dns_secrets = {"apiToken", "pdnsApiKey", "tsigSecret", "azureClientSecret", "gcpServiceAccountJson"}
    cert_fields = {
        "custom-ca": {"customCaCert", "customCaPrivateKey"},
        "venafi": {"venafiType", "venafiBaseUrl", "venafiZone", "venafiZoneUuid", "venafiAccessToken", "venafiApiKey"},
    }
    cert_secrets = {"customCaPrivateKey", "venafiAccessToken", "venafiApiKey"}
    config = a.get("provider_config") or {}
    dns_auth = config.get("authMethod", "secret")
    if kind in ("certificate", "dns") and any(not isinstance(value, str) or not value.strip()
                                                for value in config.values()):
        module.fail_json(msg="Provider configuration values must be nonempty strings.")
    if kind == "certificate":
        if a["action"] == "lookup" and (config or a["acme_email"] or a["acme_server"]):
            module.fail_json(msg="Certificate lookup does not accept issuer configuration.")
        try:
            a["issuer_mode"], a["acme_server"], desired_bundle = validate_certificate_inputs(
                a["action"], a["issuer_mode"], a["acme_email"], a["acme_server"], a["trust_bundle"])
        except ValueError as error:
            module.fail_json(msg=str(error))
        if a["action"] == "ensure" and set(config) - cert_fields.get(a["issuer_mode"], set()):
            module.fail_json(msg="Certificate provider configuration contains unsupported fields.")
    if kind == "dns":
        domain = a["domain"] or ""
        if (len(domain) > 253 or not domain or any(
                not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in domain.split("."))):
            module.fail_json(msg="Provide a valid DNS domain without a trailing dot.")
        if a["action"] == "lookup":
            if config or any(a[key] is not None for key in ("zone_type", "use_lets_encrypt", "hosted_zone_id",
                                                             "aws_region", "aws_access_key", "aws_secret_key")):
                module.fail_json(msg="DNS lookup does not accept AWS-specific or issuer settings.")
        else:
            if a["provider"] not in {"aws", *dns_fields}:
                module.fail_json(msg="This DNS provider is unsupported for creation; use lookup for an existing credential.")
            if a["use_lets_encrypt"] is None or (a["provider"] == "aws" and not a["zone_type"]):
                module.fail_json(msg="Provide use_lets_encrypt and, for AWS, the zone type.")
            if dns_auth not in ("secret", "workload-identity"):
                module.fail_json(msg="DNS authMethod must be secret or workload-identity.")
            if dns_auth == "workload-identity":
                variants = {"aws": ("irsa", "pod-identity"), "azure": ("azure-wi",), "gcp": ("gke-wi",)}
                if a["provider"] not in variants or config.get("authVariant") not in variants[a["provider"]]:
                    module.fail_json(msg="DNS workload identity requires a supported provider and authVariant.")
                if (config["authVariant"] == "irsa" and not config.get("awsRoleArn")
                        or config["authVariant"] == "gke-wi" and not config.get("gcpServiceAccountEmail")):
                    module.fail_json(msg="DNS workload identity requires the provider identity for the selected authVariant.")
                if a["aws_access_key"] or a["aws_secret_key"] or any(config.get(key) for key in dns_secrets):
                    module.fail_json(msg="DNS workload identity cannot be combined with provider secrets.")
            elif any(key in config for key in ("authVariant", "awsRoleArn", "gcpServiceAccountEmail")):
                module.fail_json(msg="DNS workload identity fields require workload-identity authMethod.")
            common_dns_fields = {"authMethod", "authVariant", "awsRoleArn", "gcpServiceAccountEmail"}
            identity_fields = {"aws": {"awsRoleArn"}, "gcp": {"gcpServiceAccountEmail"}, "azure": set()}
            if set(config) & ({"awsRoleArn", "gcpServiceAccountEmail"} - identity_fields.get(a["provider"], set())):
                module.fail_json(msg="DNS workload identity fields do not match the selected provider.")
            if a["provider"] == "aws" and set(config) - common_dns_fields:
                module.fail_json(msg="Use AWS-specific settings for Route 53, not provider_config.")
            if a["provider"] != "aws" and (a["zone_type"] or a["hosted_zone_id"] or a["aws_region"]
                                            or a["aws_access_key"] or a["aws_secret_key"]):
                module.fail_json(msg="AWS-specific settings cannot be used with this DNS provider.")
            if a["provider"] != "aws":
                required_fields, optional_fields = dns_fields[a["provider"]]
                if set(config) - required_fields - optional_fields - common_dns_fields:
                    module.fail_json(msg="DNS provider configuration contains unsupported fields.")
    cloud_fields = {
        "azure": {
            "azureSubscriptionId": str, "azureClientId": str, "azureClientSecret": str, "azureTenantId": str,
            "azureLocation": str, "azCount": int, "ipMode": str, "vnetMode": str,
            "existingVirtualNetworkResourceGroupName": str, "existingVirtualNetworkName": str,
            "sharedFileSystemEnabled": bool, "importedFileShareId": str,
            "importedFileShareResourceGroupName": str, "kubernetesImage": str, "subnets": list,
        },
        "gcp": {
            "region": str, "azCount": int, "importProject": bool, "folderId": str, "billingAccountId": str,
            "ipMode": str, "vpcMode": str, "importedGcpProjectId": str, "importedVpcName": str,
            "importedFilestoreId": str, "importedFilestoreProjectId": str, "kubernetesImage": str, "subnets": list,
        },
        "ccc": {
            "cloudCoreUser": str, "cloudCorePassword": str, "cloudCoreUrl": str, "cloudCoreProject": str,
            "cloudCorePublicNetwork": str, "cloudCoreRegion": str, "cloudCoreAvailabilityZone": str,
            "cloudCoreDomain": str, "cloudCoreContinent": str, "cloudCoreVolumeType": str,
            "cloudCoreImportNetwork": bool, "cloudCoreInternalSubnetId": str, "applicationCredEnabled": bool,
            "manilaEnabled": bool, "manilaStorageType": str, "isAdmin": bool, "skipTlsFlag": bool,
            "kubernetesImage": str, "lbProvider": str,
        },
    }
    if kind == "cloud":
        if a["provider"] not in ("aws", "azure", "gcp", "ccc"):
            module.fail_json(msg="This cloud provider has no verified creation contract.")
        if a["provider"] == "aws":
            if not a["aws_region"] or (a["vpc_mode"] == "Import" and not a["vpc_id"]):
                module.fail_json(msg="Provide the AWS region and, for import mode, the VPC ID.")
            if a["vpc_mode"] == "Create" and (a["vpc_id"] or a["subnets"]):
                module.fail_json(msg="AWS VPC creation does not accept an imported VPC or subnets.")
            if config or a["gcp_service_account_file"] or a["gcp_service_account_json"]:
                module.fail_json(msg="AWS credentials do not accept non-AWS provider configuration.")
        else:
            if any(a[key] is not None for key in ("aws_region", "aws_access_key", "aws_secret_key", "vpc_id",
                                                   "subnets", "private_only", "efs_id", "ip_mode", "az_count")):
                module.fail_json(msg="AWS-specific settings cannot be used with this cloud provider.")
            fields = cloud_fields[a["provider"]]
            if set(config) - set(fields) or any(type(value) is not fields[key] or
                                                 (isinstance(value, str) and not value.strip())
                                                 for key, value in config.items() if key in fields):
                module.fail_json(msg="Cloud provider configuration contains unsupported or invalid fields.")
            if "subnets" in config:
                if a["provider"] == "azure":
                    names = [entry.get("subnetName") if isinstance(entry, dict) and set(entry) == {"subnetName"}
                             else None for entry in config["subnets"]]
                    mode = config.get("vnetMode")
                else:
                    names = config["subnets"]
                    mode = config.get("vpcMode")
                if (mode != "Import" or not names or any(not isinstance(value, str) or not value.strip()
                        or value != value.strip() or "\n" in value or "\r" in value for value in names)
                        or len(set(names)) != len(names)):
                    module.fail_json(msg="Imported subnets require unique, nonempty provider subnet names and import mode.")
            if "azCount" in config and config["azCount"] < 1:
                module.fail_json(msg="Availability-zone count must be positive.")
            if "ipMode" in config and config["ipMode"] not in ("Ipv4", "DualStack"):
                module.fail_json(msg="Cloud IP mode must be Ipv4 or DualStack.")
            network_key = {"azure": "vnetMode", "gcp": "vpcMode"}.get(a["provider"])
            network_modes = ("Create", "Existing", "Import") if a["provider"] == "azure" else ("Create", "Import")
            if network_key and network_key in config and config[network_key] not in network_modes:
                module.fail_json(msg="Cloud network mode is unsupported for this provider.")
            identity = {"azure": ("azureTenantId", "azureLocation"), "gcp": ("region",),
                        "ccc": ("cloudCoreUrl", "cloudCoreRegion")}[a["provider"]]
            if any(not config.get(key) for key in identity):
                module.fail_json(msg="Cloud provider identity settings are required for reuse.")
            if a["provider"] != "gcp" and (a["gcp_service_account_file"] or a["gcp_service_account_json"]):
                module.fail_json(msg="GCP service account inputs are valid only for GCP.")
            if a["gcp_service_account_file"] and a["gcp_service_account_json"]:
                module.fail_json(msg="Provide a GCP service account file or JSON, not both.")
            if a["provider"] == "ccc":
                ccc_url = urlsplit(config["cloudCoreUrl"])
                if (ccc_url.scheme != "https" or not ccc_url.netloc or ccc_url.username or ccc_url.password
                        or ccc_url.query or ccc_url.fragment):
                    module.fail_json(msg="CloudCore requires an HTTPS endpoint without embedded credentials.")
                if "lbProvider" in config and config["lbProvider"] not in ("amphora", "ovn"):
                    module.fail_json(msg="CloudCore load balancer provider must be amphora or ovn.")
    if kind in ("dns", "cloud") and (not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{1,28}[a-zA-Z0-9]", name)
                                      or "--" in name):
        module.fail_json(msg="The credential name must be 3-30 letters, digits or single hyphens.")

    attempted = False

    def fail(message):
        if attempted:
            message += " The create may have succeeded; inspect CCF before retrying."
        module.fail_json(msg=message, changed=attempted)

    def request(method, path, body=None, multipart=None):
        headers = {"Accept": "application/json"}
        if a["token"]:
            headers["Authorization"] = "Bearer " + a["token"]
        if multipart is not None:
            headers["Content-Type"], data = multipart
        elif body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        else:
            data = None
        try:
            with open_url(
                a["api_url"].rstrip("/") + path, method=method,
                data=data,
                headers=headers, timeout=20, validate_certs=True, ca_path=a["ca_path"],
                url_username=a["access_key"] or None, url_password=a["secret_key"] or None,
                force_basic_auth=bool(a["access_key"]), follow_redirects="none",
                unredirected_headers=["Authorization"], use_netrc=False,
            ) as response:
                status = response.getcode()
                content = response.read(8 * 1024 * 1024 + 1)
        except HTTPError as exc:
            if exc.code == 403:
                fail("CCF resource request forbidden (HTTP 403); verify the account's permissions.")
            fail("CCF resource request failed (HTTP %s)." % exc.code)
        except (URLError, OSError, ValueError):
            fail("CCF resource request failed; check connectivity and TLS.")
        if status != 200 or len(content) > 8 * 1024 * 1024:
            fail("CCF returned an invalid resource response.")
        try:
            return json.loads(content)
        except (ValueError, UnicodeError):
            fail("CCF returned invalid resource data.")

    def inventory():
        if kind in ("certificate", "dns", "cloud"):
            path = {"certificate": "/api/v1/certificate-profiles/list",
                    "dns": "/api/v1/dnscredentials/list", "cloud": "/api/v1/aws/list"}[kind]
            if kind == "cloud":
                path = {"aws": "/api/v1/aws/list", "azure": "/api/v1/azure/list",
                        "gcp": "/api/v1/googlecloud/list", "ccc": "/api/v1/cloud-core/list"}[a["provider"]]
            items, total, ids = [], None, set()
            for _ in range(100):
                page = request("GET", path + "?" + urlencode({"OrganizationId": org, "Limit": 100, "Offset": len(items)}))
                if not isinstance(page, dict):
                    fail("CCF returned an invalid inventory page.")
                batch = page.get("data")
                count, offset, more = page.get("totalCount"), page.get("offset"), page.get("hasMore")
                if (not isinstance(batch, list) and batch is not None or
                        "data" not in page or type(count) is not int or count < 0 or
                        type(offset) is not int or offset != len(items) or type(more) is not bool or
                        (total is not None and count != total)):
                    fail("CCF returned an incomplete or inconsistent inventory.")
                batch = batch or []
                new_count = len(items) + len(batch)
                if (len(batch) > 100 or new_count > count or more != (new_count < count)
                        or (more and (not batch or page.get("nextOffset") != new_count))):
                    fail("CCF returned an incomplete or inconsistent inventory.")
                for item in batch:
                    if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0 or item["id"] in ids:
                        fail("CCF returned invalid or duplicate inventory data.")
                    ids.add(item["id"])
                items.extend(batch)
                total = count
                if not more:
                    break
            else:
                fail("CCF inventory exceeded the safe pagination limit.")
            name_field = "name"
        seen = set()
        for item in items:
            if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                    or item["id"] in seen or not isinstance(item.get(name_field), str)
                    or type(item.get("organizationId")) is not int):
                fail("CCF returned invalid or duplicate inventory data.")
            seen.add(item["id"])
        return [x for x in items if x["organizationId"] == org and x[name_field] == name]

    def compatible(item, created=False):
        if kind == "certificate":
            if item.get("issuerMode") != a["issuer_mode"]:
                fail("The existing certificate profile has a different or unavailable issuer mode.")
            if a["action"] == "lookup" and item.get("isLocked") is not False:
                fail("The certificate profile is locked or its lock status is unavailable.")
            if a["action"] == "ensure" and a["issuer_mode"] == "letsencrypt":
                servers = {
                    "production": ("production", "https://acme-v02.api.letsencrypt.org/directory"),
                    "staging": ("staging", "https://acme-staging-v02.api.letsencrypt.org/directory"),
                }
                if item.get("acmeEmail") != a["acme_email"] or item.get("acmeServer") not in servers[a["acme_server"]]:
                    fail("The existing certificate profile has different or unavailable ACME settings.")
            for key, value in config.items():
                if key not in cert_secrets and (not created or key in item) and item.get(key) != value:
                    fail("The certificate profile has a different or unavailable provider configuration.")
            if a["trust_bundle"] is not None:
                bundle = request("GET", "/api/v1/certificate-profiles/%s/trust-bundle" % item["id"])
                if not isinstance(bundle, dict) or not isinstance(bundle.get("items"), list):
                    fail("The existing certificate trust bundle is unavailable.")
                try:
                    actual = certificate_bundle_identity([
                        {"name": entry.get("name"), "pem_bundle": entry.get("pemBundle")}
                        for entry in bundle["items"] if isinstance(entry, dict)
                    ])
                except ValueError:
                    fail("The existing certificate trust bundle is invalid or unavailable.")
                if len(bundle["items"]) != len(actual) or actual != desired_bundle:
                    fail("The existing certificate trust bundle differs from the requested bundle.")
        elif kind == "dns":
            domain = a["domain"].lower()
            domain_filter = item.get("domainFilter")
            if a["action"] == "lookup":
                provider = item.get("providerType")
                if (not isinstance(provider, str) or not provider.strip() or provider != provider.strip()
                        or item.get("isLocked") is not False or not isinstance(domain_filter, str)):
                    fail("The DNS credential has unavailable or invalid provider, domain or lock settings.")
                domain_filter = domain_filter.lower().rstrip(".")
                if (not domain_filter or len(domain_filter) > 253 or any(
                        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                        for label in domain_filter.split("."))
                        or not (domain == domain_filter or domain.endswith("." + domain_filter))):
                    fail("The DNS credential's domain filter is invalid or does not cover the requested domain.")
                return
            if (item.get("providerType") != a["provider"]
                    or (a["provider"] == "aws" and item.get("awsZoneType") != a["zone_type"])
                    or item.get("isLocked") is not False or not isinstance(domain_filter, str)
                    or domain != domain_filter.lower().rstrip(".")
                    or item.get("useLetsEncrypt") is not a["use_lets_encrypt"]):
                fail("The DNS credential has different or unavailable provider, zone type, domain, issuer or lock settings.")
            if (item.get("authMethod") or "secret") != dns_auth:
                fail("The DNS credential has a different authentication method.")
            for key, value in config.items():
                if key not in dns_secrets and (not created or key in item) and item.get(key) != value:
                    fail("The DNS credential has a different or unavailable provider configuration.")
            if a["hosted_zone_id"] and (not created or "hostedZoneId" in item) and item.get("hostedZoneId") != a["hosted_zone_id"]:
                fail("The existing DNS credential's hosted-zone ID differs or cannot be verified by CCF.")
            if a["aws_region"] and (not created or "region" in item) and item.get("region") != a["aws_region"]:
                fail("The existing DNS credential's region differs or cannot be verified by CCF.")
        elif kind == "cloud":
            if a["provider"] != "aws":
                fields = {
                    "azure": {"azureTenantId": "tenantId", "azureLocation": "location", "azCount": "availabilityZonesCount",
                              "vnetMode": "vnetDeploymentMode"},
                    "gcp": {"azCount": "availabilityZonesCount"},
                    "ccc": {"cloudCoreUser": "user", "cloudCoreUrl": "url", "cloudCoreProject": "project",
                            "cloudCorePublicNetwork": "publicNetwork", "cloudCoreRegion": "region",
                            "cloudCoreAvailabilityZone": "availabilityZone", "cloudCoreDomain": "domain",
                            "cloudCoreContinent": "continentName", "cloudCoreVolumeType": "volumeType",
                            "cloudCoreImportNetwork": "importNetwork", "cloudCoreInternalSubnetId": "internalSubnetId"},
                }[a["provider"]]
                secret_fields = {"azureClientSecret", "cloudCorePassword"}
                if item.get("isLocked") is not False:
                    fail("The cloud credential is locked or its lock status is unavailable.")
                for key, value in config.items():
                    if key in secret_fields:
                        continue
                    returned_key = fields.get(key, key)
                    if (not created or returned_key in item) and item.get(returned_key) != value:
                        fail("The cloud credential has different or unavailable provider configuration.")
                return
            if (item.get("region") != a["aws_region"] or item.get("vpcMode") != a["vpc_mode"]
                    or (a["vpc_mode"] == "Import" and item.get("importedVpcId") != a["vpc_id"])
                    or item.get("isLocked") is not False):
                fail("The AWS credential has different or unavailable region, VPC mode, imported VPC or lock settings.")
            if a["ip_mode"] and item.get("ipMode") != a["ip_mode"]:
                fail("The AWS credential's IP mode differs or cannot be verified by CCF.")
            if a["az_count"] is not None and item.get("availabilityZonesCount") != a["az_count"]:
                fail("The AWS credential's availability-zone count differs or cannot be verified by CCF.")
            if a["efs_id"] is not None and (item.get("sharedFileSystemEnabled") is not bool(a["efs_id"])
                                             or (a["efs_id"] and item.get("efsFileSystemId") != a["efs_id"])):
                fail("The AWS credential has different or unavailable EFS settings.")
            if (a["private_only"] is not None and (not created or "privateOnly" in item)
                    and item.get("privateOnly") is not a["private_only"]):
                fail("The existing AWS credential's privateOnly setting differs or cannot be verified by CCF.")
            if a["subnets"] is not None and (not created or "subnets" in item):
                existing = item.get("subnets")
                if (not isinstance(existing, list)
                        or any(not isinstance(x, dict) or not isinstance(x.get("awsSubnetId"), str)
                               or x.get("subnetType") not in ("Private", "Public") for x in existing)
                        or sorted((x["awsSubnetId"], x["subnetType"]) for x in existing)
                        != sorted((x["awsSubnetId"], x["subnetType"]) for x in a["subnets"])):
                    fail("The existing AWS credential's subnets differ or cannot be verified by CCF.")

    matches = inventory()
    if len(matches) > 1:
        fail("Multiple resources have this name in the selected organization.")
    if matches:
        compatible(matches[0])
        result = {"id": matches[0]["id"], "name": name}
        if kind == "dns" and a["action"] == "lookup":
            result["provider"] = matches[0]["providerType"]
        module.exit_json(changed=False, resource=result)
    if kind in ("dns", "certificate") and a["action"] == "lookup":
        fail("The named resource was not found in the selected organization.")
    if kind == "certificate" and a["issuer_mode"] == "none":
        fail("This issuer mode requires an existing approved certificate profile.")
    if kind == "certificate" and a["issuer_mode"] == "custom-ca" and any(not config.get(k) for k in cert_fields["custom-ca"]):
        fail("Creating a custom CA profile requires an approved certificate and private key.")
    if kind == "certificate" and a["issuer_mode"] == "venafi":
        venafi_type = config.get("venafiType")
        required_fields = ({"venafiType", "venafiBaseUrl", "venafiZone", "venafiAccessToken"} if venafi_type == "TPP"
                           else {"venafiType", "venafiBaseUrl", "venafiZoneUuid", "venafiApiKey"} if venafi_type == "Cloud"
                           else set())
        if not required_fields or any(not config.get(k) for k in required_fields):
            fail("Creating a Venafi profile requires its type and complete provider settings.")
    if ((kind == "cloud" and a["provider"] == "aws")
            or (kind == "dns" and a["provider"] == "aws" and dns_auth == "secret")) and (
            not a["aws_region"] or not a["aws_access_key"] or not a["aws_secret_key"]):
        fail("Creating an AWS credential requires a region and AWS access and secret keys.")
    if kind == "dns" and a["provider"] == "aws" and (not a["hosted_zone_id"] or not a["aws_region"]):
        fail("Creating an AWS DNS credential requires a hosted-zone ID and region.")
    if kind == "dns" and a["provider"] != "aws":
        required_fields = dns_fields[a["provider"]][0]
        if dns_auth == "workload-identity":
            required_fields = required_fields - dns_secrets
        if any(not config.get(k) for k in required_fields):
            fail("Creating this DNS credential requires complete provider settings.")
    if kind == "cloud" and a["provider"] == "aws":
        if (a["private_only"] is None or (a["vpc_mode"] == "Import" and not a["subnets"]) or not a["ip_mode"]
                or a["az_count"] is None or a["az_count"] < 1
                or any(not x["awsSubnetId"] for x in (a["subnets"] or []))
                or len({x["awsSubnetId"] for x in (a["subnets"] or [])}) != len(a["subnets"] or [])
                or (a["private_only"] and any(x["subnetType"] == "Public" for x in (a["subnets"] or [])))):
            fail("Creating an AWS credential requires IP mode, positive AZ count, an explicit consistent privateOnly setting and unique subnets for VPC import.")
    if kind == "cloud" and a["provider"] == "azure":
        if any(not config.get(k) for k in ("azureSubscriptionId", "azureClientId", "azureClientSecret", "azureTenantId", "azureLocation")):
            fail("Creating an Azure credential requires tenant, subscription, client, secret and location.")
    if kind == "cloud" and a["provider"] == "gcp":
        if not (a["gcp_service_account_file"] or a["gcp_service_account_json"]) or not config.get("region") or not config.get("azCount"):
            fail("Creating a GCP credential requires service-account JSON, region and AZ count.")
    if kind == "cloud" and a["provider"] == "ccc":
        if any(not config.get(k) for k in ("cloudCoreUser", "cloudCorePassword", "cloudCoreUrl",
                                            "cloudCorePublicNetwork", "cloudCoreRegion")):
            fail("Creating a CloudCore credential requires user, password, URL, public network and region.")
        if not config.get("applicationCredEnabled", False) and (
                not config.get("cloudCoreProject") or not config.get("cloudCoreDomain")):
            fail("CloudCore user/password authentication requires project and domain.")
        if config.get("manilaEnabled", False) and (
                not config.get("cloudCoreAvailabilityZone") or not config.get("manilaStorageType")):
            fail("CloudCore Manila requires an availability zone and storage type.")
        if config.get("cloudCoreImportNetwork", False) and not config.get("cloudCoreInternalSubnetId"):
            fail("CloudCore network import requires an internal subnet ID.")
    if module.check_mode:
        module.exit_json(changed=True, msg="The resource would be created.")
    if kind == "certificate":
        path = "/api/v1/certificate-profiles"
        body = {"name": name, "organizationId": org, "issuerMode": a["issuer_mode"],
                "trustBundle": [{"name": item["name"], "pemBundle": item["pem_bundle"]}
                                for item in (a["trust_bundle"] or [])]}
        if a["issuer_mode"] == "letsencrypt":
            body.update(acmeEmail=a["acme_email"], acmeServer=a["acme_server"])
        body.update(config)
    elif kind == "dns":
        path = "/api/v1/dnscredentials"
        body = {key: None for key in ("apiToken", "tsigKeyName", "tsigSecret", "tsigAlgorithm", "nameServer",
                                       "azureTenantId", "azureSubscriptionId", "azureResourceGroup", "azureClientId",
                                       "azureClientSecret", "gcpProject", "gcpServiceAccountJson", "authVariant",
                                       "awsRoleArn", "gcpServiceAccountEmail", "pdnsApiKey", "pdnsApiUrl",
                                       "pdnsServerId")}
        body.update(name=name, organizationId=org, providerType=a["provider"], domainFilter=a["domain"],
                    useLetsEncrypt=a["use_lets_encrypt"], accessKeyId=a["aws_access_key"],
                    secretAccessKey=a["aws_secret_key"], region=a["aws_region"],
                    hostedZoneId=a["hosted_zone_id"], authMethod=dns_auth, awsZoneType=a["zone_type"])
        body.update(config)
    elif a["provider"] == "aws":
        path = "/api/v1/aws/create"
        body = {"name": name, "organizationId": org, "awsRegion": a["aws_region"],
                "awsAccessKeyId": a["aws_access_key"], "awsSecretAccessKey": a["aws_secret_key"],
                "importedVpcId": a["vpc_id"], "vpcMode": a["vpc_mode"], "ipMode": a["ip_mode"],
                "privateOnly": a["private_only"], "subnets": a["subnets"], "azCount": a["az_count"],
                "sharedFileSystemEnabled": bool(a["efs_id"])}
        if a["efs_id"]:
            body["efsFileSystemId"] = a["efs_id"]
    elif a["provider"] in ("azure", "ccc"):
        path = "/api/v1/azure/create" if a["provider"] == "azure" else "/api/v1/cloud-core/create"
        body = {"name": name, "organizationId": org, **config}
        if a["provider"] == "ccc":
            body.setdefault("skipTlsFlag", False)
    else:
        path = "/api/v1/googlecloud/create"
        try:
            if a["gcp_service_account_json"]:
                service_account = a["gcp_service_account_json"].encode("utf-8")
            else:
                with open(a["gcp_service_account_file"], "rb") as file:
                    service_account = file.read(10 * 1024 * 1024 + 1)
            if len(service_account) > 10 * 1024 * 1024 or not isinstance(json.loads(service_account), dict):
                fail("GCP service-account file must contain a JSON object no larger than 10 MiB.")
            content = service_account.decode("utf-8")
        except (OSError, ValueError, UnicodeError):
            fail("Unable to read valid GCP service-account JSON.")
        fields = {"name": name, "organizationId": str(org),
                  "config": {"filename": "service-account.json", "mime_type": "application/json", "content": content}}
        fields.update({key: str(value).lower() if isinstance(value, bool) else str(value)
                       for key, value in config.items() if key != "subnets"})
        multipart = prepare_multipart(fields)
        if "subnets" in config:
            content_type, payload = multipart
            message = BytesParser(policy=HTTP).parsebytes(
                ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + payload)
            for subnet in config["subnets"]:
                part = MIMENonMultipart("text", "plain")
                part.set_payload(subnet.encode("utf-8"))
                part.add_header("Content-Disposition", "form-data", name="subnets")
                del part["MIME-Version"]
                message.attach(part)
            multipart = (content_type, message.as_bytes(policy=HTTP).partition(b"\r\n\r\n")[2])
        body = None
    attempted = True
    response = request("POST", path, body, multipart if kind == "cloud" and a["provider"] == "gcp" else None)
    if not isinstance(response, dict) or response.get("isError", False) is not False:
        fail("CCF rejected or did not confirm resource creation.")
    response_id = response.get("id")
    if not ((type(response_id) is int and response_id > 0) or
            (isinstance(response_id, str) and re.fullmatch(r"[1-9][0-9]*", response_id))):
        fail("CCF returned no valid created resource ID.")
    matches = inventory()
    if len(matches) != 1 or matches[0]["id"] != int(response_id):
        fail("The created resource could not be uniquely verified.")
    compatible(matches[0], created=True)
    if kind in ("dns", "cloud"):
        module.warn("CCF may not expose all creation settings; verify hidden provider configuration independently.")
    module.exit_json(changed=True, resource={"id": matches[0]["id"], "name": name})
