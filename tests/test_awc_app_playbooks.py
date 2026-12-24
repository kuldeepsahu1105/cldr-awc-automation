import unittest
from pathlib import Path

try:
    from ansible.parsing.dataloader import DataLoader
    from ansible.playbook import Playbook
    from ansible.plugins.loader import init_plugin_loader
    from ansible.template import Templar
except ImportError:
    DataLoader = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(DataLoader, "Ansible is required to parse lifecycle playbooks")
class LifecyclePlaybookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_plugin_loader()

    def tasks(self, name):
        loader = DataLoader()
        playbook = Playbook.load(str(ROOT / "playbooks" / name), loader=loader)
        return loader, [task for block in playbook.get_plays()[0].tasks for task in block.block]

    def test_deployment_renders_reference_inputs_and_ignores_zero_workers(self):
        loader, tasks = self.tasks("deploy-awc-marketplace-application.yml")
        certificate = next(i for i, t in enumerate(tasks) if t.action == "cldr.automation.awc_app_console_certificate")
        deployment = next(i for i, t in enumerate(tasks) if t.action == "cldr.automation.awc_blueprint_deployment")
        self.assertLess(certificate, deployment)
        args = tasks[deployment].args
        self.assertEqual(args["api_version"], "v0")
        values = {
            "cloud_provider": "aws",
            "existing_cloud_credential_name": "cloud",
            "awc_app_blueprint_name": "service",
            "awc_app_cluster_name": "cluster",
            "awc_app_bastion_flavor": "small",
            "awc_app_bastion_disk_size": 30,
            "awc_app_ace_instance_info": {"engine": {"cert": "encoded"}},
            "awc_app_master_nodegroups": [{"name": "master", "count": 1}],
            "awc_app_worker_nodegroups": [{"name": "active", "count": 2}, {"name": "disabled", "count": 0}],
        }
        rendered = Templar(loader=loader, variables=values).template(args["deployment"])
        self.assertEqual(rendered["cloudCredentialName"], "AWS : cloud")
        self.assertEqual(rendered["aceInstanceInfo"]["engine"]["cert"], "encoded")
        self.assertEqual(rendered["clusterConfig"]["workerNodeGroups"], [{"name": "active", "count": 2}])

    def test_teardown_is_an_independent_entry_point(self):
        _, tasks = self.tasks("remove-awc-application-cluster.yml")
        teardown = [task for task in tasks if task.action == "cldr.automation.awc_app_teardown"]
        self.assertEqual(len(teardown), 1)
        self.assertIn("awc_app_cluster_name", teardown[0].args["cluster_name"])
        self.assertIn("awc_app_blueprint_name", teardown[0].args["experience_name"])


if __name__ == "__main__":
    unittest.main()
