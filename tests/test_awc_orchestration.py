import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "playbooks"
MOCK_STORE = r'''#!/usr/bin/python3
import json
print(json.dumps({"changed": False, "exists": True, "pending": False, "target_verified": True,
                  "credentials": {"accessKey": "robot-key", "secretKey": "robot-secret"}}))
raise SystemExit(0)
'''


class AwcOrchestrationTest(unittest.TestCase):
    def test_stages_and_credential_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            tests_playbooks = path / "playbooks"
            tests_playbooks.mkdir()
            (tests_playbooks / "tasks").mkdir()
            (path / "scripts").mkdir()
            (path / "library").mkdir()
            calls = path / "calls"
            env_file = path / "awc.env"
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith("CCF_") and key not in ("AWC_ENV_FILE", "PREFIX")}
            env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"),
                       ANSIBLE_LIBRARY=str(path / "library"),
                       AWC_TEST_ROBOT_KEY="robot-key", AWC_TEST_ROBOT_SECRET="robot-secret")
            for entry in ("deploy-ccf-cluster-and-install-awc-app.yml", "bootstrap-awc-ccf-credentials.yml", "configure-awc-profiles-and-deploy-awc.yml"):
                source = (PLAYBOOKS / entry).read_text()
                source = source.replace("cldr.automation.ccf_robot_store:", "awc_mock_store:")
                source = source.replace("cldr.automation.ccf_project:", "awc_mock_project:")
                source = source.replace("cldr.automation.ccf_kubeconfig:", "awc_mock_kubeconfig:")
                (tests_playbooks / entry).write_text(source)
            shutil.copy(PLAYBOOKS / "tasks/awc-load-env.yml", tests_playbooks / "tasks/awc-load-env.yml")
            shutil.copy(PLAYBOOKS / "tasks/awc-select-robot-credentials.yml",
                        tests_playbooks / "tasks/awc-select-robot-credentials.yml")
            shutil.copy(PLAYBOOKS / "tasks/ccf-certificate-input-validation.yml",
                        tests_playbooks / "tasks/ccf-certificate-input-validation.yml")
            shutil.copy(ROOT / "scripts/read-env.py", path / "scripts/read-env.py")
            (path / "library/awc_mock_store.py").write_text(MOCK_STORE)
            (path / "library/awc_mock_project.py").write_text('''#!/usr/bin/python3
from ansible.module_utils.basic import AnsibleModule
m = AnsibleModule(argument_spec={
    "action": {}, "api_url": {}, "organization_id": {"type": "int"}, "name": {},
    "cloud_credential_name": {}, "access_profile_name": {},
    "dns_credential_id": {"type": "int"}, "certificate_profile_id": {"type": "int"},
    "access_key": {"no_log": True}, "secret_key": {"no_log": True},
    "token": {"no_log": True}, "ca_path": {}})
if (m.params["action"] != "inspect" or m.params["name"] != "test-awc"
        or m.params["organization_id"] != 7 or m.params["dns_credential_id"] != 9
        or m.params["certificate_profile_id"] != 10):
    m.fail_json(msg="wrong project selector")
m.exit_json(changed=False, project={"id": 42, "name": "test-awc"})
''')
            (path / "library/awc_mock_kubeconfig.py").write_text('''#!/usr/bin/python3
from ansible.module_utils.basic import AnsibleModule
m = AnsibleModule(argument_spec={
    "api_url": {}, "project_id": {"type": "int"}, "name": {}, "dest": {},
    "access_key": {"no_log": True}, "secret_key": {"no_log": True},
    "token": {"no_log": True}, "ca_path": {}})
if m.params["project_id"] != 42 or m.params["dest"] != "/tmp/awc-test-kubeconfig":
    m.fail_json(msg="wrong kubeconfig target")
m.exit_json(changed=False)
''')

            stub = '''---
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - name: Record {label}
      ansible.builtin.lineinfile:
        path: "{calls}"
        create: true
        line: "{label}"
{extra}
'''
            robot = '''    - ansible.builtin.set_fact:
        ccf_robot_name: test-robot
        ccf_organization_id: 7
        ccf_domain_id: 2
'''
            dns = '''    - ansible.builtin.assert:
        that:
          - ccf_dns_credential_action == expected_dns_action | default('lookup')
          - ccf_dns_provider | default('aws') != 'cloudflare' or ccf_dns_zone_type is not defined
          - ccf_dns_provider | default('aws') != 'cloudflare' or ccf_dns_use_lets_encrypt is not defined
    - ansible.builtin.set_fact:
        ccf_dns_credential_result:
          resource: {id: 9, name: test-dns}
'''
            certificate = '''    - ansible.builtin.set_fact:
        ccf_certificate_result:
          resource: {id: 10, name: test-cert}
'''
            cluster = '''    - ansible.builtin.assert:
        that:
          - ccf_project_dns_credential_id | int == 9
          - ccf_project_certificate_profile_id | int == 10
          - ccf_project_dns_enabled | bool
          - not ccf_project_cert_trust_enabled | bool
    - ansible.builtin.set_fact:
        ccf_cluster_project:
          project: {id: 42, name: test-awc}
'''
            check_robot = '''    - ansible.builtin.import_tasks: tasks/awc-load-env.yml
    - ansible.builtin.assert:
        that:
          - ccf_settings.email == ('admin@example.com' if awc_resource_auth | default('robot') == 'admin' else '')
          - ccf_settings.password == ('admin-secret' if awc_resource_auth | default('robot') == 'admin' else '')
          - ccf_settings.access_key == ('' if awc_resource_auth | default('robot') == 'admin' else 'robot-key')
          - ccf_settings.secret_key == ('' if awc_resource_auth | default('robot') == 'admin' else 'robot-secret')
      no_log: true
'''
            catalog = '''    - ansible.builtin.assert:
        that:
          - awc_catalog_project == 'test-awc'
          - awc_catalog_robot_access_key == 'robot-key'
          - awc_catalog_robot_secret_key == 'robot-secret'
          - awc_catalog_kubeconfig == '/tmp/awc-test-kubeconfig'
          - awc_catalog_dns_credential_id | int == 9
          - awc_catalog_certificate_profile_id | int == 10
      no_log: true
'''
            helm = '''    - ansible.builtin.assert:
        that:
          - ccf_awc_project_id | int == 42
          - awc_taikun_robot_access_key == 'robot-key'
          - awc_taikun_robot_secret_key == 'robot-secret'
          - ccf_awc_kubeconfig_path == '/tmp/awc-test-kubeconfig'
      no_log: true
'''
            for name, label, extra in [
                ("configure-ccf-cloud-credential.yml", "cloud", '''    - ansible.builtin.import_tasks: tasks/awc-load-env.yml
    - ansible.builtin.assert:
        that:
          - ccf_settings.email == 'admin@example.com'
          - ccf_cloud_credential_name == 'cloud-test'
      no_log: true
'''),
                ("configure-ccf-robot-user.yml", "robot", robot),
                ("configure-ccf-access-profile.yml", "profile", check_robot),
                ("manage-ccf-dns-credential.yml", "dns", check_robot + dns),
                ("configure-ccf-certificate-profile.yml", "certificate", check_robot + certificate),
                ("deploy-ccf-cluster.yml", "cluster", check_robot + cluster),
                ("install-awc-app-with-ccf-catalog.yml", "catalog", check_robot + catalog),
                ("install-awc-app-with-helm.yml", "helm", check_robot + helm),
            ]:
                content = stub.format(label=label, calls=calls, extra=extra)
                if name == "install-awc-app-with-ccf-catalog.yml":
                    content = content.replace("  tasks:\n",
                                              "  vars:\n    awc_catalog_certificate_profile_id: ''\n  tasks:\n", 1)
                (tests_playbooks / name).write_text(content)

            for entry in ("deploy-ccf-cluster-and-install-awc-app.yml", "configure-awc-profiles-and-deploy-awc.yml"):
                wrapper = '''---
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.set_fact:
        awc_ccf_robot_credentials:
          access_key: "{{ lookup('env', 'AWC_TEST_ROBOT_KEY') }}"
          secret_key: "{{ lookup('env', 'AWC_TEST_ROBOT_SECRET') }}"
      no_log: true
- ansible.builtin.import_playbook: ''' + entry + "\n"
                (tests_playbooks / ("preconfigured-" + entry)).write_text(wrapper)
            (tests_playbooks / "installer-configured.yml").write_text('''---
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.set_fact:
        awc_taikun_robot_access_key: "{{ lookup('env', 'AWC_TEST_ROBOT_KEY') }}"
        awc_taikun_robot_secret_key: "{{ lookup('env', 'AWC_TEST_ROBOT_SECRET') }}"
      no_log: true
- ansible.builtin.import_playbook: deploy-ccf-cluster-and-install-awc-app.yml
''')

            def run(entry, method, *extra, dns_aws_options=True, inventory="localhost,", issuer="self-signed"):
                calls.write_text("")
                dns_options = (["-e", "ccf_dns_zone_type=private", "-e", "ccf_dns_use_lets_encrypt=false"]
                               if dns_aws_options else [])
                issuer_options = ["-e", "ccf_certificate_issuer=" + issuer] if issuer else []
                result = subprocess.run(
                    ["ansible-playbook", "-i", inventory, str(tests_playbooks / entry),
                     "-e", "awc_deployment_method=" + method,
                     "-e", "ccf_dns_credential_name=test-dns",
                     "-e", "ccf_dns_credential_domain=example.test",
                     *dns_options,
                     "-e", "ccf_certificate_name=test-cert",
                     *issuer_options,
                     "-e", "ccf_project_dns_enabled=true",
                     "-e", "ccf_project_cert_trust_enabled=false",
                     "-e", "ccf_cluster_kubeconfig_path=/tmp/awc-test-kubeconfig", *extra],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=90,
                )
                self.assertNotIn("robot-secret", result.stdout + result.stderr)
                self.assertNotIn("admin-secret", result.stdout + result.stderr)
                return result

            common = ("CCF_API_URL=https://ccf.example.com\nCCF_DOMAIN=example\nPREFIX=team\nCCF_PROJECT_NAME=test-awc\n"
                      "CCF_CLOUD_CREDENTIAL_NAME=cloud-test\n")
            env_file.write_text(common + "CCF_EMAIL=admin@example.com\nCCF_PASSWORD=admin-secret\n")
            cert, key = path / "approved-ca.pem", path / "test-ca.key"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1", "-subj", "/CN=test-ca"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            bundle = [{"name": "test-root", "pem_bundle": cert.read_text()}]
            for entry in ("deploy-ccf-cluster-and-install-awc-app.yml", "configure-awc-profiles-and-deploy-awc.yml"):
                result = run(entry, "helm", issuer=None)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls.read_text(), "")
                result = run(entry, "helm", "-e", "ccf_certificate_acme_email=ops@example.test", issuer=None)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls.read_text(), "")
                invalid = [{"name": "test-root", "pem_bundle": "PRIVATE-TEST-MATERIAL"}]
                result = run(entry, "helm", "-e", "ccf_certificate_acme_email=ops@example.test",
                             "-e", json.dumps({"ccf_certificate_trust_bundle": invalid}), issuer=None)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("PRIVATE-TEST-MATERIAL", result.stdout + result.stderr)
                self.assertEqual(calls.read_text(), "")
            for server in (None, "staging"):
                server_options = ["-e", "ccf_certificate_acme_server=" + server] if server else []
                result = run("deploy-ccf-cluster-and-install-awc-app.yml", "helm", "-e", "ccf_certificate_acme_email=ops@example.test",
                             *server_options,
                             "-e", json.dumps({"ccf_certificate_trust_bundle": bundle}), issuer=None)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls.read_text().splitlines(), ["robot", "profile", "dns", "certificate", "cluster", "helm"])
            result = run("deploy-ccf-cluster-and-install-awc-app.yml", "helm", "-e", "ccf_certificate_action=lookup", issuer="custom-issuer")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ["robot", "profile", "dns", "certificate", "cluster", "helm"])

            result = run("deploy-ccf-cluster-and-install-awc-app.yml", "catalog")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ["robot", "profile", "dns", "certificate", "cluster", "catalog"])

            for stage, expected in (
                ("resources", ["robot", "profile", "dns", "certificate"]),
                ("cluster", ["robot", "profile", "dns", "certificate", "cluster"]),
            ):
                result = run("deploy-ccf-cluster-and-install-awc-app.yml", "catalog", "-e", "awc_provision_stage=" + stage)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls.read_text().splitlines(), expected)

            result = run("deploy-ccf-cluster-and-install-awc-app.yml", "catalog",
                         "-e", "awc_provision_stage=install-existing",
                         "-e", "ccf_dns_credential_action=lookup",
                         "-e", "ccf_certificate_action=lookup")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ["robot", "dns", "certificate", "catalog"])

            result = run("deploy-ccf-cluster-and-install-awc-app.yml", "helm", "-e", "awc_resource_auth=admin")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ["robot", "profile", "dns", "certificate", "cluster", "helm"])

            result = run("deploy-ccf-cluster-and-install-awc-app.yml", "helm", "-e", "awc_cloud_credential_action=ensure_aws",
                         "-e", "ccf_cloud_aws_region=us-east-1", "-e", "ccf_cloud_vpc_id=vpc-example",
                         "-e", "ccf_dns_credential_action=ensure", "-e", "expected_dns_action=ensure")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(),
                             ["cloud", "robot", "profile", "dns", "certificate", "cluster", "helm"])

            result = run("deploy-ccf-cluster-and-install-awc-app.yml", "helm", "-e", "awc_cloud_credential_action=ensure",
                         "-e", "ccf_cloud_provider=azure")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(),
                             ["cloud", "robot", "profile", "dns", "certificate", "cluster", "helm"])
            result = run("deploy-ccf-cluster-and-install-awc-app.yml", "helm", "-e", "awc_cloud_credential_action=ensure_aws",
                         "-e", "ccf_cloud_provider=azure")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(calls.read_text(), "")

            for entry in ("preconfigured-deploy-ccf-cluster-and-install-awc-app.yml", "preconfigured-configure-awc-profiles-and-deploy-awc.yml"):
                result = run(entry, "helm", "-e", "awc_resource_auth=admin")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls.read_text().splitlines(), ["profile", "dns", "certificate", "cluster", "helm"])

            for auth in ("admin", "robot"):
                result = run("installer-configured.yml", "helm", "-e", "awc_resource_auth=" + auth)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls.read_text().splitlines(), ["profile", "dns", "certificate", "cluster", "helm"])

            result = run("bootstrap-awc-ccf-credentials.yml", "catalog")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ["robot"])
            result = run("configure-awc-profiles-and-deploy-awc.yml", "helm")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(calls.read_text(), "")

            env_file.write_text(common + "CCF_ACCESS_KEY=robot-key\nCCF_SECRET_KEY=robot-secret\n")
            for entry in ("deploy-ccf-cluster-and-install-awc-app.yml", "configure-awc-profiles-and-deploy-awc.yml"):
                result = run(entry, "helm")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls.read_text().splitlines(), ["profile", "dns", "certificate", "cluster", "helm"])
            result = run("configure-awc-profiles-and-deploy-awc.yml", "helm", "-e", "ccf_dns_credential_action=ensure",
                         "-e", "expected_dns_action=ensure", "-e", "ccf_dns_provider=cloudflare",
                         dns_aws_options=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ["profile", "dns", "certificate", "cluster", "helm"])
            inventory = path / "inventory"
            inventory.write_text("[all]\nlocalhost ansible_connection=local\n[all:vars]\n"
                                 "ccf_dns_credential_action=ensure\nexpected_dns_action=ensure\n")
            result = run("configure-awc-profiles-and-deploy-awc.yml", "helm", inventory=str(inventory))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ["profile", "dns", "certificate", "cluster", "helm"])
            result = run("configure-awc-profiles-and-deploy-awc.yml", "helm", "-e", "ccf_awc_project_id=43")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(calls.read_text().splitlines(), ["profile", "dns", "certificate", "cluster"])


if __name__ == "__main__":
    unittest.main()
