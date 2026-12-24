import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CCFResourceOrchestrationTest(unittest.TestCase):
    def test_admin_then_robot_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            playbooks = path / "playbooks"
            playbooks.mkdir()
            library = path / "library"
            library.mkdir()
            calls = path / "calls"
            source = (ROOT / "playbooks/configure-ccf-credentials-and-profiles.yml").read_text()
            source = source.replace("cldr.automation.ccf_robot_store:", "mock_robot_store:")
            (playbooks / "configure-ccf-credentials-and-profiles.yml").write_text(source)
            (library / "mock_robot_store.py").write_text('''#!/usr/bin/python3
import json
print(json.dumps({"changed": False, "exists": True, "pending": False, "target_verified": True, "credentials": {
    "api_url": "https://ccf.example.test", "domain_id": 2, "organization_id": 7,
    "name": "robot-one", "accessKey": "robot-key", "secretKey": "robot-secret"}}))
''')
            common = '''---
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.lineinfile:
        path: "{calls}"
        create: true
        line: "{label}"
{extra}
'''
            admin = '''    - ansible.builtin.assert:
        that:
          - not (awc_use_robot_for_ccf | bool)
'''
            robot = admin + '''    - ansible.builtin.set_fact:
        ccf_settings:
          api_url: https://ccf.example.test
          robot_dir: /tmp
        ccf_robot_name: robot-one
        ccf_organization_id: 7
        ccf_domain_id: 2
'''
            post = '''    - ansible.builtin.assert:
        that:
          - awc_use_robot_for_ccf | default(true) | bool
          - awc_ccf_robot_credentials.access_key == 'robot-key'
          - awc_ccf_robot_credentials.secret_key == 'robot-secret'
      no_log: true
'''
            for filename, label, extra in [
                ("configure-ccf-cloud-credential.yml", "cloud", admin),
                ("configure-ccf-robot-user.yml", "robot", robot),
                ("configure-ccf-access-profile.yml", "access", post),
                ("configure-ccf-standalone-profile.yml", "standalone", post),
                ("manage-ccf-dns-credential.yml", "dns", post),
                ("configure-ccf-certificate-profile.yml", "certificate", post),
            ]:
                (playbooks / filename).write_text(common.format(calls=calls, label=label, extra=extra))
            env = dict(os.environ, ANSIBLE_LIBRARY=str(library), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
            command = ["ansible-playbook", "-i", "localhost,", "-c", "local",
                       str(playbooks / "configure-ccf-credentials-and-profiles.yml")]
            variables = ["ccf_resources_manage_" + name + "=true" for name in
                         ("cloud", "robot", "access", "standalone", "dns", "certificate")]
            for variable in variables:
                command.extend(["-e", variable])
            result = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(),
                             ["cloud", "robot", "access", "standalone", "dns", "certificate"])
            self.assertNotIn("robot-secret", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
