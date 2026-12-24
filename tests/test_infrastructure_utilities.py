import importlib.util
import base64
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def command(script, *args, data=None, env=None):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / script), *map(str, args)],
        input=data, capture_output=True, text=True, check=False, env=env,
    )


def load(script):
    spec = importlib.util.spec_from_file_location("utility", ROOT / "scripts" / script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ArtifactTests(unittest.TestCase):
    def test_selected_private_files_without_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input"
            source.write_text("secret-data")
            destination = root / "env-a"
            result = command("collect-artifacts.py", "--destination", root, "--target", "env-a", "--file", f"kubeconfig={source}")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((destination / "kubeconfig").read_text(), "secret-data")
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((destination / "kubeconfig").stat().st_mode), 0o600)
            self.assertNotIn("secret-data", result.stdout + result.stderr)
            source.write_text("other-environment")
            other = command("collect-artifacts.py", "--destination", root, "--target", "env-b", "--file", f"kubeconfig={source}")
            self.assertEqual(other.returncode, 0, other.stderr)
            self.assertEqual((root / "env-b/kubeconfig").read_text(), "other-environment")
            self.assertNotEqual(command("collect-artifacts.py", "--destination", root, "--target", "env-a", "--file", f"k={source}").returncode, 0)
            self.assertEqual((destination / "kubeconfig").read_text(), "secret-data")

    def test_rejects_traversal_and_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.write_text("secret")
            link = root / "link"
            link.symlink_to(source)
            self.assertNotEqual(command("collect-artifacts.py", "--destination", root, "--target", "out1", "--file", f"../k={source}").returncode, 0)
            self.assertNotEqual(command("collect-artifacts.py", "--destination", root, "--target", "out2", "--file", f"k={link}").returncode, 0)
            self.assertNotEqual(command("collect-artifacts.py", "--destination", root, "--target", "../other", "--file", f"k={source}").returncode, 0)
            root_link = root / "root-link"
            root_link.symlink_to(root, target_is_directory=True)
            self.assertNotEqual(command("collect-artifacts.py", "--destination", root_link, "--target", "out3", "--file", f"k={source}").returncode, 0)

    def test_explicit_ssh_transfer_and_size_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ssh = root / "ssh"
            ssh.write_text('#!/bin/sh\nprintf "%s" "$FAKE_OUTPUT"\n')
            ssh.chmod(0o700)
            env = dict(os.environ, PATH=directory, FAKE_OUTPUT="secret-content")
            args = ("--host", "bastion.example.test", "--user", "operator")
            destination = root / "out"
            result = command("fetch-ssh-artifacts.py", *args, "--destination", root, "--target", "out",
                             "--file", "kubeconfig=/home/operator/config", env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((destination / "kubeconfig").read_text(), "secret-content")
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((destination / "kubeconfig").stat().st_mode), 0o600)
            self.assertNotIn("secret-content", result.stdout + result.stderr)
            other_env = dict(env, FAKE_OUTPUT="other-secret")
            other = command("fetch-ssh-artifacts.py", *args, "--destination", root, "--target", "other",
                            "--file", "kubeconfig=/home/operator/config", env=other_env)
            self.assertEqual(other.returncode, 0, other.stderr)
            self.assertEqual((root / "other/kubeconfig").read_text(), "other-secret")
            self.assertNotEqual(command("fetch-ssh-artifacts.py", *args, "--destination", root, "--target", "out",
                                        "--file", "kubeconfig=/home/operator/config", env=other_env).returncode, 0)
            self.assertEqual((destination / "kubeconfig").read_text(), "secret-content")
            self.assertNotEqual(command("fetch-ssh-artifacts.py", *args, "--destination", root, "--target", "large",
                                        "--file", "cfg=/remote/config", "--max-bytes", "2", env=env).returncode, 0)
            self.assertNotEqual(command("fetch-ssh-artifacts.py", *args, "--destination", root, "--target", "bad",
                                        "--file", "cfg=/remote/../secret", env=env).returncode, 0)
            self.assertFalse((root / "bad").exists())

    def test_ssh_remote_path_is_quoted(self):
        fetcher = load("fetch-ssh-artifacts.py")
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(fetcher, "transfer") as transfer:
                fetcher.fetch("example.test", "operator", 22, directory,
                              ["cfg=/data/one' ; touch /tmp/unsafe"], 100, 10, "out")
            args = transfer.call_args.args[0]
            self.assertIn("StrictHostKeyChecking=yes", args)
            self.assertEqual(args[-1], "test -f '/data/one'\"'\"' ; touch /tmp/unsafe' && "
                             "test ! -L '/data/one'\"'\"' ; touch /tmp/unsafe' && "
                             "cat -- '/data/one'\"'\"' ; touch /tmp/unsafe'")


class DnsTests(unittest.TestCase):
    def test_addresses_and_invalid_host(self):
        dns = load("verify-dns.py")
        with patch.object(dns.socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 0))
        ]):
            self.assertEqual(dns.resolve("app.example.test"), {"192.0.2.1"})
            with self.assertRaises(ValueError):
                dns.resolve("https://user:secret@example.test/")


class KubeconfigTests(unittest.TestCase):
    def test_extract_requires_identity_match_and_never_overwrites(self):
        label = "hub.ecosystem.awc.cloudera.com/"
        labels = {label + "cluster": "cluster", label + "service": "svc",
                  label + "blueprint-deployment-id": "deployment"}
        remote = {"kind": "RemoteCluster", "metadata": {"name": "cluster", "namespace": "ace-hub-system", "labels": labels}}
        secret = {"kind": "Secret", "metadata": {"name": "cluster-kubeconfig", "namespace": "ace-hub-system",
                               "labels": {**labels, label + "kubeconfig": "cluster"}},
                  "data": {"kubeconfig": base64.b64encode(b"secret-value").decode()}}
        with tempfile.TemporaryDirectory() as directory:
            remote_path = Path(directory, "remote.json")
            remote_path.write_text(json.dumps(remote))
            dest = Path(directory, "env-a", "cluster-kubeconfig")
            args = ("--cluster", "cluster", "--remote-cluster", remote_path, "--destination", directory, "--target", "env-a")
            result = command("extract-workload-kubeconfig.py", *args, data=json.dumps(secret))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(dest.read_bytes(), b"secret-value")
            self.assertEqual(stat.S_IMODE(dest.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o600)
            self.assertNotIn("secret-value", result.stdout + result.stderr)
            self.assertNotEqual(command("extract-workload-kubeconfig.py", *args, data=json.dumps(secret)).returncode, 0)
            secret["data"]["kubeconfig"] = base64.b64encode(b"other-secret").decode()
            other_args = ("--cluster", "cluster", "--remote-cluster", remote_path, "--destination", directory, "--target", "env-b")
            other = command("extract-workload-kubeconfig.py", *other_args, data=json.dumps(secret))
            self.assertEqual(other.returncode, 0, other.stderr)
            self.assertEqual(Path(directory, "env-b", "cluster-kubeconfig").read_bytes(), b"other-secret")
            self.assertEqual(dest.read_bytes(), b"secret-value")
            secret["metadata"]["labels"][label + "service"] = "other"
            args = ("--cluster", "cluster", "--remote-cluster", remote_path, "--destination", directory, "--target", "new")
            self.assertNotEqual(command("extract-workload-kubeconfig.py", *args, data=json.dumps(secret)).returncode, 0)
            self.assertFalse(Path(directory, "new").exists())


class CostTests(unittest.TestCase):
    def test_tags_and_collisions(self):
        tags = load("generate-cost-tags.py")
        self.assertEqual(tags.make_tags("test", "team", "dev", ["Project=alpha"])["Project"], "alpha")
        for additions in (["Prefix=other"], ["x=1", "x=2"], ["aws:bad=value"]):
            with self.subTest(additions=additions), self.assertRaises(ValueError):
                tags.make_tags("test", "team", "dev", additions)

    def test_cost_precision_and_duplicate_ids(self):
        costs = load("summarize-costs.py")
        entry = {"id": "one", "provider": "cloud", "currency": "USD", "kind": "actual", "amount": "0.1"}
        ledger = {"schema_version": 1, "entries": [entry, {**entry, "id": "two", "amount": "0.2"},
                  {**entry, "id": "three", "kind": "estimate", "amount": "1"}]}
        totals = costs.summarize(ledger)
        self.assertEqual([row["amount"] for row in totals], ["0.3", "1"])
        ledger["entries"].append(entry)
        with self.assertRaises(ValueError):
            costs.summarize(ledger)


class DiagnosticTests(unittest.TestCase):
    def test_ready_and_unknown_conditions(self):
        doc = {"kind": "PodList", "metadata": {}, "items": [
            {"metadata": {"name": "a", "namespace": "ns"}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
        ]}
        ok = command("inspect-kubernetes.py", "-", data=json.dumps(doc))
        self.assertEqual(ok.returncode, 0)
        doc["items"][0]["status"]["conditions"] = []
        not_ready = command("inspect-kubernetes.py", "-", data=json.dumps(doc))
        self.assertNotEqual(not_ready.returncode, 0)
        self.assertIn("Unknown", not_ready.stdout)
        doc["metadata"]["continue"] = "page"
        self.assertNotEqual(command("inspect-kubernetes.py", "-", data=json.dumps(doc)).returncode, 0)

    def test_ccf_readiness_and_redaction(self):
        diagnostics = load("diagnose-cluster.py")
        condition = {"type": "Ready", "status": "True"}
        node = {"metadata": {"name": "node-a", "generation": 1}, "status": {"conditions": [condition]}}
        pod = {"metadata": {"name": "pod-a", "namespace": "taikun"}, "status": {"phase": "Succeeded"}}
        item = {"metadata": {"name": "release-a", "namespace": "taikun", "generation": 2},
                "status": {"observedGeneration": 2, "conditions": [condition], "secret": "DO-NOT-PRINT"}}
        with patch.object(diagnostics, "kubectl", side_effect=[
            {"metadata": {}, "items": [node]}, {"metadata": {}, "items": [pod]},
            {"metadata": {}, "items": [item]}, {"metadata": {}, "items": [item]},
        ]):
            result = diagnostics.diagnose_ccf("/cfg", "context")
        self.assertTrue(all(check["status"] == "ok" for check in result))
        self.assertNotIn("DO-NOT-PRINT", json.dumps(result))
        item["status"]["observedGeneration"] = 1
        self.assertEqual(diagnostics.summary(item, "certificate")["status"], "Unknown")

    def test_experience_only_includes_matching_deployment(self):
        diagnostics = load("diagnose-cluster.py")
        label = "hub.ecosystem.awc.cloudera.com/"
        remote = {"metadata": {"name": "cluster", "namespace": "ace-hub-system",
                               "labels": {label + "cluster": "cluster", label + "service": "svc",
                                          label + "blueprint-deployment-id": "deploy-id"}},
                  "status": {"phase": "Ready"}}
        def deployment(name, deployment_id):
            return {"metadata": {"name": name, "namespace": "ace-hub-system",
                                 "labels": {label + "blueprint-deployment-id": deployment_id}},
                    "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
        listing = {"metadata": {}, "items": [deployment("matching", "deploy-id"), deployment("other", "other")]}
        jobs = {"metadata": {}, "items": [
            {"metadata": {"name": "deploy-svc-123", "namespace": "awc-core"}, "status": {"succeeded": 1}}]}
        with patch.object(diagnostics, "kubectl", side_effect=[remote, listing, listing, jobs]) as query:
            result = diagnostics.diagnose_experience("/cfg", "hub", "cluster")
        self.assertEqual([row["name"] for row in result["hub"][0]["items"]], ["matching"])
        self.assertEqual(result["hub"][2]["items"][0]["succeeded"], 1)
        self.assertTrue(all("secret" not in call.args for call in query.call_args_list))
        remote["metadata"]["labels"][label + "cluster"] = "other"
        with patch.object(diagnostics, "kubectl", return_value=remote), self.assertRaises(ValueError):
            diagnostics.diagnose_experience("/cfg", "hub", "cluster")

    def test_workload_statuses_and_backend_redaction(self):
        diagnostics = load("diagnose-cluster.py")
        gateway = {"metadata": {"name": "gateway", "namespace": "istio-ingress", "generation": 2},
                   "status": {"conditions": [
                       {"type": "Accepted", "status": "True", "observedGeneration": 2},
                       {"type": "Programmed", "status": "True", "observedGeneration": 2}]}}
        self.assertEqual(diagnostics.summary(gateway, "gateway")["status"], "Ready")
        gateway["status"]["conditions"][1]["observedGeneration"] = 1
        self.assertEqual(diagnostics.summary(gateway, "gateway")["status"], "Unknown")
        challenge = {"metadata": {"name": "challenge"}, "status": {"state": "pending"}}
        self.assertEqual(diagnostics.summary(challenge, "challenge")["status"], "NotReady")
        output = json.dumps({"initialized": True, "sealed": False, "token": "DO-NOT-PRINT"}).encode()
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=output, stderr=b"")
        with patch.object(diagnostics.subprocess, "run", return_value=completed) as execute:
            result = diagnostics.backend_status("/cfg", "ctx", "taikun", "vault-0", "vault")
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("DO-NOT-PRINT", json.dumps(result))
        self.assertEqual(execute.call_args.args[0][-3:], ["vault", "status", "-format=json"])


class DestroyPlanTests(unittest.TestCase):
    def test_only_exact_tagged_targets_are_accepted(self):
        guard = load("check-terraform-destroy-plan.py")
        resource = {"mode": "managed", "type": "aws_example", "address": "aws_example.test",
                    "change": {"actions": ["delete"], "before": {"id": "i-1", "tags": {"Prefix": "demo"}}}}
        plan = {"errored": False, "complete": True, "resource_changes": [resource]}
        self.assertEqual(guard.check(plan, "demo", ["aws_example.test"]), 1)
        for prefix, targets in (("other", ["aws_example.test"]), ("demo", ["aws_example.other"]),
                                ("demo", ["aws_example.test", "aws_example.test"])):
            with self.subTest(prefix=prefix, targets=targets), self.assertRaises(ValueError):
                guard.check(plan, prefix, targets)
        resource["change"]["actions"] = ["delete", "create"]
        with self.assertRaises(ValueError):
            guard.check(plan, "demo", ["aws_example.test"])


if __name__ == "__main__":
    unittest.main()
