#!/usr/bin/python
"""Reconcile one Keycloak LDAP group mapper."""

DOCUMENTATION = r"""
---
module: keycloak_ldap_group_mapper
short_description: Reconcile a Keycloak LDAP group mapper
description:
  - Creates or updates the group mapper without removing other federation mappers.
  - Rejects ambiguous federations and conflicting mapper names.
  - Uses Keycloak's LDAP-only group membership mapping for groupOfNames entries.
options:
  api_url:
    type: str
    required: true
    description: HTTPS Keycloak base URL.
  realm:
    type: str
    required: true
    description: Realm containing the LDAP federation.
  federation_name:
    type: str
    default: shared-ldap
    description: Exact LDAP federation name.
  name:
    type: str
    default: LDAP Group Mapper
    description: Mapper name.
  groups_dn:
    type: str
    required: true
    description: LDAP groups organizational unit distinguished name.
  username:
    type: str
    required: true
    description: Keycloak administrator username in the master realm.
  password:
    type: str
    required: true
    description: Keycloak administrator password.
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
  validate_certs:
    type: bool
    default: true
    description: Validate the Keycloak TLS certificate.
"""

EXAMPLES = r"""
- name: Manage LDAP group mapping
  cldr.automation.keycloak_ldap_group_mapper:
    api_url: https://keycloak.example.com
    realm: awc
    groups_dn: ou=groups,dc=example,dc=com
    username: admin
    password: "{{ vault_keycloak_password }}"
"""

RETURN = r"""
mapper:
  description: Verified mapper component or predicted mapper in check mode.
  returned: success
  type: dict
"""

import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


PROVIDER = "group-ldap-mapper"
USER_PROVIDER = "org.keycloak.storage.UserStorageProvider"
MAPPER_PROVIDER = "org.keycloak.storage.ldap.mappers.LDAPStorageMapper"
MAX_RESPONSE = 4 * 1024 * 1024


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "realm": {"type": "str", "required": True},
            "federation_name": {"type": "str", "default": "shared-ldap"},
            "name": {"type": "str", "default": "LDAP Group Mapper"},
            "groups_dn": {"type": "str", "required": True},
            "username": {"type": "str", "required": True},
            "password": {"type": "str", "required": True, "no_log": True},
            "ca_path": {"type": "path"},
            "validate_certs": {"type": "bool", "default": True},
        },
        supports_check_mode=True,
    )
    args = module.params
    try:
        api = urlsplit(args["api_url"])
        valid_url = (api.scheme == "https" and api.hostname and not api.username and not api.password
                     and api.path in ("", "/") and not api.query and not api.fragment
                     and api.port != 0)
    except ValueError:
        valid_url = False
    if not valid_url or not re.fullmatch(r"[A-Za-z0-9._-]+", args["realm"]):
        module.fail_json(msg="Provide an HTTPS Keycloak base URL and a valid realm name.")
    for field in ("federation_name", "name", "groups_dn", "username", "password"):
        value = args[field]
        if not value or value != value.strip() or "\n" in value or "\r" in value:
            module.fail_json(msg="Provide nonempty mapper, federation, DN and authentication settings.")

    desired = {
        "groups.dn": [args["groups_dn"]],
        "group.object.classes": ["groupOfNames"],
        "membership.ldap.attribute": ["member"],
        "membership.attribute.type": ["DN"],
        "membership.user.ldap.attribute": ["dn"],
        "mode": ["LDAP_ONLY"],
        "user.groups.retrieve.strategy": ["LOAD_GROUPS_BY_MEMBER_ATTRIBUTE"],
        "mapped.group.attributes": [""],
    }
    base = args["api_url"].rstrip("/")
    write_attempted = False
    token = None

    def fail(message):
        if write_attempted:
            message += " The mapper may have changed; inspect Keycloak before retrying."
        module.fail_json(msg=message, changed=write_attempted)

    def request(method, path, body=None, form=False):
        nonlocal write_attempted
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
            data = (urlencode(body) if form else json.dumps(body)).encode("utf-8")
        if method in ("POST", "PUT", "DELETE") and not form:
            write_attempted = True
        try:
            response = open_url(
                base + path, method=method, headers=headers, data=data, timeout=20,
                validate_certs=args["validate_certs"], ca_path=args["ca_path"],
                follow_redirects="none", unredirected_headers=["Authorization"], use_netrc=False,
            )
            with response:
                status = response.getcode()
                content = response.read(MAX_RESPONSE + 1)
        except HTTPError as error:
            fail("Keycloak request failed (HTTP %s)." % error.code)
        except (URLError, OSError, ValueError):
            fail("Keycloak request failed; check connectivity and TLS.")
        expected = (200,) if method == "GET" or form else (200, 201, 204)
        if status not in expected or len(content) > MAX_RESPONSE:
            fail("Keycloak returned an invalid response.")
        if not content:
            return None
        try:
            return json.loads(content)
        except (UnicodeError, ValueError):
            fail("Keycloak returned invalid JSON.")

    login = request("POST", "/realms/master/protocol/openid-connect/token", {
        "client_id": "admin-cli", "grant_type": "password",
        "username": args["username"], "password": args["password"],
    }, form=True)
    if not isinstance(login, dict) or not isinstance(login.get("access_token"), str) or not login["access_token"]:
        fail("Keycloak did not return an administrator token.")
    token = login["access_token"]
    path = "/admin/realms/%s/components" % quote(args["realm"], safe="")

    def components(query):
        result = request("GET", path + "?" + urlencode(query))
        if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
            fail("Keycloak returned invalid component inventory.")
        return result

    federations = [item for item in components({"type": USER_PROVIDER, "name": args["federation_name"]})
                   if item.get("name") == args["federation_name"]]
    if (len(federations) != 1 or federations[0].get("providerId") != "ldap"
            or federations[0].get("providerType") != USER_PROVIDER
            or not isinstance(federations[0].get("id"), str) or not federations[0]["id"]):
        fail("Expected exactly one valid LDAP federation with the requested name.")
    federation_id = federations[0]["id"]

    def find_mapper():
        matches = [item for item in components({"parent": federation_id}) if item.get("name") == args["name"]]
        if len(matches) > 1:
            fail("Multiple LDAP group mappers have the requested name.")
        if matches and (matches[0].get("providerId") != PROVIDER
                        or matches[0].get("providerType") != MAPPER_PROVIDER
                        or matches[0].get("parentId") != federation_id
                        or not isinstance(matches[0].get("id"), str) or not matches[0]["id"]
                        or not isinstance(matches[0].get("config"), dict)):
            fail("The existing mapper conflicts with the requested LDAP group mapper.")
        return matches[0] if matches else None

    existing = find_mapper()
    if existing and all(existing["config"].get(key) == value for key, value in desired.items()):
        module.exit_json(changed=False, mapper=existing)
    payload = dict(existing or {})
    payload.update(name=args["name"], providerId=PROVIDER, providerType=MAPPER_PROVIDER, parentId=federation_id)
    payload["config"] = dict(existing["config"] if existing else {}, **desired)
    if module.check_mode:
        module.exit_json(changed=True, mapper=payload)

    if existing:
        request("PUT", path + "/" + quote(existing["id"], safe=""), payload)
    else:
        request("POST", path, payload)
    for attempt in range(3):
        actual = find_mapper()
        if actual and all(actual["config"].get(key) == value for key, value in desired.items()):
            module.exit_json(changed=True, mapper=actual)
        if attempt < 2:
            time.sleep(1)
    fail("The LDAP group mapper change could not be verified.")


if __name__ == "__main__":
    main()
