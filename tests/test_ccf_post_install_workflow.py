import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is required")
class PostInstallWorkflowTest(unittest.TestCase):
    def test_ingress_changes_are_rejected_and_checks_are_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            executable = path / "kubectl"
            executable.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "args = sys.argv[1:]\n"
                "with open(os.environ['MOCK_LOG'], 'a') as f: f.write(json.dumps(args) + '\\n')\n"
                "if args[:4] != ['--kubeconfig', '/secure/ccf', '--context', 'ccf-context']: sys.exit(9)\n"
                "if 'get' in args:\n"
                " kind = args[args.index('get') + 1]\n"
                " meta = {'name':'worker', 'namespace':'ccf', 'generation':1}\n"
                " status = {'observedGeneration':1, 'replicas':1, 'updatedReplicas':1, "
                "'readyReplicas':1, 'availableReplicas':1, 'currentRevision':'r', 'updateRevision':'r', "
                "'desiredNumberScheduled':1, 'currentNumberScheduled':1, 'numberReady':1, "
                "'numberAvailable':1, 'updatedNumberScheduled':1}\n"
                " item = {'metadata':meta, 'spec':{'replicas':1}, 'status':status}\n"
                " if kind == 'ingresses.networking.k8s.io':\n"
                "  item = {'metadata':{'namespace':'ccf'},'spec':{'rules':[{'host':'app.ccf.example.test'}]}}\n"
                " print(json.dumps({'metadata':{},'items':[item]})); sys.exit(0)\n"
                "sys.exit(8)\n", encoding="utf-8")
            executable.chmod(0o755)
            log = path / "commands"
            env = dict(os.environ, PATH=str(path) + os.pathsep + os.environ["PATH"],
                       MOCK_LOG=str(log),
                       ANSIBLE_LOCAL_TEMP=str(path / "ansible"))
            variables = {"ccf_post_install_kubeconfig": "/secure/ccf", "ccf_post_install_context": "ccf-context",
                         "ccf_post_install_hosts": ["app.ccf.example.test"],
                         "ccf_post_install_retries": 1, "ccf_post_install_delay": 0}

            def run():
                return subprocess.run(
                    ["ansible-playbook", "-i", "localhost,", "playbooks/verify-ccf-post-install.yml",
                     "-e", json.dumps(variables)],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=90)

            variables["ccf_post_install_apply_ingresses"] = True
            denied = run()
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn("Ingress mutations are not supported", denied.stdout)
            self.assertFalse(log.exists())
            variables["ccf_post_install_apply_ingresses"] = False
            variables["ccf_post_install_urls"] = ["http://invalid.example.test"]
            self.assertNotEqual(run().returncode, 0)
            self.assertFalse(log.exists())
            del variables["ccf_post_install_urls"]
            variables.update(ccf_post_install_check_workloads=True, ccf_post_install_namespaces=["ccf"])
            checks = run()
            self.assertEqual(checks.returncode, 0, checks.stdout + checks.stderr)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertTrue(all("get" in call for call in calls))
            self.assertEqual(sum("get" in call for call in calls), 4)


if __name__ == "__main__":
    unittest.main()
