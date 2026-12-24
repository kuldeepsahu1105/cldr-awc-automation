#!/usr/bin/env python3
"""Verify CCF Deployment, StatefulSet and DaemonSet rollout snapshots."""

import argparse
import importlib.util
import json
from pathlib import Path
import sys


sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("cluster_diagnostics", Path(__file__).with_name("diagnose-cluster.py"))
diagnostics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diagnostics)


def nonnegative(value):
    if type(value) is not int or value < 0:
        raise ValueError("invalid workload replica or generation count")
    return value


def readiness(item, kind):
    metadata, status, name, namespace = diagnostics.object_parts(item)
    body = item.get("spec")
    if not isinstance(body, dict) or not namespace:
        raise ValueError("invalid workload specification or namespace")
    generation = nonnegative(metadata.get("generation"))
    observed = nonnegative(status.get("observedGeneration", 0))
    ready = not metadata.get("deletionTimestamp") and observed >= generation

    if kind == "deployment":
        desired = nonnegative(body.get("replicas", 1))
        ready = ready and all(nonnegative(status.get(field, 0)) == desired for field in
                              ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas"))
    elif kind == "statefulset":
        desired = nonnegative(body.get("replicas", 1))
        strategy = body.get("updateStrategy") or {}
        if not isinstance(strategy, dict):
            raise ValueError("invalid StatefulSet update strategy")
        strategy_type = strategy.get("type", "RollingUpdate")
        ready = ready and all(nonnegative(status.get(field, 0)) == desired for field in
                              ("replicas", "readyReplicas"))
        if strategy_type == "RollingUpdate":
            rolling = strategy.get("rollingUpdate") or {}
            if not isinstance(rolling, dict):
                raise ValueError("invalid StatefulSet rolling update")
            partition = nonnegative(rolling.get("partition", 0))
            ready = ready and nonnegative(status.get("updatedReplicas", 0)) >= max(0, desired - partition)
            if partition == 0 and desired:
                ready = ready and bool(status.get("currentRevision")) and status.get("currentRevision") == status.get("updateRevision")
        elif strategy_type != "OnDelete":
            raise ValueError("unsupported StatefulSet update strategy")
    elif kind == "daemonset":
        desired = nonnegative(status.get("desiredNumberScheduled"))
        strategy = body.get("updateStrategy") or {}
        if not isinstance(strategy, dict):
            raise ValueError("invalid DaemonSet update strategy")
        strategy_type = strategy.get("type", "RollingUpdate")
        ready = ready and all(nonnegative(status.get(field, 0)) == desired for field in
                              ("currentNumberScheduled", "numberReady", "numberAvailable"))
        ready = ready and all(nonnegative(status.get(field, 0)) == 0 for field in
                              ("numberUnavailable", "numberMisscheduled"))
        if strategy_type == "RollingUpdate":
            ready = ready and nonnegative(status.get("updatedNumberScheduled", 0)) == desired
        elif strategy_type != "OnDelete":
            raise ValueError("unsupported DaemonSet update strategy")
    else:
        raise ValueError("unsupported workload kind")
    return {"kind": kind, "namespace": namespace, "name": name, "ready": bool(ready)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubeconfig", required=True)
    parser.add_argument("--context", required=True)
    parser.add_argument("--namespace", action="append", default=[],
                        help="Restrict checks to this namespace; repeatable. Defaults to all namespaces.")
    args = parser.parse_args()
    try:
        namespaces = [diagnostics.identity(value) for value in args.namespace]
        if len(set(namespaces)) != len(namespaces):
            raise ValueError("duplicate namespace")
        checks = []
        for namespace in namespaces or [None]:
            for kind in ("deployment", "statefulset", "daemonset"):
                selector = ("-n", namespace) if namespace else ("-A",)
                objects = diagnostics.items(diagnostics.kubectl(args.kubeconfig, args.context, kind, *selector))
                for item in objects:
                    result = readiness(item, kind)
                    if namespace and result["namespace"] != namespace:
                        raise ValueError("workload namespace differs from the requested namespace")
                    checks.append(result)
        if not checks:
            raise ValueError("no workloads discovered")
        print(json.dumps(checks, indent=2))
        return int(not all(item["ready"] for item in checks))
    except ValueError as error:
        print("CCF workload verification: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
