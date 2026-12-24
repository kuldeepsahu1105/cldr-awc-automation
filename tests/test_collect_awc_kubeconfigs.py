import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
LABEL = "hub.ecosystem.awc.cloudera.com/"
CONFIG = b"""apiVersion: v1
kind: Config
current-context: selected
contexts:
  - name: selected
    context: {cluster: selected, user: test}
clusters:
  - name: selected
    cluster: {server: https://cluster.example.test}
users:
  - name: test
    user: {token: private-token}
"""


class CollectAwcKubeconfigsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.hub = self.path / "hub"
        self.hub.write_bytes(CONFIG)
        self.hub.chmod(0o600)
        self.dest = self.path / "output"
        self.data = self.path / "data.json"
        self.items = []
        self.secrets = {}
        self.add_cluster("one", "101", "analytics")
        self.add_cluster("two", "102", "flink")
        bin_dir = self.path / "bin"
        bin_dir.mkdir()
        kubectl = bin_dir / "kubectl"
        kubectl.write_text("""#!/usr/bin/env python3
import json, os, sys
data = json.load(open(os.environ["DATA"]))
if "remoteclusters" in sys.argv:
    print(json.dumps({"items": data["items"], "metadata": {}}))
else:
    name = sys.argv[sys.argv.index("secret") + 1]
    print(json.dumps(data["secrets"][name]))
""")
        kubectl.chmod(0o755)
        self.env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                        DATA=str(self.data))

    def add_cluster(self, cluster, deployment, service):
        labels = {LABEL + "cluster": cluster, LABEL + "blueprint-deployment-id": deployment,
                  LABEL + "service": service}
        self.items.append({"metadata": {"name": cluster, "labels": labels}})
        self.secrets[cluster + "-kubeconfig"] = {
            "metadata": {"name": cluster + "-kubeconfig",
                         "labels": dict(labels, **{LABEL + "kubeconfig": cluster})},
            "data": {"kubeconfig": base64.b64encode(CONFIG).decode()},
        }

    def run_collect(self):
        self.data.write_text(json.dumps({"items": self.items, "secrets": self.secrets}))
        return subprocess.run(
            ["python3", str(ROOT / "scripts/collect-awc-kubeconfigs.py"),
             "--hub", str(self.hub), "--console", "https://console.example.test",
             "--root", str(self.dest)],
            cwd=ROOT, env=self.env, text=True, capture_output=True, timeout=30,
        )

    def test_collects_all_with_private_scoped_paths_and_reuses(self):
        result = self.run_collect()
        self.assertEqual(result.returncode, 0, result.stderr)
        files = sorted(self.dest.rglob("*.yaml"))
        self.assertEqual(len(files), 2)
        for path in files:
            self.assertEqual(path.read_bytes(), CONFIG)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertNotIn("private-token", result.stdout + result.stderr)
        again = self.run_collect()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(again.stdout.count("Reused workload kubeconfig"), 2)

    def test_rejects_mismatched_secret_and_preserves_existing_file(self):
        self.assertEqual(self.run_collect().returncode, 0)
        file = next(self.dest.rglob("one.yaml"))
        file.write_text("do not overwrite")
        file.chmod(0o600)
        result = self.run_collect()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("existing kubeconfig differs", result.stderr)
        self.assertEqual(file.read_text(), "do not overwrite")
        file.unlink()
        self.secrets["one-kubeconfig"]["metadata"]["labels"][LABEL + "service"] = "wrong"
        result = self.run_collect()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("identity does not match", result.stderr)
        self.assertFalse(file.exists())

    def test_fails_when_no_workload_cluster_or_untrusted_hub(self):
        self.items = []
        result = self.run_collect()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no workload RemoteClusters", result.stderr)
        self.hub.chmod(0o644)
        self.assertNotEqual(self.run_collect().returncode, 0)


if __name__ == "__main__":
    unittest.main()
