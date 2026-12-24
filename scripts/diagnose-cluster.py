#!/usr/bin/env python3
"""Read-only CCF and experience diagnostics for explicitly selected Kubernetes contexts."""
import argparse
import json
import re
import subprocess
import sys


LABEL = "hub.ecosystem.awc.cloudera.com/"
NAME = re.compile(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?")


def identity(value):
    if not isinstance(value, str) or len(value) > 253 or not NAME.fullmatch(value):
        raise ValueError("invalid Kubernetes resource identity")
    return value


def kubectl(config, context, *args):
    command = ["kubectl", "--kubeconfig", config, "--context", context, "--request-timeout=30s",
               "get", *args, "-o", "json"]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=45, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("kubectl invocation failed or timed out") from None
    if result.returncode:
        raise ValueError("kubectl read failed; verify context, API access, permissions, and installed resource types")
    try:
        return json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise ValueError("kubectl returned invalid JSON") from None


def items(document):
    if not isinstance(document, dict) or not isinstance(document.get("metadata"), dict):
        raise ValueError("invalid Kubernetes list")
    if document["metadata"].get("continue") or not isinstance(document.get("items"), list):
        raise ValueError("incomplete or invalid Kubernetes list")
    if not all(isinstance(item, dict) for item in document["items"]):
        raise ValueError("invalid item in Kubernetes list")
    return document["items"]


def object_parts(item):
    metadata, status = item.get("metadata"), item.get("status")
    if not isinstance(metadata, dict) or not isinstance(status, dict):
        raise ValueError("resource metadata or status is missing")
    name = identity(metadata.get("name"))
    namespace = metadata.get("namespace", "")
    if namespace:
        identity(namespace)
    return metadata, status, name, namespace


def condition_health(metadata, status, require_current):
    conditions = status.get("conditions", [])
    if not isinstance(conditions, list) or not all(isinstance(condition, dict) for condition in conditions):
        raise ValueError("invalid readiness conditions")
    matches = [condition for condition in conditions if condition.get("type") == "Ready"]
    if len(matches) != 1 or matches[0].get("status") not in ("True", "False", "Unknown"):
        return "Unknown"
    condition = matches[0]
    if condition["status"] != "True":
        return "NotReady" if condition["status"] == "False" else "Unknown"
    generation = metadata.get("generation")
    observed = status.get("observedGeneration", condition.get("observedGeneration"))
    if require_current and generation is not None and observed != generation:
        return "Unknown"
    return "Ready"


def summary(item, kind):
    metadata, status, name, namespace = object_parts(item)
    if metadata.get("deletionTimestamp"):
        state = "Deleting"
    elif kind == "pod" and status.get("phase") == "Succeeded":
        state = "Completed"
    elif kind == "pod" and status.get("phase") != "Running":
        state = "NotReady"
    elif kind == "challenge":
        challenge = status.get("state")
        state = "Ready" if challenge == "valid" else "NotReady" if challenge in ("pending", "processing", "invalid", "expired") else "Unknown"
    elif kind == "gateway":
        conditions = status.get("conditions", [])
        if not isinstance(conditions, list) or not all(isinstance(condition, dict) for condition in conditions):
            raise ValueError("invalid Gateway conditions")
        required = {condition.get("type"): condition for condition in conditions if condition.get("type") in ("Accepted", "Programmed")}
        if len(required) != 2:
            state = "Unknown"
        elif any(value.get("status") == "False" for value in required.values()):
            state = "NotReady"
        elif all(value.get("status") == "True" and
                 (metadata.get("generation") is None or value.get("observedGeneration") == metadata["generation"])
                 for value in required.values()):
            state = "Ready"
        else:
            state = "Unknown"
    elif kind == "service":
        spec = item.get("spec")
        if not isinstance(spec, dict):
            raise ValueError("service specification is missing")
        if spec.get("type") == "LoadBalancer":
            ingress = status.get("loadBalancer", {})
            state = "Ready" if isinstance(ingress, dict) and ingress.get("ingress") else "NotReady"
        else:
            state = "Ready" if spec.get("clusterIP") else "Unknown"
    else:
        state = condition_health(metadata, status, kind not in ("node", "pod"))
    return {"name": name, "namespace": namespace, "status": state}


def backend_status(config, context, namespace, pod, backend):
    identity(namespace)
    identity(pod)
    command = ["kubectl", "--kubeconfig", config, "--context", context, "--request-timeout=30s",
               "exec", "-n", namespace, pod, "--", backend, "status", "-format=json"]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=45, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("secrets backend status command failed or timed out") from None
    if result.returncode not in (0, 2):
        raise ValueError("secrets backend status command failed")
    try:
        data = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise ValueError("secrets backend returned invalid JSON") from None
    if not isinstance(data, dict) or type(data.get("sealed")) is not bool or type(data.get("initialized")) is not bool:
        raise ValueError("secrets backend status is incomplete")
    return {"resource": "secrets-backend", "status": "ok" if data["initialized"] and not data["sealed"] else "attention",
            "initialized": data["initialized"], "sealed": data["sealed"]}


def diagnose_ccf(config, context, backend=None):
    resources = [
        ("nodes", "node"),
        ("pods", "pod"),
        ("helmreleases.helm.toolkit.fluxcd.io", "helmrelease"),
        ("certificates.cert-manager.io", "certificate"),
    ]
    checks = []
    for resource, kind in resources:
        try:
            found = items(kubectl(config, context, resource, "-A"))
            results = [summary(item, kind) for item in found]
            checks.append({"resource": resource, "items": results,
                           "status": "ok" if results and all(row["status"] in ("Ready", "Completed") for row in results) else "attention"})
        except ValueError as error:
            checks.append({"resource": resource, "status": "error", "error": str(error)})
    if backend:
        try:
            checks.append(backend_status(config, context, *backend))
        except ValueError as error:
            checks.append({"resource": "secrets-backend", "status": "error", "error": str(error)})
    return checks


def diagnose_experience(config, context, cluster, workload_config=None, workload_context=None):
    identity(cluster)
    remote = kubectl(config, context, "remotecluster", cluster, "-n", "ace-hub-system")
    metadata, status, name, namespace = object_parts(remote)
    labels = metadata.get("labels")
    if (name != cluster or namespace != "ace-hub-system" or metadata.get("deletionTimestamp") or
            not isinstance(labels, dict) or labels.get(LABEL + "cluster") != cluster):
        raise ValueError("RemoteCluster identity mismatch or deletion in progress")
    deployment = labels.get(LABEL + "blueprint-deployment-id")
    service = labels.get(LABEL + "service")
    identity(deployment)
    identity(service)
    phase = status.get("phase")
    phase = phase if phase in ("Pending", "Ready", "Failed", "Creating", "Running") else "Unknown"
    output = {"cluster": cluster, "phase": phase, "hub": []}
    for resource in ("blueprintdeployments", "enginedeployments"):
        documents = items(kubectl(config, context, resource, "-n", "ace-hub-system"))
        matched = []
        for item in documents:
            meta, _, _, _ = object_parts(item)
            item_labels = meta.get("labels")
            if isinstance(item_labels, dict) and item_labels.get(LABEL + "blueprint-deployment-id") == deployment:
                matched.append(summary(item, resource))
        output["hub"].append({"resource": resource, "items": matched})
    jobs = items(kubectl(config, context, "jobs", "-n", "awc-core"))
    matched_jobs = []
    for job in jobs:
        meta, job_status, name, namespace = object_parts(job)
        if name.startswith(f"deploy-{service}-"):
            matched_jobs.append({"name": name, "namespace": namespace,
                                 "succeeded": job_status.get("succeeded", 0) if isinstance(job_status.get("succeeded", 0), int) else 0,
                                 "failed": job_status.get("failed", 0) if isinstance(job_status.get("failed", 0), int) else 0})
    output["hub"].append({"resource": "jobs", "items": matched_jobs})
    if workload_config:
        workload = []
        for resource, kind in (("pods", "pod"), ("services", "service"),
                               ("certificates.cert-manager.io", "certificate"),
                               ("gateways.gateway.networking.k8s.io", "gateway"),
                               ("challenges.acme.cert-manager.io", "challenge")):
            found = items(kubectl(workload_config, workload_context, resource, "-n", "istio-ingress"))
            workload.append({"resource": resource, "items": [summary(item, kind) for item in found]})
        output["workload"] = workload
        output["workload_identity"] = "operator-selected context; hub identity not independently verified"
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    ccf = sub.add_parser("ccf")
    ccf.add_argument("--kubeconfig", required=True)
    ccf.add_argument("--context", required=True)
    ccf.add_argument("--secrets-namespace")
    ccf.add_argument("--secrets-pod")
    ccf.add_argument("--secrets-backend", choices=("vault", "bao"))
    experience = sub.add_parser("experience")
    experience.add_argument("--hub-kubeconfig", required=True)
    experience.add_argument("--hub-context", required=True)
    experience.add_argument("--cluster", required=True)
    experience.add_argument("--workload-kubeconfig")
    experience.add_argument("--workload-context")
    args = parser.parse_args()
    try:
        if args.command == "ccf":
            backend = (args.secrets_namespace, args.secrets_pod, args.secrets_backend)
            if any(backend) and not all(backend):
                raise ValueError("secrets namespace, pod, and backend must be supplied together")
            result = diagnose_ccf(args.kubeconfig, args.context, backend if all(backend) else None)
            code = int(any(check["status"] != "ok" for check in result))
        else:
            if bool(args.workload_kubeconfig) != bool(args.workload_context):
                raise ValueError("workload kubeconfig and context must be provided together")
            result = diagnose_experience(args.hub_kubeconfig, args.hub_context, args.cluster,
                                         args.workload_kubeconfig, args.workload_context)
            code = 0
    except ValueError as error:
        print(f"Diagnostics failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
