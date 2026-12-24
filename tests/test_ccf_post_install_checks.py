import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ccf_ingress", ROOT / "scripts/verify-ccf-ingress.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def resources():
    ingress = {"metadata": {"namespace": "taikun"}, "spec": {
        "rules": [{"host": "app.ccf.example.test"}],
        "tls": [{"hosts": ["app.ccf.example.test"], "secretName": "app-tls"}],
    }}
    certificate = {"metadata": {"namespace": "taikun", "generation": 2}, "spec": {
        "secretName": "app-tls", "dnsNames": ["*.ccf.example.test"],
        "issuerRef": {"kind": "ClusterIssuer", "name": "production"},
    }, "status": {"conditions": [{"type": "Ready", "status": "True", "observedGeneration": 2}]}}
    return ingress, certificate


class CcfPostInstallChecks(unittest.TestCase):
    def test_ingress_and_certificate_are_correlated(self):
        ingress, certificate = resources()
        host = "app.ccf.example.test"
        result = module.check_hosts([host], [ingress], [certificate], ("production", "ClusterIssuer"))
        self.assertEqual(result, [{"host": host, "ingress": "present", "certificate": "ready"}])
        certificate["metadata"]["namespace"] = "other"
        self.assertEqual(module.check_hosts([host], [ingress], [certificate], ("production", "ClusterIssuer"))[0]
                         ["certificate"], "not-ready")
        certificate["metadata"]["namespace"] = "taikun"
        certificate["status"]["conditions"][0]["observedGeneration"] = 1
        self.assertEqual(module.check_hosts([host], [ingress], [certificate], ("production", "ClusterIssuer"))[0]
                         ["certificate"], "not-ready")
        self.assertFalse(module.covers("*.ccf.example.test", "x.y.ccf.example.test"))

    def test_ingress_missing_and_tls_missing_are_not_success(self):
        ingress, certificate = resources()
        rows = module.check_hosts(["api.ccf.example.test"], [ingress], [certificate], ("production", "ClusterIssuer"))
        self.assertEqual(rows[0]["ingress"], "missing")
        ingress["spec"]["tls"] = [{"secretName": "app-tls"}]
        rows = module.check_hosts(["app.ccf.example.test"], [ingress], [certificate], ("production", "ClusterIssuer"))
        self.assertEqual(rows[0]["certificate"], "not-ready")

    def test_cli_selects_explicit_context_and_returns_failure(self):
        ingress, certificate = resources()
        docs = [
            {"metadata": {}, "items": [ingress]},
            {"metadata": {}, "items": [certificate]},
        ]
        args = ["verify-ccf-ingress.py", "--kubeconfig", "/private/kubeconfig", "--context", "selected",
                "--host", "app.ccf.example.test", "--issuer-name", "production", "--issuer-kind", "ClusterIssuer"]
        with patch.object(sys, "argv", args), patch.object(module.diagnostics, "kubectl", side_effect=docs) as kubectl:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(), 0)
        self.assertEqual(kubectl.call_count, 2)
        self.assertEqual(kubectl.call_args_list[0].args[:2], ("/private/kubeconfig", "selected"))
        docs[1]["items"] = []
        with patch.object(sys, "argv", args), patch.object(module.diagnostics, "kubectl", side_effect=docs):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(), 1)


if __name__ == "__main__":
    unittest.main()
