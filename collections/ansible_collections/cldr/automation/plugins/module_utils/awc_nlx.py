"""Read-only planning helpers for AWC Workspaces and Maui deployments."""

import math
from urllib.parse import urlencode

from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApiError, AwcApiStatusError
from ansible_collections.cldr.automation.plugins.module_utils.awc_sizing import quantity


def inventory(api, path, fallback_404=None):
    items = []
    total = None
    for _ in range(100):
        try:
            _, page = api.request("GET", path + "?" + urlencode({"limit": 100, "offset": len(items)}))
        except AwcApiStatusError as error:
            if fallback_404 and not items and error.status == 404:
                return inventory(api, fallback_404)
            raise
        batch, pagination = page.get("data"), page.get("pagination")
        if (not isinstance(batch, list) or not isinstance(pagination, dict)
                or type(pagination.get("total")) is not int
                or pagination["total"] < 0 or pagination.get("offset") != len(items)
                or (total is not None and pagination["total"] != total)
                or len(batch) > 100 or len(items) + len(batch) > pagination["total"]
                or (not batch and len(items) < pagination["total"])
                or any(not isinstance(item, dict) for item in batch)):
            raise AwcApiError("AWC returned incomplete or inconsistent inventory.")
        total = pagination["total"]
        items.extend(batch)
        if len(items) == total:
            return items
    raise AwcApiError("AWC inventory exceeded the safe pagination limit.")


def platform_blueprint(api, kind):
    names = {"workspaces": {"workspaces", "workspace", "awc-workspaces"}, "maui": {"maui"}}[kind]
    entries = inventory(api, "/api/v1/console/platform-blueprints",
                        fallback_404="/api/v1/console/blueprints")
    matches = [item for item in entries if str(item.get("name", "")).lower() in names]
    if len(matches) != 1 or type(matches[0].get("blueprint_id")) is not int or matches[0]["blueprint_id"] < 1:
        raise AwcApiError("AWC platform registry does not contain one deployable %s blueprint." % kind)
    entry = matches[0]
    _, blueprint = api.request("GET", "/api/v1/console/blueprints/%d" % entry["blueprint_id"])
    versions = blueprint.get("versions")
    latest = blueprint.get("latest_version")
    if (blueprint.get("blueprint_id") != entry["blueprint_id"]
            or not isinstance(blueprint.get("name"), str)
            or not isinstance(latest, str) or not latest
            or not isinstance(versions, list)):
        raise AwcApiError("AWC returned invalid platform blueprint version metadata.")
    selected = [version for version in versions if isinstance(version, dict) and version.get("version") == latest]
    if (len(selected) != 1 or type(selected[0].get("blueprint_version_id")) is not int
            or selected[0]["blueprint_version_id"] <= 0):
        raise AwcApiError("AWC returned missing or ambiguous latest platform blueprint version.")
    version_id = selected[0]["blueprint_version_id"]
    _, detail = api.request(
        "GET", "/api/v1/console/blueprints/%d/versions/%d" % (entry["blueprint_id"], version_id),
    )
    if (detail.get("blueprint_id") != entry["blueprint_id"]
            or detail.get("blueprint_version_id") != version_id
            or not isinstance(detail.get("engines"), list)
            or not isinstance(detail.get("hardware_tiers"), list)):
        raise AwcApiError("AWC returned inconsistent platform blueprint details.")
    return entry, blueprint, detail


def workspace_reuse(api, detail, deployment_id):
    if type(deployment_id) is not int or deployment_id <= 0:
        raise AwcApiError("A deployed Workspaces blueprint is required before planning Maui.")
    engines = inventory(api, "/api/v1/console/engine-deployments")
    owned = {}
    for engine in engines:
        refs = engine.get("blueprints")
        if isinstance(refs, list) and any(isinstance(ref, dict) and ref.get("blueprint_deployment_id") == deployment_id
                                          for ref in refs):
            engine_id = engine.get("engine_deployment_id")
            if type(engine_id) is not int or engine_id <= 0 or engine_id in owned:
                raise AwcApiError("Workspaces engine inventory is invalid or ambiguous.")
            owned[engine_id] = engine
    _, result = api.request(
        "GET", "/api/v1/console/blueprints/%d/versions/%d/reuse-candidates" %
        (detail["blueprint_id"], detail["blueprint_version_id"]),
    )
    slots = result.get("instances")
    if not isinstance(slots, list):
        raise AwcApiError("AWC returned invalid Maui reuse candidates.")
    choices = {}
    candidate_by_slot = {}
    for slot in slots:
        if (not isinstance(slot, dict) or not isinstance(slot.get("instance_name"), str)
                or not slot["instance_name"] or slot["instance_name"] in candidate_by_slot
                or not isinstance(slot.get("candidates"), list)):
            raise AwcApiError("AWC returned invalid or duplicate Maui dependency slots.")
        name = slot["instance_name"]
        candidates = slot["candidates"]
        candidate_by_slot[name] = candidates
        eligible = [item for item in candidates if isinstance(item, dict)
                    and item.get("engine_deployment_id") in owned and item.get("eligible") is True
                    and item.get("status") == "deployed"]
        if len(eligible) > 1:
            raise AwcApiError("Multiple Workspaces engines match Maui slot %s; select a dependency explicitly." % name)
        if eligible:
            choices[name] = eligible[0]
    processed = set()
    while set(choices) - processed:
        name = next(iter(set(choices) - processed))
        candidate = choices[name]
        processed.add(name)
        wired = candidate.get("wired_dependencies", [])
        if not isinstance(wired, list):
            raise AwcApiError("AWC returned invalid wired dependency metadata.")
        for dependency in wired:
            if not isinstance(dependency, dict):
                raise AwcApiError("AWC returned invalid wired dependency metadata.")
            dep_name, dep_id = dependency.get("instance_name"), dependency.get("engine_deployment_id")
            matches = [item for item in candidate_by_slot.get(dep_name, [])
                       if isinstance(item, dict) and item.get("engine_deployment_id") == dep_id
                       and item.get("eligible") is True and item.get("status") == "deployed"]
            if len(matches) != 1 or (dep_name in choices and choices[dep_name]["engine_deployment_id"] != dep_id):
                raise AwcApiError("Maui has an unavailable or conflicting wired dependency.")
            choices[dep_name] = matches[0]
    workspace_ids = {key for key, engine in owned.items()
                     if engine.get("engine_type") in ("awc-workspaces", "workspaces")}
    if not workspace_ids or not any(item["engine_deployment_id"] in workspace_ids for item in choices.values()):
        raise AwcApiError("No compatible, ready Workspaces engine is available to Maui.")
    return [{"instance_name": name, "engine_deployment_id": item["engine_deployment_id"]}
            for name, item in sorted(choices.items())]


def make_topology(detail, tier_name, master_flavor, worker_flavor, bastion_flavor, reused, kind):
    tiers = [tier for tier in detail["hardware_tiers"]
             if isinstance(tier, dict) and tier.get("name") == tier_name]
    if len(tiers) != 1 or not isinstance(tiers[0].get("cluster"), dict):
        raise AwcApiError("The selected platform hardware tier is unavailable or ambiguous.")
    groups = tiers[0]["cluster"].get("node_groups")
    if not isinstance(groups, list):
        raise AwcApiError("The selected platform hardware tier has no node groups.")
    if not all(isinstance(value, str) and value for value in (master_flavor, worker_flavor, bastion_flavor)):
        raise AwcApiError("Set the master, worker and bastion flavors for the selected infrastructure.")
    reused_names = {item["instance_name"] for item in reused}
    masters, workers, seen = [], [], set()
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("id"), str) or not group["id"]:
            raise AwcApiError("AWC returned an invalid node group.")
        name = group["id"]
        if name in seen:
            raise AwcApiError("AWC returned duplicate node groups.")
        seen.add(name)
        if group.get("optional", False):
            continue
        owners = group.get("exclusive_for") or []
        if not isinstance(owners, list) or any(not isinstance(owner, str) for owner in owners):
            raise AwcApiError("AWC returned invalid node group placement.")
        if owners and set(owners) <= reused_names:
            continue
        category = group.get("category")
        if category not in ("master", "worker"):
            raise AwcApiError("AWC returned an unsupported node group category.")
        count_spec = group.get("node_count")
        storage = group.get("storage")
        disk = storage.get("disk") if isinstance(storage, dict) else None
        if not isinstance(count_spec, dict) or not isinstance(disk, dict):
            raise AwcApiError("Platform node group count or disk requirements are missing.")
        minimum = count_spec.get("minimum", 0)
        count = minimum if kind == "workspaces" and minimum else count_spec.get("default", minimum)
        if type(minimum) is not int or type(count) is not int or minimum < 0 or count < minimum or count < 1:
            raise AwcApiError("Platform node group count requirements are invalid.")
        if kind == "workspaces" and "udf" in name.lower():
            count = max(4, count)
        if kind == "workspaces" and category == "master":
            count = max(3, count)
        try:
            disk_size = (disk.get("minimum") or disk.get("default")) if kind == "workspaces" else (
                disk.get("default") or disk.get("minimum"))
            size = max(30, math.ceil(quantity(disk_size)))
        except ValueError:
            raise AwcApiError("Platform node group disk requirements are invalid.") from None
        node = {"name": name, "flavor": master_flavor if category == "master" else worker_flavor,
                "count": count, "disk_size": size}
        (masters if category == "master" else workers).append(node)
    if not masters or not workers:
        raise AwcApiError("The selected tier needs explicit master and worker topology.")
    return {"bastion_node": {"flavor": bastion_flavor, "disk_size": 30},
            "master_node_groups": masters, "worker_node_groups": workers}


def storage_bindings(kind, detail, bucket, reused):
    names = {engine.get("instance_name") for engine in detail["engines"] if isinstance(engine, dict)}
    skipped = {item["instance_name"] for item in reused}
    slots = ({"awc-workspaces": ("artifacts", True), "workspaces": ("artifacts", True),
              "ranger": ("metadata", True)}
             if kind == "workspaces" else {"cair": ("models", True), "asf": ("logs", False)})
    result = {}
    for instance, (slot, delete) in slots.items():
        if instance in names and instance not in skipped:
            permissions = ["read", "write", "list"] + (["delete"] if delete else [])
            result[instance] = [{"app_bucket": bucket, "names": [slot], "permissions": permissions}]
    return result
