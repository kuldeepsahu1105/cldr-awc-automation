#!/usr/bin/python
"""Inventory and additively grant roles for the engines of an AWC deployment."""

DOCUMENTATION = r"""
---
module: awc_deployment_roles
short_description: Inventory or grant AWC roles associated with a deployment
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Resolves every engine and role scope associated with an exact deployed blueprint.
  - Applies only additive user/group memberships and rechecks deployment identity before writing.
options:
  api_url:
    type: str
    required: true
    description: HTTPS origin of the AWC Console.
  token:
    type: str
    description: Existing AWC bearer token.
  client_id:
    type: str
    description: Existing AWC access-key client ID.
  client_secret:
    type: str
    description: Existing AWC access-key client secret.
  admin_username:
    type: str
    description: AWC admin username for SSO authentication.
  admin_password:
    type: str
    description: AWC admin password; SSO authentication provisions a new access key.
  access_key_description:
    type: str
    default: Ansible automation key
    description: Description recorded for credentials created during admin SSO authentication.
  ca_path:
    type: path
    description: Trusted CA bundle on the controller.
  deployment_name:
    type: str
    required: true
    description: Exact service_name of the deployed blueprint.
  blueprint_key:
    type: str
    required: true
    description: Key used for blueprint-specific role policy overrides.
  role_policy:
    type: dict
    description: Optional application role policy. Unconfigured values use the reference defaults.
  apply:
    type: bool
    default: false
    description: Add configured user and group memberships to matching roles.
  validate_only:
    type: bool
    default: false
    description: Validate the policy locally without contacting AWC.
  wait_timeout:
    type: int
    default: 0
    description: Maximum seconds to wait for associated engines and role scopes to become ready.
  poll_interval:
    type: int
    default: 5
    description: Seconds between readiness checks.
"""

EXAMPLES = r"""
- name: Add application role memberships after deployment is ready
  cldr.automation.awc_deployment_roles:
    api_url: https://console.example.com
    token: "{{ awc_token }}"
    deployment_name: analytics
    blueprint_key: cdf
    role_policy:
      admin:
        users: [admin]
        groups: [admins]
        roles: [cdf-admin]
      nonadmin:
        groups: [cdp-users]
        roles: [cdf-user]
    apply: true
"""

RETURN = r"""
deployment_role_inventory:
  description: Roles and membership changes associated with the deployment's engines.
  returned: On success.
  type: dict
"""

import re
import time
from copy import deepcopy
from urllib.parse import urlencode, quote

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApi, AwcApiError


ROLE_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
DEFAULT_RULES = {
    "admin": {
        "users": ["admin"],
        "groups": ["admins"],
        "roles": [
            "cair-registry-admin", "cai-registry-admin", "cde-admin", "cle-admin",
            "admin", "authz-role-admin", "cdf-admin", "cdf-deployment-admin", "cdf-flow-admin",
        ],
    },
    "nonadmin": {
        "users": [],
        "groups": ["cdp-users"],
        "roles": [
            "cair-registry-user", "cai-registry-user", "cde-user", "user",
            "authz-role-user", "cdf-user", "ai-user", "observer",
        ],
    },
}


class ReadinessPending(Exception):
    pass


def _validate_rules(rules):
    for audience in ("admin", "nonadmin"):
        for kind in ("users", "groups", "roles"):
            values = rules[audience][kind]
            if not isinstance(values, list) or any(
                not isinstance(value, str)
                or not value
                or len(value) > 255
                or value.strip() != value
                or any(ord(char) < 32 or ord(char) == 127 for char in value)
                for value in values
            ) or len(values) != len(set(values)):
                raise ValueError("invalid or duplicate application role policy entry")
            if kind == "roles" and any(
                len(value) > 63 or not ROLE_LABEL.fullmatch(value) for value in values
            ):
                raise ValueError("application role names must be lowercase DNS labels")
    admin_roles = set(rules["admin"]["roles"])
    admin_members = {
        (kind, member)
        for kind in ("users", "groups")
        for member in rules["admin"][kind]
    }
    for role in rules["nonadmin"]["roles"]:
        if role in admin_roles or role == "admin" or role.endswith("-admin"):
            raise ValueError("admin and nonadmin role policies must remain separate")
    for kind in ("users", "groups"):
        if set(rules["nonadmin"][kind]) & {member for member_kind, member in admin_members if member_kind == kind}:
            raise ValueError("admin and nonadmin member policies must remain separate")


def _merge_rules(base, overlay):
    result = deepcopy(base)
    if not isinstance(overlay, dict):
        raise ValueError("role policy rules must be an object")
    unknown = set(overlay) - {"admin", "nonadmin"}
    if unknown:
        raise ValueError("role policy contains unknown audience keys")
    for audience, values in overlay.items():
        if not isinstance(values, dict) or set(values) - {"users", "groups", "roles"}:
            raise ValueError("role policy audience must contain only users, groups and roles")
        for key, value in values.items():
            result[audience][key] = value
    _validate_rules(result)
    return result


def _parse_policy(value):
    policy = {
        "base": deepcopy(DEFAULT_RULES),
        "blueprints": {},
        "engines": {},
        "instances": {},
    }
    if value is None:
        return policy
    if not isinstance(value, dict):
        raise ValueError("role_policy must be an object")
    allowed = {"admin", "nonadmin", "blueprints", "engines", "instances"}
    if set(value) - allowed:
        raise ValueError("role_policy contains unknown keys")
    policy["base"] = _merge_rules(policy["base"], {key: value[key] for key in ("admin", "nonadmin") if key in value})
    for scope in ("blueprints", "engines", "instances"):
        entries = value.get(scope, {})
        if not isinstance(entries, dict):
            raise ValueError("role_policy.%s must be an object" % scope)
        for name, rules in entries.items():
            if (
                not isinstance(name, str) or not name or name.strip() != name
                or any(ord(char) < 32 or ord(char) == 127 for char in name)
            ):
                raise ValueError("role policy overrides require exact non-empty names")
            _merge_rules(policy["base"], rules)
            policy[scope][name] = rules
    return policy


def _api_list(api, path):
    result, items, expected = [], [], None
    for _ in range(100):
        query = urlencode({"limit": 100, "offset": len(items)})
        _, response = api.request("GET", path + ("&" if "?" in path else "?") + query)
        batch, pagination = response.get("data"), response.get("pagination")
        if (
            not isinstance(batch, list)
            or not isinstance(pagination, dict)
            or type(pagination.get("offset")) is not int
            or pagination["offset"] != len(items)
            or type(pagination.get("limit")) is not int
            or pagination["limit"] < 1
            or type(pagination.get("total")) is not int
            or pagination["total"] < len(items)
            or (expected is not None and pagination["total"] != expected)
            or len(batch) > pagination["limit"]
            or len(items) + len(batch) > pagination["total"]
            or (not batch and len(items) < pagination["total"])
        ):
            raise AwcApiError("AWC returned incomplete or inconsistent paginated inventory.")
        expected = pagination["total"]
        items.extend(batch)
        if len(items) == expected:
            return items
    raise AwcApiError("AWC inventory exceeded the safe pagination limit.")


def _deployment_id(api, name):
    items = _api_list(api, "/api/v1/console/blueprint-deployments")
    matches = [item for item in items if item.get("service_name") == name]
    if len(matches) != 1 or type(matches[0].get("blueprint_deployment_id")) is not int:
        raise AwcApiError("The exact deployed blueprint is missing or ambiguous.")
    if matches[0].get("status") != "deployed":
        raise AwcApiError("The blueprint is not in deployed status; role assignment was not attempted.")
    return matches[0]["blueprint_deployment_id"]


def _ready_engines(api, deployment_id):
    items = _api_list(api, "/api/v1/console/engine-deployments")
    selected = []
    for engine in items:
        parents = engine.get("blueprints")
        if not isinstance(parents, list):
            raise AwcApiError("AWC returned invalid engine-to-blueprint associations.")
        if not any(
            isinstance(parent, dict) and parent.get("blueprint_deployment_id") == deployment_id
            for parent in parents
        ):
            continue
        if type(engine.get("engine_deployment_id")) is not int or engine["engine_deployment_id"] <= 0:
            raise AwcApiError("AWC returned an invalid engine deployment identity.")
        if not isinstance(engine.get("instance_name"), str) or not engine["instance_name"]:
            raise AwcApiError("AWC returned an invalid engine instance name.")
        if engine.get("status") in ("not_started", "deploying", "upgrading"):
            raise ReadinessPending("engine deployment is still in progress")
        if engine.get("status") != "deployed":
            raise AwcApiError("An associated engine is not deployed; inspect its Console status.")
        engine_type, scope = engine.get("engine_type"), engine.get("role_scope")
        if not isinstance(engine_type, str) or not ROLE_LABEL.fullmatch(engine_type):
            raise AwcApiError("AWC returned a missing or invalid engine type.")
        if not isinstance(scope, str) or not scope:
            raise ReadinessPending("engine role scope is not yet available")
        if not ROLE_LABEL.fullmatch(scope) or scope == "platform":
            raise AwcApiError("AWC returned an invalid or platform role scope; no role grants were attempted.")
        selected.append(engine)
    if not selected:
        raise ReadinessPending("the deployed blueprint has no associated engines yet")
    return selected


def _wait_for_engines(api, name, deployment_id, timeout, interval):
    deadline = time.monotonic() + timeout
    while True:
        current_id = _deployment_id(api, name)
        if current_id != deployment_id:
            raise AwcApiError("The blueprint changed during role readiness checks.")
        try:
            return _ready_engines(api, deployment_id)
        except ReadinessPending:
            if timeout == 0 or time.monotonic() >= deadline:
                raise AwcApiError("Associated engines or role scopes are not ready; rerun role reconciliation.")
            time.sleep(min(interval, max(0, deadline - time.monotonic())))


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "client_id": {"type": "str", "no_log": True},
            "client_secret": {"type": "str", "no_log": True},
            "admin_username": {"type": "str", "no_log": True},
            "admin_password": {"type": "str", "no_log": True},
            "access_key_description": {"type": "str", "default": "Ansible automation key"},
            "ca_path": {"type": "path"},
            "deployment_name": {"type": "str", "required": True},
            "blueprint_key": {"type": "str", "required": True},
            "role_policy": {"type": "dict"},
            "apply": {"type": "bool", "default": False},
            "validate_only": {"type": "bool", "default": False},
            "wait_timeout": {"type": "int", "default": 0},
            "poll_interval": {"type": "int", "default": 5},
        },
        supports_check_mode=True,
    )
    args = module.params
    if not args["deployment_name"].strip() or not args["blueprint_key"].strip():
        module.fail_json(msg="deployment_name and blueprint_key must be non-empty.")
    if args["wait_timeout"] < 0 or args["poll_interval"] < 1:
        module.fail_json(msg="wait_timeout cannot be negative and poll_interval must be positive.")
    if module.check_mode and not args["token"] and not args["client_id"]:
        module.fail_json(msg="Check mode cannot provision the AWC access key required for admin SSO.")
    api = None
    try:
        policy = _parse_policy(args["role_policy"])
        if args["validate_only"]:
            module.exit_json(changed=False, msg="Application role policy is valid.")
        api = AwcApi(module)
        api.authenticate()
        deployment_id = _deployment_id(api, args["deployment_name"])
        engines = _wait_for_engines(
            api,
            args["deployment_name"],
            deployment_id,
            args["wait_timeout"],
            args["poll_interval"],
        )
        report_engines, pending_grants = [], []
        for engine in engines:
            rules = _merge_rules(policy["base"], policy["blueprints"].get(args["blueprint_key"], {}))
            rules = _merge_rules(rules, policy["engines"].get(engine["engine_type"], {}))
            rules = _merge_rules(rules, policy["instances"].get(engine["instance_name"], {}))
            roles = _api_list(
                api,
                "/api/v1/auth/roles?" + urlencode({"scope": engine["role_scope"]}),
            )
            role_names = set()
            for role in roles:
                if (
                    not isinstance(role, dict)
                    or not isinstance(role.get("id"), str)
                    or not role["id"]
                    or role.get("scope") != engine["role_scope"]
                    or not isinstance(role.get("name"), str)
                    or not ROLE_LABEL.fullmatch(role["name"])
                    or role["name"] in role_names
                ):
                    module.fail_json(
                        msg="AWC returned invalid, duplicate, or wrong-scope role inventory.",
                        changed=api.access_key_created,
                    )
                role_names.add(role["name"])
            required_names = set()
            for scope, key in (
                ("blueprints", args["blueprint_key"]),
                ("engines", engine["engine_type"]),
                ("instances", engine["instance_name"]),
            ):
                override = policy[scope].get(key, {})
                for audience in ("admin", "nonadmin"):
                    required_names.update(override.get(audience, {}).get("roles", []))
            missing = required_names - role_names
            if missing:
                module.fail_json(
                    msg="A configured application role is not available in the engine's role scope.",
                    changed=api.access_key_created,
                )
            grants = []
            for role in roles:
                role_name = role["name"]
                audience = (
                    "admin" if role_name in rules["admin"]["roles"]
                    else "nonadmin" if role_name in rules["nonadmin"]["roles"]
                    else None
                )
                if audience is not None:
                    for member_type, key in (("user", "users"), ("group", "groups")):
                        for member_id in rules[audience][key]:
                            grants.append({
                                "role_name": role_name,
                                "audience": audience,
                                "member_type": member_type,
                                "member_id": member_id,
                                "verified": False,
                            })
                            pending_grants.append((engine, role, member_type, member_id))
            report_engines.append({
                "engine_deployment_id": engine["engine_deployment_id"],
                "instance_name": engine["instance_name"],
                "engine_type": engine["engine_type"],
                "role_scope": engine["role_scope"],
                "roles": [{"id": role["id"], "name": role["name"]} for role in roles],
                "grants": grants,
            })

        if args["apply"] and not module.check_mode and pending_grants:
            if _deployment_id(api, args["deployment_name"]) != deployment_id:
                module.fail_json(
                    msg="Deployment identity changed before role assignment; no grants were attempted.",
                    changed=api.access_key_created,
                )
            current_engines = _ready_engines(api, deployment_id)
            identities = {
                (item["engine_deployment_id"], item["instance_name"], item["engine_type"], item["role_scope"])
                for item in current_engines
            }
            expected = {
                (item["engine_deployment_id"], item["instance_name"], item["engine_type"], item["role_scope"])
                for item in engines
            }
            if identities != expected:
                module.fail_json(
                    msg="Associated engine identities changed before role assignment; no grants were attempted.",
                    changed=api.access_key_created,
                )
            for engine, role, member_type, member_id in pending_grants:
                path = "/api/v1/auth/roles/%s/members?%s" % (
                    quote(role["id"], safe=""),
                    urlencode({"scope": engine["role_scope"]}),
                )
                try:
                    _, result = api.request(
                        "POST",
                        path,
                        {"member_type": member_type, "member_id": member_id},
                        statuses=(201,),
                    )
                except AwcApiError:
                    module.fail_json(
                        msg="Role assignment may be partially applied; rerun to safely reconcile memberships.",
                        changed=True,
                    )
                if (
                    not isinstance(result.get("id"), str)
                    or not result["id"]
                    or result.get("member_type") != member_type
                    or result.get("member_id") != member_id
                ):
                    module.fail_json(
                        msg="Role membership response did not verify the requested principal; rerun safely.",
                        changed=True,
                    )
                for item in report_engines:
                    if item["engine_deployment_id"] == engine["engine_deployment_id"]:
                        for grant in item["grants"]:
                            if (
                                grant["role_name"] == role["name"]
                                and grant["member_type"] == member_type
                                and grant["member_id"] == member_id
                            ):
                                grant["verified"] = True
                                break

        planned = args["apply"] and module.check_mode and bool(pending_grants)
        changed = (args["apply"] and not module.check_mode and bool(pending_grants)) or api.access_key_created
        message = (
            "AWC deployment roles inventoried and configured memberships reconciled."
            if args["apply"] and not module.check_mode
            else "AWC deployment roles inventoried; no memberships were changed."
        )
        if api.access_key_created:
            message += " Admin SSO authentication created an AWC access key; manage its lifecycle in AWC."
        module.exit_json(
            changed=changed,
            planned=planned,
            msg=message,
            deployment_role_inventory={
                "blueprint_deployment_id": deployment_id,
                "deployment": args["deployment_name"],
                "apply_requested": args["apply"],
                "complete": True,
                "engines": report_engines,
            },
        )
    except (AwcApiError, ValueError) as error:
        module.fail_json(msg=str(error), changed=bool(api and api.access_key_created))


if __name__ == "__main__":
    main()
