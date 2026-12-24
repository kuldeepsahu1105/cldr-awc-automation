#!/usr/bin/python
"""Create an AWC SAML configuration backed by LDAP."""

DOCUMENTATION = r"""
---
module: awc_sso_configuration
short_description: Create an AWC SAML and LDAP SSO configuration
description:
  - Authenticates to the AWC Console, tests LDAP and SAML, and creates a configuration.
  - Existing named configurations are reused, not updated; their bind password cannot be verified.
  - Fails closed if the configuration listing cannot be understood.
options:
  api_url:
    type: str
    required: true
    description: HTTPS origin of the Console.
  admin_username:
    type: str
    required: true
    description: Console administrator username.
  admin_password:
    type: str
    required: true
    description: Console administrator password.
  ca_path:
    type: path
    description: CA bundle for Console and metadata HTTPS requests.
  login_allowed_origins:
    type: list
    elements: str
    description:
      - Additional trusted HTTPS origins for the administrator login redirect.
      - The Console origin is always permitted. Origins must not include paths or query strings.
      - Administrator credentials are sent to the selected origin, so only allow trusted hosts.
  ldap_ca_path:
    type: path
    required: true
    description: LDAP CA certificate PEM file.
  metadata_xml:
    type: str
    description: SAML identity provider metadata; takes precedence over metadata_url.
  metadata_url:
    type: str
    description: HTTPS identity provider metadata URL.
  configuration:
    type: dict
    required: true
    description: Name, SAML options and LDAP options for the configuration.
author:
  - CCF and AWC automation contributors
"""

EXAMPLES = r"""
- name: Configure SSO with an explicitly trusted login origin
  cldr.automation.awc_sso_configuration:
    api_url: https://console.example.com
    login_allowed_origins:
      - https://identity.example.com
    admin_username: "{{ awc_admin_username }}"
    admin_password: "{{ awc_admin_password }}"
    ldap_ca_path: /path/to/ldap-ca.pem
    metadata_xml: "{{ saml_metadata }}"
    configuration: "{{ awc_sso_configuration }}"
"""

import base64
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


class SsoError(Exception):
    pass


class SsoCreateUncertain(SsoError):
    pass


LIMIT = 8 * 1024 * 1024
ENDPOINT = "/api/v0/auth/sso-configurations"


def https_url(url, origin=False):
    try:
        p = urlsplit(url)
        return bool(
            p.scheme == "https" and p.hostname and not p.username and not p.password
            and not p.fragment and (not origin or (p.path in ("", "/") and not p.query))
            and (p.port is None or 0 < p.port < 65536)
        )
    except (ValueError, TypeError):
        return False


def request(url, method="GET", body=None, headers=None, ca_path=None):
    headers = dict(headers or {})
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    try:
        response = open_url(
            url, method=method, data=data, headers=headers, timeout=60,
            validate_certs=True, ca_path=ca_path, follow_redirects="none",
            unredirected_headers=["Authorization", "Cookie"], use_netrc=False,
        )
        with response:
            status, response_headers, content = response.getcode(), response.headers, response.read(LIMIT + 1)
    except HTTPError as exc:
        status, response_headers, content = exc.code, exc.headers, b""
    except (URLError, OSError, ValueError):
        raise SsoError("Request failed; check connectivity and TLS.") from None
    if len(content) > LIMIT:
        raise SsoError("Server returned an oversized response.")
    return status, response_headers, content


def api_json(base, path, method, cookie, ca_path, body=None, statuses=(200,)):
    status, _, content = request(
        base + path, method, body, {"Cookie": "hadoop-jwt=" + cookie, "Accept": "application/json"}, ca_path
    )
    if status not in statuses:
        raise SsoError("AWC API request failed with HTTP %d." % status)
    try:
        return json.loads(content)
    except (ValueError, UnicodeError):
        raise SsoError("AWC returned invalid JSON.") from None


def origin_tuple(url):
    parsed = urlsplit(url)
    return parsed.hostname, parsed.port or 443


def login(base, username, password, ca_path, allowed_origins=None):
    allowed = {origin_tuple(base)}
    for origin in allowed_origins or []:
        if not https_url(origin, origin=True):
            raise SsoError("Each allowed login origin must be an HTTPS origin without a path or query.")
        allowed.add(origin_tuple(origin))
    status, headers, _ = request(base + "/", ca_path=ca_path)
    location = headers.get("Location")
    if status not in (301, 302, 303, 307, 308) or not location:
        raise SsoError("AWC did not provide the expected login redirect.")
    url = urljoin(base + "/", location)
    try:
        if not https_url(url) or origin_tuple(url) not in allowed:
            raise SsoError("AWC login redirect must use the Console origin or an explicitly allowed HTTPS origin.")
    except ValueError:
        raise SsoError("AWC provided an invalid login redirect.") from None
    credentials = base64.b64encode((username + ":" + password).encode()).decode("ascii")
    status, headers, _ = request(url, "POST", headers={"Authorization": "Basic " + credentials}, ca_path=ca_path)
    cookies = headers.get_all("Set-Cookie") or []
    for header in cookies:
        match = re.search(r"(?:^|;\s*)hadoop-jwt=([^;\s]+)", header)
        if match and status in (200, 301, 302, 303):
            return match.group(1)
    raise SsoError("AWC login did not return a session cookie.")


def configurations(value):
    if isinstance(value, list):
        items = value
    elif isinstance(value, dict) and isinstance(value.get("data"), list):
        items = value["data"]
        pagination = value.get("pagination")
        if pagination is not None:
            if not isinstance(pagination, dict) or type(pagination.get("total")) is not int:
                raise SsoError("Cannot verify the complete SSO configuration listing.")
            if pagination["total"] != len(items) or pagination.get("offset", 0) != 0:
                raise SsoError("SSO configuration listing is incomplete; refusing to create.")
        if value.get("next") or value.get("next_page"):
            raise SsoError("SSO configuration listing is incomplete; refusing to create.")
    else:
        raise SsoError("Unrecognized SSO configuration listing; refusing to create.")
    if any(not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in items):
        raise SsoError("Invalid SSO configuration listing; refusing to create.")
    return items


def run(args, check_mode=False):
    base = args["api_url"].rstrip("/")
    if not https_url(base, origin=True):
        raise SsoError("api_url must be an HTTPS Console origin.")
    config = args["configuration"]
    saml = config.get("saml_config")
    ldap = config.get("ldap_config")
    if not isinstance(saml, dict) or not isinstance(ldap, dict):
        raise SsoError("configuration must include saml_config and ldap_config mappings.")
    required_ldap = ("ldap_url", "ldap_bind_dn", "ldap_bind_password", "user_search_base",
                     "user_search_filter", "group_search_base", "group_search_filter", "email_attribute")
    required_saml = ("gateway_url", "username_attribute", "groups_attribute")
    if (not isinstance(config.get("name"), str) or not config["name"].strip()
            or any(not isinstance(ldap.get(key), str) or not ldap[key].strip() for key in required_ldap)
            or any(not isinstance(saml.get(key), str) or not saml[key].strip() for key in required_saml)
            or not args["admin_username"] or not args["admin_password"]):
        raise SsoError("SSO name, administrator credentials, and LDAP/SAML settings are required.")
    try:
        ldap_url = urlsplit(ldap["ldap_url"])
        if (ldap_url.scheme not in ("ldap", "ldaps") or not ldap_url.hostname
                or ldap_url.username or ldap_url.password or ldap_url.query or ldap_url.fragment
                or ldap_url.path not in ("", "/") or (ldap_url.port is not None and ldap_url.port < 1)):
            raise SsoError("ldap_url must be an LDAP or LDAPS origin.")
    except ValueError:
        raise SsoError("ldap_url must be an LDAP or LDAPS origin.") from None
    if not https_url(saml["gateway_url"], origin=True):
        raise SsoError("SAML gateway_url must be an HTTPS origin.")
    if (type(saml.get("authn_requests_signed")) is not bool
            or type(saml.get("want_assertions_signed")) is not bool
            or type(saml.get("max_auth_lifetime")) is not int or saml["max_auth_lifetime"] < 1):
        raise SsoError("SAML signing flags and positive max_auth_lifetime are required.")
    if not args.get("metadata_xml") and not https_url(args.get("metadata_url") or ""):
        raise SsoError("Provide SAML metadata XML or an HTTPS metadata_url.")
    try:
        with open(args["ldap_ca_path"], encoding="utf-8") as file:
            cert = file.read(LIMIT + 1)
    except (OSError, UnicodeError):
        raise SsoError("Cannot read the LDAP CA certificate.") from None
    if len(cert) > LIMIT or "-----BEGIN CERTIFICATE-----" not in cert or "-----END CERTIFICATE-----" not in cert:
        raise SsoError("LDAP CA certificate must be a nonempty PEM certificate.")
    cookie = login(base, args["admin_username"], args["admin_password"], args.get("ca_path"),
                   args.get("login_allowed_origins"))
    listing = configurations(api_json(base, ENDPOINT, "GET", cookie, args.get("ca_path")))
    matches = [item for item in listing if item["name"] == config["name"]]
    if len(matches) > 1:
        raise SsoError("Multiple SSO configurations have the requested name.")
    if matches:
        # A list response need not contain the full configuration or the write-only password.
        return False, "Named SSO configuration already exists; settings and bind password were not verified."
    if check_mode:
        return True, "SSO configuration would be tested and created."
    metadata = args.get("metadata_xml") or ""
    if not metadata:
        url = args.get("metadata_url") or ""
        status, _, content = request(url, ca_path=args.get("ca_path"))
        if status != 200:
            raise SsoError("SAML metadata request failed with HTTP %d." % status)
        try:
            metadata = content.decode("utf-8")
        except UnicodeError:
            raise SsoError("SAML metadata is not UTF-8.") from None
    if not metadata.strip():
        raise SsoError("SAML metadata must not be empty.")
    ldap_body = dict(ldap, ca_cert=cert)
    saml_body = dict(saml, idp_metadata_xml=metadata)
    ldap_test = {key: ldap_body[key] for key in ("ldap_url", "ca_cert", "ldap_bind_dn", "ldap_bind_password")}
    for suffix, payload in (("test-ldap", ldap_test), ("test-saml", {"idp_metadata_xml": metadata})):
        result = api_json(base, ENDPOINT + "/" + suffix, "POST", cookie, args.get("ca_path"), payload)
        if not isinstance(result, dict) or result.get("success") is not True:
            raise SsoError("AWC %s validation failed." % suffix)
    body = {"name": config["name"], "provider_type": "saml", "enabled": True, "is_default": True,
            "saml_config": saml_body, "ldap_config": ldap_body}
    try:
        result = api_json(base, ENDPOINT, "POST", cookie, args.get("ca_path"), body, statuses=(200, 201))
        if (not isinstance(result, dict) or type(result.get("id")) not in (int, str) or not result["id"]
                or result.get("name") != config["name"]):
            raise SsoError("AWC did not confirm the requested configuration.")
    except Exception:
        raise SsoCreateUncertain(
            "SSO creation may have reached AWC. Inspect the Console before retrying; no automatic retry was made."
        ) from None
    return True, "SSO configuration created."


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "admin_username": {"type": "str", "required": True, "no_log": True},
            "admin_password": {"type": "str", "required": True, "no_log": True},
            "ca_path": {"type": "path"},
            "login_allowed_origins": {"type": "list", "elements": "str", "default": []},
            "ldap_ca_path": {"type": "path", "required": True},
            "metadata_xml": {"type": "str", "no_log": True},
            "metadata_url": {"type": "str", "no_log": True},
            "configuration": {"type": "dict", "required": True, "no_log": True},
        },
        supports_check_mode=True,
    )
    try:
        changed, msg = run(module.params, module.check_mode)
        module.exit_json(changed=changed, msg=msg)
    except SsoCreateUncertain as exc:
        module.fail_json(msg=str(exc), changed=True)
    except SsoError as exc:
        module.fail_json(msg=str(exc))
    except Exception:
        module.fail_json(msg="SSO configuration failed unexpectedly; check the Console before retrying.")


if __name__ == "__main__":
    main()
