import http.server
from email import policy
from email.parser import BytesParser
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


class CCFResourceHandoffTest(unittest.TestCase):
    def test_resource_ids_are_available_to_following_plays(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"deny_create": False, "posts": [], "gcp": [], "gcp_form": None, "gcp_subnets": [], "cloud": [{
                "id": 21, "name": "example-aws", "organizationId": 7, "region": "us-east-1",
                "vpcMode": "Import", "importedVpcId": "vpc-1", "isLocked": False}],
                "dns": {"id": 20, "name": "example-dns", "organizationId": 7, "providerType": "aws",
                        "domainFilter": "example.test", "awsZoneType": "public", "useLetsEncrypt": False,
                        "isLocked": False}}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, obj):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(obj).encode())

                def do_GET(self):
                    if self.headers.get("Authorization") not in (
                            "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=", "Bearer admin-token"):
                        self.send_error(401)
                        return
                    endpoint = urllib.parse.urlparse(self.path).path
                    inventories = {
                        "/api/v1/certificate-profiles/list": {
                            "id": 19, "name": "example-cert", "organizationId": 7, "issuerMode": "self-signed"},
                        "/api/v1/dnscredentials/list": state["dns"],
                    }
                    if endpoint == "/api/v1/users/userinfo":
                        result = {"data": {"domain": {"domainId": 2}}}
                    elif endpoint == "/api/v1/organizations/list":
                        result = [{"id": 7, "name": "org", "domainId": 2}]
                    elif endpoint in inventories:
                        data = [inventories[endpoint]] if inventories[endpoint] is not None else []
                        result = {"data": data, "offset": 0, "totalCount": len(data),
                                  "hasMore": False, "nextOffset": None}
                    elif endpoint == "/api/v1/aws/list":
                        result = {"data": state["cloud"], "offset": 0, "totalCount": len(state["cloud"]),
                                  "hasMore": False, "nextOffset": None}
                    elif endpoint == "/api/v1/googlecloud/list":
                        result = {"data": state["gcp"], "offset": 0, "totalCount": len(state["gcp"]),
                                  "hasMore": False, "nextOffset": None}
                    else:
                        self.send_error(404)
                        return
                    self.respond(result)

                def do_POST(self):
                    if self.path == "/api/v1/googlecloud/create":
                        if self.headers.get("Authorization") != "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                            self.send_error(403)
                            return
                        raw = self.rfile.read(int(self.headers["Content-Length"]))
                        content_type = self.headers["Content-Type"]
                        message = BytesParser(policy=policy.default).parsebytes(
                            ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + raw)
                        state["gcp_subnets"] = [part.get_payload(decode=True) for part in message.iter_parts()
                                                if part.get_param("name", header="content-disposition") == "subnets"]
                        form = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                                for part in message.iter_parts()}
                        state["gcp_form"] = form
                        gcp_id = 23 + len(state["gcp"])
                        state["gcp"].append({"id": gcp_id, "name": form["name"].decode(),
                                             "organizationId": int(form["organizationId"]), "isLocked": False,
                                             "region": form["region"].decode(),
                                             "availabilityZonesCount": int(form["azCount"]),
                                             "vpcMode": form.get("vpcMode", b"Create").decode()})
                        self.respond({"id": str(gcp_id), "isError": False})
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    if self.path == "/api/v1/dnscredentials":
                        if self.headers.get("Authorization") != "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                            self.send_error(403)
                            return
                        state["posts"].append(body)
                        state["dns"] = {"id": 24, "name": body["name"], "organizationId": body["organizationId"],
                                        "providerType": body["providerType"], "domainFilter": body["domainFilter"],
                                        "isLocked": False, "awsZoneType": body["awsZoneType"],
                                        "useLetsEncrypt": body["useLetsEncrypt"], "authMethod": body["authMethod"],
                                        "authVariant": body["authVariant"]}
                        self.respond({"id": "24", "isError": False})
                        return
                    if self.path == "/api/v1/auth/login":
                        if body != {"email": "admin@example.test", "password": "admin-secret",
                                    "domainName": "example"}:
                            self.send_error(401)
                            return
                        self.respond({"token": "admin-token"})
                        return
                    if self.path != "/api/v1/aws/create" or self.headers.get("Authorization") != "Bearer admin-token":
                        self.send_error(403)
                        return
                    state["posts"].append(body)
                    if state["deny_create"]:
                        self.send_error(403)
                        return
                    created_id = 21 + len(state["cloud"])
                    state["cloud"].append({"id": created_id, "name": body["name"], "organizationId": body["organizationId"],
                                           "region": body["awsRegion"], "vpcMode": body["vpcMode"],
                                           "importedVpcId": body["importedVpcId"], "isLocked": False,
                                           "ipMode": body["ipMode"], "availabilityZonesCount": body["azCount"]})
                    self.respond({"id": str(created_id), "isError": False})

                def log_message(self, *_):
                    pass

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env_file = path / "awc.env"
                env_file.write_text(
                    f"CCF_API_URL=https://localhost:{server.server_port}\nCCF_CA_FILE={cert}\n"
                    "CCF_DOMAIN=example\nCCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n"
                )
                workflow = path / "workflow.yml"
                workflow.write_text(
                    f"- import_playbook: {ROOT}/playbooks/configure-ccf-credentials-and-profiles.yml\n"
                    "- hosts: localhost\n  gather_facts: false\n  tasks:\n"
                    "    - ansible.builtin.assert:\n        that:\n"
                    "          - ccf_dns_credential_id | int == 20\n"
                    "          - ccf_certificate_profile_id | int == 19\n"
                    "          - ccf_cloud_credential_id | int == 21\n"
                )
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("CCF_") and k not in ("PREFIX", "AWC_ENV_FILE")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))
                values = {"ccf_dns_credential_name": "example-dns", "ccf_dns_credential_domain": "example.test",
                          "ccf_resources_manage_dns": True, "ccf_resources_manage_certificate": True,
                          "ccf_resources_manage_cloud": True,
                          "ccf_dns_zone_type": "public", "ccf_dns_use_lets_encrypt": False,
                          "ccf_certificate_name": "example-cert", "ccf_certificate_issuer": "self-signed",
                          "ccf_cloud_credential_name": "example-aws", "ccf_cloud_aws_region": "us-east-1",
                          "ccf_cloud_vpc_id": "vpc-1"}
                result = subprocess.run(
                    ["ansible-playbook", "-i", str(ROOT / "inventory/hosts.yml"), str(workflow),
                     "-e", json.dumps(values)], cwd=ROOT, env=env, text=True, capture_output=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                state["dns"] = {"id": 20, "name": "example-dns", "organizationId": 7,
                                "providerType": "cloudflare", "domainFilter": "example.test", "isLocked": False}
                env["AWS_ACCESS_KEY_ID"] = "unused-aws-key"
                env["AWS_SECRET_ACCESS_KEY"] = "unused-aws-secret"
                lookup = subprocess.run(
                    ["ansible-playbook", "-i", str(ROOT / "inventory/hosts.yml"),
                     str(ROOT / "playbooks/manage-ccf-dns-credential.yml"), "-e", json.dumps({
                         "ccf_dns_credential_action": "lookup", "ccf_dns_credential_name": "example-dns",
                         "ccf_dns_credential_domain": "app.example.test", "ccf_dns_zone_type": "private",
                         "ccf_dns_use_lets_encrypt": True, "ccf_dns_hosted_zone_id": "ZEXAMPLE",
                         "ccf_dns_aws_region": "us-east-1"})],
                    cwd=ROOT, env=env, text=True, capture_output=True,
                )
                self.assertEqual(lookup.returncode, 0, lookup.stdout + lookup.stderr)
                self.assertIn("cloudflare", lookup.stdout)
                self.assertNotIn("unused-aws-secret", lookup.stdout)
                state["dns"] = None
                identity_vars = {"ccf_dns_credential_name": "identity-dns",
                                 "ccf_dns_credential_domain": "example.test", "ccf_dns_zone_type": "public",
                                 "ccf_dns_use_lets_encrypt": False, "ccf_dns_hosted_zone_id": "ZTEST",
                                 "ccf_dns_aws_region": "us-east-1",
                                 "ccf_dns_provider_config": {"authMethod": "workload-identity", "authVariant": "irsa",
                                                             "awsRoleArn": "arn:aws:iam::123456789012:role/dns"}}
                identity = subprocess.run(
                    ["ansible-playbook", "-i", str(ROOT / "inventory/hosts.yml"),
                     str(ROOT / "playbooks/manage-ccf-dns-credential.yml"), "-e", json.dumps(identity_vars)],
                    cwd=ROOT, env=env, text=True, capture_output=True,
                )
                self.assertEqual(identity.returncode, 0, identity.stdout + identity.stderr)
                self.assertIsNone(state["posts"][-1]["accessKeyId"])
                self.assertIsNone(state["posts"][-1]["secretAccessKey"])
                self.assertEqual(state["posts"][-1]["authVariant"], "irsa")
                service_account = path / "service-account.json"
                service_account.write_text('{"type":"service_account","private_key":"gcp-secret"}')
                gcp_vars = {"ccf_cloud_credential_name": "example-gcp", "ccf_cloud_provider": "gcp",
                            "ccf_cloud_provider_config": {"region": "us-east1", "azCount": 2, "vpcMode": "Import",
                                                          "subnets": ["subnet-a", "subnet-b"]},
                            "ccf_cloud_gcp_service_account_file": str(service_account),
                            "ccf_cloud_aws_region": "ignored", "ccf_cloud_vpc_id": "ignored"}
                gcp_command = ["ansible-playbook", "-i", str(ROOT / "inventory/hosts.yml"),
                               str(ROOT / "playbooks/configure-ccf-cloud-credential.yml"), "-e", json.dumps(gcp_vars)]
                gcp_created = subprocess.run(gcp_command, cwd=ROOT, env=env, text=True, capture_output=True)
                self.assertEqual(gcp_created.returncode, 0, gcp_created.stdout + gcp_created.stderr)
                self.assertEqual(json.loads(state["gcp_form"]["config"]), json.loads(service_account.read_text()))
                self.assertEqual(state["gcp_form"]["region"], b"us-east1")
                self.assertEqual(state["gcp_subnets"], [b"subnet-a", b"subnet-b"])
                unverifiable = subprocess.run(gcp_command, cwd=ROOT, env=env, text=True, capture_output=True)
                self.assertNotEqual(unverifiable.returncode, 0)
                del gcp_vars["ccf_cloud_provider_config"]["subnets"]
                gcp_command[-1] = json.dumps(gcp_vars)
                gcp_reused = subprocess.run(gcp_command, cwd=ROOT, env=env, text=True, capture_output=True)
                self.assertEqual(gcp_reused.returncode, 0, gcp_reused.stdout + gcp_reused.stderr)
                bundle = path / "gcp-bundle.json"
                bundle.write_text(json.dumps({"credential": {"private_key_json": service_account.read_text()}}))
                json_vars = {**gcp_vars, "ccf_cloud_credential_name": "example-gcp-json",
                             "ccf_cloud_gcp_service_account_json":
                                 "{{ (lookup('ansible.builtin.file', '" + str(bundle) +
                                 "') | from_json).credential.private_key_json }}"}
                del json_vars["ccf_cloud_gcp_service_account_file"]
                gcp_command[-1] = json.dumps(json_vars)
                gcp_from_json = subprocess.run(gcp_command, cwd=ROOT, env=env, text=True, capture_output=True)
                self.assertEqual(gcp_from_json.returncode, 0, gcp_from_json.stdout + gcp_from_json.stderr)
                self.assertEqual(json.loads(state["gcp_form"]["config"]), json.loads(service_account.read_text()))
                self.assertNotIn("gcp-secret", gcp_created.stdout + gcp_created.stderr + gcp_reused.stdout
                                 + gcp_from_json.stdout + gcp_from_json.stderr)
                env_file.write_text(
                    f"CCF_API_URL=https://localhost:{server.server_port}\nCCF_CA_FILE={cert}\n"
                    "CCF_DOMAIN=example\nCCF_EMAIL=admin@example.test\nCCF_PASSWORD=admin-secret\n"
                )
                env["AWS_ACCESS_KEY_ID"] = "aws-test-key"
                env["AWS_SECRET_ACCESS_KEY"] = "aws-test-secret"
                create_vars = {"ccf_cloud_credential_name": "created-aws", "ccf_cloud_aws_region": "us-east-1",
                               "ccf_cloud_vpc_id": "vpc-1", "ccf_cloud_private_only": True,
                               "ccf_cloud_ip_mode": "Ipv4", "ccf_cloud_az_count": 1,
                               "ccf_cloud_subnets": [{"awsSubnetId": "subnet-1", "subnetType": "Private"}]}
                command = ["ansible-playbook", "-i", str(ROOT / "inventory/hosts.yml"),
                           str(ROOT / "playbooks/configure-ccf-cloud-credential.yml"), "-e"]
                created = subprocess.run(command + [json.dumps(create_vars)], cwd=ROOT, env=env,
                                         text=True, capture_output=True)
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(state["posts"][-1]["name"], "created-aws")
                create_vpc_vars = {"ccf_cloud_credential_name": "created-vpc", "ccf_cloud_aws_region": "us-east-1",
                                   "ccf_cloud_vpc_mode": "Create", "ccf_cloud_private_only": False,
                                   "ccf_cloud_ip_mode": "Ipv4", "ccf_cloud_az_count": 1}
                created_vpc = subprocess.run(command + [json.dumps(create_vpc_vars)], cwd=ROOT, env=env,
                                             text=True, capture_output=True)
                self.assertEqual(created_vpc.returncode, 0, created_vpc.stdout + created_vpc.stderr)
                self.assertEqual(state["posts"][-1]["vpcMode"], "Create")
                self.assertIsNone(state["posts"][-1]["importedVpcId"])
                self.assertIsNone(state["posts"][-1]["subnets"])
                state["deny_create"] = True
                create_vars["ccf_cloud_credential_name"] = "denied-aws"
                denied = subprocess.run(command + [json.dumps(create_vars)], cwd=ROOT, env=env,
                                        text=True, capture_output=True)
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn("HTTP 403", denied.stdout)
                self.assertNotIn("admin-secret", created.stdout + denied.stdout)
                self.assertNotIn("aws-test-secret", created.stdout + denied.stdout)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
