import http.server
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]


class SharedServicesValidationTest(unittest.TestCase):
    def run_module(self, name, args, env, check=False):
        command = ["ansible", "localhost", "-i", "localhost,", "-c", "local",
                   "-m", "cldr.automation." + name, "-a", json.dumps(args)]
        if check:
            command.append("--check")
        result = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True)
        output = result.stdout.rsplit("=> ", 1)[-1]
        return result, json.loads(output)

    def run_playbook(self, playbook, group, variables, validate_only=True):
        variables["ansible_os_family"] = "Debian"
        variables["ansible_become"] = False
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            inventory = path / "inventory.ini"
            inventory.write_text(f"[{group}]\nlocalhost ansible_connection=local\n")
            var_file = path / "vars.json"
            var_file.write_text(json.dumps(variables))
            env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
            args = ["ansible-playbook", "-i", str(inventory),
                    str(ROOT / "playbooks" / playbook)]
            if validate_only:
                args.extend(["--tags", "validate"])
            args.extend(["-e", f"@{var_file}"])
            return subprocess.run(
                args,
                cwd=ROOT, env=env, text=True, capture_output=True,
            )

    def run_validation(self, playbook, group, variables):
        return self.run_playbook(playbook, group, variables)

    def test_nfs_requires_explicit_safe_clients(self):
        valid = self.run_validation("configure-shared-nfs.yml", "nfs_grp",
                                    {"shared_nfs_clients": ["10.0.0.0/24"]})
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
        for variables in ({}, {"shared_nfs_clients": ["10.0.0.0/24(rw)"]},
                          {"shared_nfs_clients": ["10.0.0.0/24"], "shared_nfs_path": "/srv/../etc"},
                          {"shared_nfs_clients": ["10.0.0.0/24"], "shared_nfs_path": "/srv/unsafe\n"},
                          {"shared_nfs_clients": ["10.0.0.0/24"], "shared_nfs_subdirectories": "invalid"},
                          {"shared_nfs_clients": ["not-a-network"]}):
            result = self.run_validation("configure-shared-nfs.yml", "nfs_grp", variables)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_identity_validation_and_separate_host_mode(self):
        values = {
            "shared_identity_cert_file": "/cert",
            "shared_identity_key_file": "/key",
            "shared_ldap_enabled": False,
            "shared_keycloak_hostname": "idp.example.com",
            "shared_keycloak_admin_user": "admin",
            "shared_keycloak_admin_password": "secret-value",
            "shared_keycloak_realm": "awc",
            "shared_awc_domain": "awc.example.com",
        }
        valid = self.run_validation("configure-shared-identity.yml", "idp_grp", values.copy())
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
        invalid = self.run_validation(
            "configure-shared-identity.yml", "idp_grp",
            {**values, "shared_keycloak_ldap_enabled": True},
        )
        self.assertNotEqual(invalid.returncode, 0, invalid.stdout + invalid.stderr)
        self.assertNotIn("secret-value", invalid.stdout + invalid.stderr)
        public = self.run_validation(
            "configure-shared-identity.yml", "idp_grp",
            {**values, "shared_identity_bind_address": "0.0.0.0"},
        )
        self.assertEqual(public.returncode, 0, public.stdout + public.stderr)

    def test_colocated_federation_uses_container_network(self):
        values = {
            "shared_identity_cert_file": "/cert", "shared_identity_key_file": "/key",
            "shared_ldap_hostname": "ldap.example.com", "shared_ldap_domain": "example.com",
            "shared_ldap_base_dn": "dc=example,dc=com", "shared_ldap_admin_password": "secret-value",
            "shared_keycloak_hostname": "idp.example.com", "shared_keycloak_admin_user": "admin",
            "shared_keycloak_admin_password": "secret-value", "shared_keycloak_realm": "awc",
            "shared_awc_domain": "awc.example.com", "shared_keycloak_ldap_enabled": True,
        }
        valid = self.run_validation("configure-shared-identity.yml", "idp_grp", values)
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)

    def test_shared_deployment_preflight_requires_separate_serialized_project(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            settings = path / "ccf.env"
            settings.write_text(
                "CCF_API_URL=https://ccf.example.com\nCCF_DOMAIN=example\n"
                "CCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n"
                "CCF_PROJECT_NAME=team-awc\nCCF_CLOUD_CREDENTIAL_NAME=cloud\n"
            )
            env = dict(os.environ, CCF_AUTOMATION_ENV_FILE=str(settings),
                       ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
            variables = {
                "shared_project_name": "team-shared", "shared_project_dedicated": True,
                "shared_project_deployments_serialized": True, "shared_ssh_user": "ubuntu",
                "shared_vm_quota": {"cpu": 8, "ram_gib": 32, "volume_gib": 100},
                "shared_vms": [{"name": "shared-idp", "flavor_name": "small",
                                "expected_flavor_id": "small", "image": "image-1",
                                "image_binding_id": "image-1",
                                "expected_image_name": "ubuntu", "volume_size": 30,
                                "expected_volume_size": 30, "groups": ["idp_grp", "nfs_grp"]}],
            }
            def execute(values):
                return subprocess.run(
                    ["ansible-playbook", "-i", "localhost,", "playbooks/deploy-shared-services.yml",
                     "--tags", "preflight", "-e", json.dumps(values)],
                    cwd=ROOT, env=env, text=True, capture_output=True,
                )
            valid = execute(variables)
            self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
            expanded = {**variables, "shared_vms": [
                {**variables["shared_vms"][0], "count": 2, "groups": ["custom_grp"]},
                {**variables["shared_vms"][0], "enabled": False}]}
            valid = execute(expanded)
            self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
            duplicate = {**expanded, "shared_vms": [expanded["shared_vms"][0],
                         {**variables["shared_vms"][0], "name": "shared-idp-1"}]}
            invalid = execute(duplicate)
            self.assertNotEqual(invalid.returncode, 0)
            for change in ({"shared_project_name": "team-awc"},
                           {"shared_project_deployments_serialized": False}):
                invalid = execute({**variables, **change})
                self.assertNotEqual(invalid.returncode, 0)
                self.assertNotIn("test-secret", invalid.stdout + invalid.stderr)

    def test_shared_deployment_builds_inventory_for_service_playbooks(self):
        variables = {
            "ansible_connection": "local", "ansible_become": False, "ansible_os_family": "Debian",
            "ccf_settings": {"api_url": "https://ccf.example", "ssh_public_key": "external-key",
                             "ssh_public_key_file": "", "ssh_key_dir": "/tmp"},
            "ccf_organization_id": 12, "shared_project": {"project": {"id": 34}},
            "shared_ssh_user": "ubuntu", "shared_identity_cert_file": "/cert",
            "shared_identity_key_file": "/key", "shared_ldap_enabled": False,
            "shared_keycloak_hostname": "idp.example.com", "shared_keycloak_admin_user": "admin",
            "shared_keycloak_admin_password": "secret", "shared_keycloak_realm": "awc",
            "shared_awc_domain": "awc.example.com", "shared_nfs_clients": ["10.0.0.0/24"],
            "shared_vm_results": {"results": [
                {"vm": {"name": "idp", "ip_address": "10.0.0.5"}, "item": {"groups": ["idp_grp", "nfs_grp"]}},
                {"vm": {"name": "worker", "ip_address": "10.0.0.6"},
                 "item": {"groups": ["worker_grp"], "ssh_user": "worker", "cloud_init": "secret-cloud-init"}}
            ]},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(os.path.realpath(directory))
            variables["shared_inventory_path"] = str(path / "inventory.yml")
            env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "playbooks/deploy-shared-services.yml",
                 "--start-at-task", "Add shared VMs to the in-memory inventory",
                 "--tags", "inventory,validate", "-e", json.dumps(variables)],
                cwd=ROOT, env=env, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("shared_vm_idp", result.stdout)
            self.assertIn("Validate identity configuration", result.stdout)
            self.assertIn("Validate the export configuration", result.stdout)
            inventory = subprocess.run(
                ["ansible-inventory", "-i", variables["shared_inventory_path"], "--list"],
                cwd=ROOT, env=env, text=True, capture_output=True,
            )
            self.assertEqual(inventory.returncode, 0, inventory.stdout + inventory.stderr)
            parsed = json.loads(inventory.stdout)
            self.assertEqual(parsed["_meta"]["hostvars"]["shared_vm_idp"]["ansible_host"], "10.0.0.5")
            self.assertEqual(parsed["_meta"]["hostvars"]["shared_vm_idp"]["ansible_user"], "ubuntu")
            self.assertIn("shared_vm_idp", parsed["idp_grp"]["hosts"])
            self.assertIn("shared_vm_idp", parsed["nfs_grp"]["hosts"])
            self.assertIn("shared_vm_worker", parsed["worker_grp"]["hosts"])
            self.assertEqual(parsed["_meta"]["hostvars"]["shared_vm_worker"]["ansible_user"], "worker")
            self.assertEqual(Path(variables["shared_inventory_path"]).stat().st_mode & 0o777, 0o600)
            self.assertNotIn("secret-cloud-init", Path(variables["shared_inventory_path"]).read_text())
            self.assertNotIn("secret-cloud-init", result.stdout + result.stderr)

    def test_proxy_template_respects_enabled_services(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / "Caddyfile"
            variables = json.dumps({
                "shared_ldap_enabled": False,
                "shared_keycloak_enabled": True,
                "shared_keycloak_hostname": "keycloak.example.com",
            })
            result = subprocess.run(
                ["ansible", "localhost", "-c", "local", "-m", "template",
                 "-a", f"src={ROOT / 'playbooks/templates/shared-identity.Caddyfile.j2'} dest={dest}",
                 "-e", variables],
                cwd=ROOT, text=True, capture_output=True,
                env=dict(os.environ, ANSIBLE_LOCAL_TEMP=str(Path(directory) / "ansible-tmp")),
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            content = dest.read_text()
            self.assertIn("keycloak.example.com", content)
            self.assertIn("127.0.0.1:8082", content)
            self.assertIn("bind 127.0.0.1", content)
            self.assertNotIn("8081", content)

    def test_group_mapper_reconciles_without_removing_other_mappers(self):
        state = {"components": {}, "writes": []}

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self, status, value=None, location=None):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if location:
                    self.send_header("Location", location)
                self.end_headers()
                if value is not None:
                    self.wfile.write(json.dumps(value).encode())

            def do_GET(self):
                path = urllib.parse.urlparse(self.path)
                if path.path == "/admin/realms/awc/components":
                    query = urllib.parse.parse_qs(path.query)
                    values = list(state["components"].values())
                    if "parent" in query:
                        values = [v for v in values if v.get("parentId") == query["parent"][0]]
                    if "type" in query:
                        values = [v for v in values if v.get("providerType") == query["type"][0]]
                    if "name" in query:
                        values = [v for v in values if v.get("name") == query["name"][0]]
                    self.reply(200, values)
                elif path.path.startswith("/admin/realms/awc/components/"):
                    value = state["components"].get(path.path.rsplit("/", 1)[-1])
                    self.reply(200 if value else 404, value)
                else:
                    self.reply(404)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/realms/master/protocol/openid-connect/token":
                    self.reply(200, {"access_token": "fixture-token"})
                    return
                if self.path != "/admin/realms/awc/components":
                    self.reply(404)
                    return
                component = json.loads(body)
                identifier = f"id-{len(state['components']) + 1}"
                component["id"] = identifier
                state["components"][identifier] = component
                state["writes"].append(("POST", component["name"]))
                if component.get("providerId") == "ldap":
                    state["components"]["existing"] = {
                        "id": "existing", "name": "A existing", "parentId": identifier,
                        "providerId": "user-attribute-ldap-mapper",
                        "providerType": "org.keycloak.storage.ldap.mappers.LDAPStorageMapper",
                        "config": {"ldap.attribute": ["mail"]},
                    }
                location = f"https://localhost:{self.server.server_port}{self.path}/{identifier}"
                self.reply(201, location=location)

            def do_PUT(self):
                identifier = self.path.rsplit("/", 1)[-1]
                value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state["components"][identifier] = value
                state["writes"].append(("PUT", value["name"]))
                self.reply(204)

            def do_DELETE(self):
                identifier = self.path.rsplit("/", 1)[-1]
                state["writes"].append(("DELETE", identifier))
                del state["components"][identifier]
                self.reply(204)

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                source = (ROOT / "playbooks/configure-shared-identity.yml").read_text()
                selected = source[source.index("    - name: Ensure Keycloak LDAP federation"):]
                fixture = path / "mapper.yml"
                fixture.write_text(
                    "---\n- hosts: localhost\n  gather_facts: false\n  tasks:\n"
                    + selected.replace("no_log: true", "no_log: false")
                )
                variables = {
                    "shared_keycloak_hostname": f"localhost:{server.server_port}",
                    "shared_keycloak_admin_user": "admin", "shared_keycloak_admin_password": "fixture-password",
                    "shared_keycloak_realm": "awc", "shared_keycloak_ldap_enabled": True,
                    "shared_identity_validate_certs": True, "shared_identity_ca_path": str(cert),
                    "shared_ldap_base_dn": "dc=example,dc=com",
                    "shared_ldap_admin_password": "fixture-password",
                }
                command = ["ansible-playbook", "-i", "localhost,", "-c", "local",
                           str(fixture), "-e", json.dumps(variables)]
                env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

                def run():
                    result = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

                run()
                mapper = next(v for v in state["components"].values() if v["name"] == "LDAP Group Mapper")
                self.assertEqual(mapper["config"]["groups.dn"], ["ou=groups,dc=example,dc=com"])
                self.assertEqual(mapper["config"]["membership.ldap.attribute"], ["member"])
                self.assertEqual(mapper["config"]["mode"], ["LDAP_ONLY"])
                self.assertIn("existing", state["components"])
                before = list(state["writes"])
                run()
                self.assertEqual(state["writes"], before)
                mapper["config"]["groups.dn"] = ["ou=wrong,dc=example,dc=com"]
                result = subprocess.run(command + ["--check"], cwd=ROOT, env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(state["writes"], before)
                run()
                mapper = next(v for v in state["components"].values() if v["name"] == "LDAP Group Mapper")
                self.assertEqual(mapper["config"]["groups.dn"], ["ou=groups,dc=example,dc=com"])
                self.assertIn("existing", state["components"])
                self.assertNotIn("DELETE", [method for method, _ in state["writes"]])
                before = list(state["writes"])
                run()
                self.assertEqual(state["writes"], before)
                mapper["providerId"] = "different-mapper"
                result = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("existing mapper conflicts", result.stdout)
                self.assertEqual(state["writes"], before)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_isolation_module_reports_listeners_without_attesting_safety(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            executable = path / "ss"
            executable.write_text(
                "#!/bin/sh\n"
                "printf 'tcp LISTEN 0 128 127.0.0.1:443 0.0.0.0:*\\n"
                "udp UNCONN 0 0 [::]:389 [::]:*\\n"
                "tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:*\\n'\n"
            )
            executable.chmod(0o755)
            env = dict(os.environ, PATH=f"{path}:{os.environ['PATH']}",
                       ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
            result, output = self.run_module(
                "shared_network_exposure", {"action": "inspect", "ports": [389, 443]}, env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(output["isolation_verified"])
            self.assertEqual(output["listeners"], [
                {"protocol": "udp", "address": "::", "port": 389},
                {"protocol": "tcp", "address": "127.0.0.1", "port": 443},
            ])
            result, output = self.run_module("shared_network_exposure", {"action": "enforce", "ports": [443]}, env)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(output["isolation_verified"])
            self.assertFalse(output["changed"])

    def test_standalone_profile_security_rules(self):
        state = {"rules": [{"id": 1, "name": "other", "protocol": "TCP",
                            "remoteIpPrefix": "10.0.0.0/8", "portMinRange": 80, "portMaxRange": 80}],
                 "writes": []}

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self, value):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())

            def do_GET(self):
                if self.path != "/api/v1/securitygroup/list/9" or self.headers.get("Authorization") != "Bearer fixture-token":
                    self.send_error(403)
                    return
                self.reply(state["rules"])

            def do_POST(self):
                if self.path != "/api/v1/securitygroup/create" or self.headers.get("Authorization") != "Bearer fixture-token":
                    self.send_error(403)
                    return
                value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state["writes"].append(value)
                state["rules"].append({"id": 2, **value})
                self.reply({"isError": False, "id": 2})

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
                rule = {"name": "ssh-access", "protocol": "TCP", "remote_ip_prefix": "10.0.1.0/24",
                        "port_min": 22, "port_max": 22}
                args = {"api_url": f"https://localhost:{server.server_port}", "ca_path": str(cert),
                        "token": "fixture-token", "profile_id": 9, "rules": [rule]}
                result, output = self.run_module("ccf_standalone_security_groups", args, env, check=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(output["changed"])
                self.assertEqual(state["writes"], [])
                result, output = self.run_module("ccf_standalone_security_groups", args, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(output["changed"])
                self.assertEqual(state["writes"][0]["standAloneProfileId"], 9)
                self.assertEqual(len(state["rules"]), 2)
                result, output = self.run_module("ccf_standalone_security_groups", args, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(output["changed"])
                compatible = {"name": "ssh-access", "protocol": "tcp", "remote_ip_prefix": "10.0.1.0/24",
                              "min_port": 22, "max_port": 22}
                disabled = {"name": "unused", "protocol": "udp", "remote_ip_prefix": "10.0.0.0/8",
                            "enabled": False}
                result, output = self.run_module("ccf_standalone_security_groups",
                                                 {**args, "rules": [compatible, disabled]}, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(output["changed"])
                result, output = self.run_module("ccf_standalone_security_groups",
                                                 {**args, "rules": [{**rule, "port_min": 23}]}, env)
                self.assertNotEqual(result.returncode, 0)
                for source in ("0.0.0.0/0", "::/0"):
                    result, output = self.run_module(
                        "ccf_standalone_security_groups",
                        {**args, "rules": [{**rule, "remote_ip_prefix": source}]}, env)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("Unrestricted", output["msg"])
                for source in ("0.0.0.0/0", "::/0", None):
                    state["rules"][0]["remoteIpPrefix"] = source
                    result, output = self.run_module("ccf_standalone_security_groups", args, env)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(output["changed"])
                self.assertEqual(len(state["writes"]), 1)
                self.assertNotIn("fixture-token", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_project_images_preserve_existing_bindings(self):
        state = {"images": ["existing"], "writes": [], "bad_page": False}

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self, value):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                if self.headers.get("Authorization") != "Bearer fixture-token":
                    self.send_error(403)
                    return
                if parsed.path == "/api/v1/projects":
                    values = [{"id": 42, "organizationId": 7}]
                elif parsed.path == "/api/v1/images/projects/list":
                    values = [{"id": index + 1, "projectId": 42, "imageId": image}
                              for index, image in enumerate(state["images"])]
                else:
                    self.send_error(404)
                    return
                offset = int(query["Offset"][0])
                values = values[offset:]
                total = len(values) + offset
                self.reply({"data": values, "totalCount": total, "offset": offset,
                            "limit": 100, "hasMore": state["bad_page"]})

            def do_POST(self):
                value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state["writes"].append((self.path, value))
                state["images"] = value["images"]
                self.reply({})

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
                args = {"api_url": f"https://localhost:{server.server_port}", "ca_path": str(cert),
                        "token": "fixture-token", "project_id": 42, "organization_id": 7,
                        "images": ["new"]}
                result, output = self.run_module("ccf_project_images", args, env, check=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(output["changed"])
                self.assertEqual(state["writes"], [])
                result, output = self.run_module("ccf_project_images", args, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(state["images"], ["existing", "new"])
                self.assertEqual(state["writes"], [("/api/v1/images/bind",
                                                    {"projectId": 42, "images": ["existing", "new"]})])
                result, output = self.run_module("ccf_project_images", args, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(output["changed"])
                state["bad_page"] = True
                result, output = self.run_module("ccf_project_images", args, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("incomplete", output["msg"])
                self.assertEqual(len(state["writes"]), 1)
                self.assertNotIn("fixture-token", result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_shared_vm_public_api_create_reuse_and_conflicts(self):
        state = {"vms": [], "writes": [], "incomplete": False, "fail_commit": False}

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self, value):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                if (parsed.path != "/api/v1/standalone" or query.get("ProjectId") != ["42"]
                        or query.get("OrganizationId") != ["7"]
                        or self.headers.get("Authorization") != "Bearer fixture-token"):
                    self.send_error(403)
                    return
                offset = int(query["Offset"][0])
                values = [] if state["incomplete"] else state["vms"][offset:offset + 1]
                total = len(state["vms"])
                more = offset + len(values) < total
                self.reply({"data": values, "totalCount": total, "offset": offset,
                            "limit": 100, "hasMore": more,
                            "nextOffset": offset + len(values) if more else None})

            def do_POST(self):
                if self.headers.get("Authorization") != "Bearer fixture-token":
                    self.send_error(403)
                    return
                value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state["writes"].append((self.path, value))
                if self.path == "/api/v1/standalone/create":
                    state["vms"].append({
                        "id": 13, "name": value["name"], "projectId": value["projectId"], "organizationId": 7,
                        "status": "Waiting", "flavorId": "flavor-1", "imageName": "ubuntu",
                        "volumeSize": value["volumeSize"], "publicIpEnabled": value["publicIpEnabled"],
                        "standAloneProfile": {"id": value["standAloneProfileId"]}, "ipAddress": None,
                    })
                    self.reply({"status": 200, "isError": False})
                elif self.path == "/api/v1/project-deployment/commit-vm":
                    if state["fail_commit"]:
                        self.reply({"isError": True})
                        return
                    state["vms"][0].update(status="Ready", ipAddress="10.0.0.5")
                    self.reply({})
                else:
                    self.send_error(404)

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
                args = {
                    "api_url": f"https://localhost:{server.server_port}", "ca_path": str(cert),
                    "token": "fixture-token", "project_id": 42, "organization_id": 7,
                    "name": "idp", "flavor_name": "small", "expected_flavor_id": "flavor-1",
                    "image": "image-1", "expected_image_name": "ubuntu", "volume_size": 30,
                    "expected_volume_size": 30, "standalone_profile_id": 9, "delay": 0, "retries": 2,
                }
                result, output = self.run_module("ccf_shared_vm", args, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(output["changed"])
                self.assertEqual(output["vm"]["ip_address"], "10.0.0.5")
                self.assertEqual([x[0] for x in state["writes"]],
                                 ["/api/v1/standalone/create", "/api/v1/project-deployment/commit-vm"])
                before = list(state["writes"])
                result, output = self.run_module("ccf_shared_vm", args, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(output["changed"])
                self.assertEqual(state["writes"], before)
                other = {**state["vms"][0], "id": 14, "name": "other", "status": "Ready"}
                state["vms"].insert(0, other)
                result, output = self.run_module("ccf_shared_vm", args, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(output["changed"])
                state["vms"].pop(0)
                result, output = self.run_module("ccf_shared_vm", {**args, "image": "other",
                                                                  "expected_image_name": "different"}, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("differ", output["msg"])
                result, output = self.run_module("ccf_shared_vm", {**args, "cloud_init": "not-verifiable"}, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cannot be verified", output["msg"])
                result, output = self.run_module(
                    "ccf_shared_vm", {**args, "cloud_init": "not-verifiable", "allow_unverified_reuse": True}, env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(output["changed"])
                self.assertIn("not verified", result.stdout + result.stderr)
                state["incomplete"] = True
                result, output = self.run_module("ccf_shared_vm", args, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("incomplete", output["msg"])
                self.assertEqual(state["writes"], before)
                self.assertNotIn("fixture-token", result.stdout + result.stderr)
                state["incomplete"] = False
                state["vms"].clear()
                state["vms"].append({**other, "status": "Waiting"})
                result, output = self.run_module("ccf_shared_vm", args, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("project-scoped commit", output["msg"])
                self.assertEqual(state["writes"], before)
                state["vms"].clear()
                state["fail_commit"] = True
                result, output = self.run_module("ccf_shared_vm", args, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(output["changed"])
                self.assertIn("inspect CCF", output["msg"])
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
