"""Resolve explicitly requested worker sizing from verified Console inventory."""

import math
import re
from copy import deepcopy
from decimal import Decimal, InvalidOperation


class SizingError(ValueError):
    pass


UDF_NAMES = {
    "udf", "udf-plugin", "ranger", "unified-data-fabric",
    "unified data fabric", "cloudera unified data fabric",
}


def has_auto_workers(payload):
    config = payload.get("cluster_config")
    workers = config.get("worker_node_groups") if isinstance(config, dict) else None
    if not isinstance(workers, list):
        return False
    return any(
        isinstance(group, dict) and (
            group.get("count") == "auto" or group.get("disk_size") == "auto"
            or isinstance(group.get("flavor"), str) and (
                group["flavor"] == "auto" or group["flavor"].startswith("auto:")
            )
        )
        for group in workers
    )


def quantity(value, cpu=False):
    if not isinstance(value, str) or len(value) > 64:
        raise SizingError("Blueprint resource quantity must be a string.")
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([A-Za-z]*)", value.strip())
    if not match:
        raise SizingError("Unsupported blueprint resource quantity.")
    scales = {"": Decimal(1), "m": Decimal("0.001")} if cpu else {
        "": Decimal(1) / 1024**3, "B": Decimal(1) / 1024**3,
        "Ki": Decimal(1) / 1024**2, "KiB": Decimal(1) / 1024**2,
        "Mi": Decimal(1) / 1024, "MiB": Decimal(1) / 1024,
        "Gi": Decimal(1), "GiB": Decimal(1), "Ti": Decimal(1024), "TiB": Decimal(1024),
        "k": Decimal(1000) / 1024**3, "kB": Decimal(1000) / 1024**3,
        "KB": Decimal(1000) / 1024**3, "M": Decimal(10**6) / 1024**3,
        "MB": Decimal(10**6) / 1024**3, "G": Decimal(10**9) / 1024**3,
        "GB": Decimal(10**9) / 1024**3, "T": Decimal(10**12) / 1024**3,
        "TB": Decimal(10**12) / 1024**3,
    }
    try:
        result = Decimal(match.group(1)) * scales[match.group(2)]
    except (InvalidOperation, KeyError):
        raise SizingError("Unsupported blueprint resource quantity.") from None
    if not result.is_finite() or result <= 0:
        raise SizingError("Blueprint resource quantity must be positive.")
    return result


def selected_tier(payload, detail, blueprint_id):
    if (type(blueprint_id) is not int or blueprint_id < 1
            or type(detail.get("blueprint_id")) is not int or detail["blueprint_id"] != blueprint_id
            or type(detail.get("blueprint_version_id")) is not int
            or detail["blueprint_version_id"] != payload.get("blueprint_version_id")
            or not isinstance(detail.get("engines"), list) or not detail["engines"]
            or not isinstance(detail.get("hardware_tiers"), list)):
        raise SizingError("Invalid blueprint version identity or topology.")
    name = payload.get("hardware_tier")
    matches = [tier for tier in detail["hardware_tiers"]
               if isinstance(tier, dict) and tier.get("name") == name]
    if not isinstance(name, str) or not name or len(matches) != 1:
        raise SizingError("Select exactly one hardware_tier from the blueprint version.")
    cluster = matches[0].get("cluster")
    groups = cluster.get("node_groups") if isinstance(cluster, dict) else None
    if not isinstance(groups, list):
        raise SizingError("Blueprint hardware tier has no valid node-group inventory.")
    by_name = {}
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("id"), str) or not group["id"] or group["id"] in by_name:
            raise SizingError("Blueprint node-group inventory is invalid or ambiguous.")
        by_name[group["id"]] = group
    return by_name


def add_udf_headroom(workers, groups, engines, automatic):
    seen = set()
    for engine in engines:
        if not isinstance(engine, dict):
            raise SizingError("Engine identity is missing; provide explicit worker counts.")
        name = engine.get("name") or engine.get("instance_name")
        if not isinstance(name, str) or not name.strip():
            raise SizingError("Engine identity is missing; provide explicit worker counts.")
        if name.strip().lower() not in UDF_NAMES:
            continue
        slot = engine.get("instance_name")
        if not isinstance(slot, str) or not slot.strip() or slot in seen:
            raise SizingError("UDF engine instance identity is missing or ambiguous.")
        seen.add(slot)
        exclusive, named, shared = [], [], []
        for worker in workers:
            group = groups[worker["name"]]
            owners = group.get("exclusive_for", [])
            if (not isinstance(owners, list)
                    or any(not isinstance(owner, str) or not owner for owner in owners)
                    or len(owners) != len(set(owners))):
                raise SizingError("Worker group placement metadata is invalid.")
            if slot in owners:
                exclusive.append(worker["name"])
            if not owners:
                shared.append(worker["name"])
                group_name = worker["name"]
                if (group_name == slot + "-nodes"
                        or group_name.removesuffix("-nodes").strip().lower() in UDF_NAMES):
                    named.append(group_name)
        candidates = exclusive or named or shared
        if candidates and not any(name in automatic for name in candidates):
            continue
        if len(candidates) != 1:
            raise SizingError("UDF worker placement is ambiguous; provide explicit worker counts.")
        candidate = candidates[0]
        if candidate in automatic:
            automatic[candidate]["count"] = max(automatic[candidate]["count"], 4)


def resolve_workers(payload, detail, blueprint_id, blueprint_name, flavors):
    if payload.get("deploy_target", "new_cluster") != "new_cluster":
        raise SizingError("Automatic worker sizing currently requires a new cluster.")
    if blueprint_name.lower() == "csm":
        raise SizingError("Automatic CSM sizing requires aggregate capacity validation; provide explicit values.")
    groups = selected_tier(payload, detail, blueprint_id)
    workers = payload["cluster_config"]["worker_node_groups"]
    result = deepcopy(payload)
    out = result["cluster_config"]["worker_node_groups"]
    names = [entry.get("name") if isinstance(entry, dict) else None for entry in workers]
    if any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
        raise SizingError("Worker groups must have unique non-empty names.")
    if any(group.get("count") == "auto" for group in workers):
        if payload.get("reused_engines"):
            raise SizingError("Automatic worker counts with reused engines are not supported; provide explicit counts.")
    automatic = {}
    for worker in out:
        group = groups.get(worker["name"])
        if not isinstance(group, dict) or group.get("category") != "worker":
            raise SizingError("Worker group is absent from the selected blueprint tier.")
        if worker.get("count") == "auto":
            spec = group.get("node_count")
            if not isinstance(spec, dict):
                raise SizingError("Blueprint worker count metadata is missing.")
            minimum = spec.get("minimum", 0)
            default = spec.get("default", minimum)
            if type(minimum) is not int or type(default) is not int or minimum < 0 or default < minimum:
                raise SizingError("Blueprint worker count metadata is invalid.")
            count = minimum if blueprint_name.lower() == "awc-workspaces" and minimum > 0 else default
            if count < 1:
                raise SizingError("Blueprint worker count has no positive default or minimum.")
            worker["count"] = count
            automatic[worker["name"]] = worker
        if worker.get("disk_size") == "auto":
            storage = group.get("storage")
            disk = storage.get("disk") if isinstance(storage, dict) else None
            if not isinstance(disk, dict):
                raise SizingError("Blueprint worker disk metadata is missing.")
            selected = disk.get("minimum") if blueprint_name.lower() == "awc-workspaces" else disk.get("default")
            selected = selected or disk.get("minimum")
            size = max(30, math.ceil(quantity(selected)))
            if disk.get("minimum") and size < quantity(disk["minimum"]):
                raise SizingError("Blueprint disk default is below its minimum.")
            worker["disk_size"] = size
        flavor = worker.get("flavor")
        if isinstance(flavor, str) and (flavor == "auto" or flavor.startswith("auto:")):
            families = flavor.removeprefix("auto:").split(",") if flavor != "auto" else []
            if (not families or len(set(families)) != len(families)
                    or any(not re.fullmatch(r"[A-Za-z0-9_-]+", item) for item in families)):
                raise SizingError("Automatic flavor sizing requires explicit ordered families: auto:family[,family].")
            resources = group.get("resources")
            minimum = resources.get("minimum") if isinstance(resources, dict) else None
            if not isinstance(minimum, dict) or type(minimum.get("hasGPU")) is not bool:
                raise SizingError("Blueprint CPU, memory and GPU requirements are required for automatic flavor sizing.")
            cpu = max(Decimal(16), quantity(minimum.get("cpu"), cpu=True))
            memory = max(Decimal(128 if worker["name"] in ("cle-nodes", "mistral-workers") else 32),
                         quantity(minimum.get("memory")))
            chosen = None
            for family in families:
                candidates = [item for item in flavors if item["name"].startswith(family + ".")
                              and item["cpu"] >= cpu and item["ram"] >= memory and item["gpu"] == minimum["hasGPU"]]
                if candidates:
                    chosen = min(candidates, key=lambda item: (item["cpu"], item["ram"], item["name"]))
                    break
            if chosen is None:
                raise SizingError("No matching flavor meets the blueprint requirements and sizing baseline.")
            worker["flavor"] = chosen["name"]
    if automatic:
        add_udf_headroom(out, groups, detail["engines"], automatic)
    return result
