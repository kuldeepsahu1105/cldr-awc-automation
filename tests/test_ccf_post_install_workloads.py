import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ccf_workloads", ROOT / "scripts/verify-ccf-workloads.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def workload(kind):
    status = {
        "deployment": {"replicas": 2, "readyReplicas": 2, "updatedReplicas": 2, "availableReplicas": 2},
        "statefulset": {"replicas": 2, "readyReplicas": 2, "updatedReplicas": 2,
                        "currentRevision": "rev", "updateRevision": "rev"},
        "daemonset": {"desiredNumberScheduled": 2, "currentNumberScheduled": 2, "numberReady": 2,
                      "numberAvailable": 2, "updatedNumberScheduled": 2},
    }[kind]
    return {"metadata": {"name": "worker", "namespace": "ccf", "generation": 2},
            "spec": {"replicas": 2, "updateStrategy": {"type": "RollingUpdate"}},
            "status": {**status, "observedGeneration": 2}}


class CcfPostInstallWorkloadTest(unittest.TestCase):
    def test_rollout_checks_stale_generations_and_partial_updates(self):
        for kind in ("deployment", "statefulset", "daemonset"):
            with self.subTest(kind=kind):
                item = workload(kind)
                self.assertTrue(module.readiness(item, kind)["ready"])
                item["status"]["observedGeneration"] = 1
                self.assertFalse(module.readiness(item, kind)["ready"])
                item["status"]["observedGeneration"] = 2
                item["status"][{"deployment": "updatedReplicas", "statefulset": "updatedReplicas",
                                "daemonset": "updatedNumberScheduled"}[kind]] = 1
                self.assertFalse(module.readiness(item, kind)["ready"])

    def test_ondelete_and_partition_are_not_treated_as_rolling_updates(self):
        for kind in ("statefulset", "daemonset"):
            item = workload(kind)
            item["spec"]["updateStrategy"] = {"type": "OnDelete"}
            item["status"]["updatedReplicas" if kind == "statefulset" else "updatedNumberScheduled"] = 0
            self.assertTrue(module.readiness(item, kind)["ready"])
        item = workload("statefulset")
        item["spec"]["updateStrategy"]["rollingUpdate"] = {"partition": 1}
        item["status"].update(updatedReplicas=1, currentRevision="old")
        self.assertTrue(module.readiness(item, "statefulset")["ready"])

    def test_missing_counts_and_deleted_objects_do_not_pass(self):
        item = workload("daemonset")
        item["status"].pop("desiredNumberScheduled")
        with self.assertRaises(ValueError):
            module.readiness(item, "daemonset")
        item = workload("deployment")
        item["metadata"]["deletionTimestamp"] = "2026-01-01"
        self.assertFalse(module.readiness(item, "deployment")["ready"])

    def test_cli_uses_explicit_context_and_rejects_empty_discovery(self):
        args = ["verify-ccf-workloads.py", "--kubeconfig", "/private/kubeconfig", "--context", "selected",
                "--namespace", "ccf"]
        responses = [{"metadata": {}, "items": [workload(kind)]}
                     for kind in ("deployment", "statefulset", "daemonset")]
        with patch.object(sys, "argv", args), patch.object(module.diagnostics, "kubectl", side_effect=responses) as get:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(), 0)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(get.call_args.args[:2], ("/private/kubeconfig", "selected"))
        with patch.object(sys, "argv", args), patch.object(module.diagnostics, "kubectl",
                                                           return_value={"metadata": {}, "items": []}):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(module.main(), 1)


if __name__ == "__main__":
    unittest.main()
