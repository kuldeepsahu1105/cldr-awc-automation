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


class CCFResourcesTest(unittest.TestCase):
    def test_independent_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            state = {"certificates": [], "dns": [], "cloud": [], "writes": [],
                     "invalid_page": False, "confirm": True, "auth": [], "deny": None}

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, obj):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(obj).encode())

                def do_GET(self):
                    auth = self.headers.get("Authorization")
                    state["auth"].append((self.path, auth))
                    if auth not in ("Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=", "Bearer admin-token"):
                        self.send_error(401)
                        return
                    parsed = urllib.parse.urlparse(self.path)
                    query = urllib.parse.parse_qs(parsed.query)
                    if parsed.path == state["deny"]:
                        self.send_error(403)
                        return
                    if parsed.path == "/api/v1/users/userinfo":
                        self.respond({"data": {"domain": {"domainId": 2}}})
                    elif parsed.path == "/api/v1/organizations/list":
                        self.respond([{"id": 7, "name": "org", "domainId": 2}])
                    elif parsed.path == "/api/v1/certificate-profiles/19/trust-bundle":
                        self.respond({"items": state["certificates"][0].get("trustBundle", [])})
                    elif parsed.path in ("/api/v1/certificate-profiles/list", "/api/v1/dnscredentials/list",
                                         "/api/v1/aws/list"):
                        assert query["OrganizationId"] == ["7"]
                        kind = ("certificates" if "certificate-profiles" in parsed.path else
                                "dns" if "dnscredentials" in parsed.path else "cloud")
                        items = state[kind]
                        offset = int(query["Offset"][0])
                        data = items[offset:offset + 1]
                        end = offset + len(data)
                        more = end < len(items)
                        self.respond({"data": data, "offset": offset, "totalCount": len(items),
                                      "hasMore": more, "nextOffset": 0 if state["invalid_page"] else (end if more else None)})
                    else:
                        self.send_error(404)

                def do_POST(self):
                    if self.path == "/api/v1/auth/login":
                        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                        if body != {"email": "admin@example.test", "password": "admin-secret",
                                    "domainName": "example"}:
                            self.send_error(401)
                            return
                        self.respond({"token": "admin-token"})
                        return
                    auth = self.headers.get("Authorization")
                    state["auth"].append((self.path, auth))
                    if auth not in ("Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=", "Bearer admin-token"):
                        self.send_error(401)
                        return
                    if self.path not in ("/api/v1/certificate-profiles", "/api/v1/dnscredentials", "/api/v1/aws/create"):
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["writes"].append(body)
                    if state["confirm"]:
                        if self.path == "/api/v1/certificate-profiles":
                            state["certificates"].append({"id": 19, **body})
                        elif self.path == "/api/v1/dnscredentials":
                            state["dns"].append({"id": 19, "name": body["name"], "organizationId": body["organizationId"],
                                                 "providerType": "aws", "awsZoneType": body["awsZoneType"],
                                                 "domainFilter": body["domainFilter"], "useLetsEncrypt": body["useLetsEncrypt"],
                                                 "isLocked": False})
                        else:
                            state["cloud"].append({"id": 19, "name": body["name"],
                                                   "organizationId": body["organizationId"], "region": body["awsRegion"],
                                                   "vpcMode": "Import", "importedVpcId": body["importedVpcId"],
                                                   "ipMode": body["ipMode"], "availabilityZonesCount": body["azCount"],
                                                   "sharedFileSystemEnabled": body["sharedFileSystemEnabled"], "isLocked": False})
                    self.respond({"id": "19", "isError": False})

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
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("CCF_") and k not in
                       ("PREFIX", "AWC_ENV_FILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"))

                def run(playbook, variables):
                    return subprocess.run(
                        ["ansible-playbook", "-i", "inventory/hosts.yml", f"playbooks/ccf-{playbook}.yml",
                         "-e", json.dumps(variables)], cwd=ROOT, env=env, text=True, capture_output=True,
                    )

                variables = {"ccf_certificate_name": "internal-ca", "ccf_certificate_issuer": "self-signed"}
                created = run("certificate-profile", variables)
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                self.assertEqual(state["writes"], [{"name": "internal-ca", "organizationId": 7,
                                                     "issuerMode": "self-signed", "trustBundle": []}])
                reused = run("certificate-profile", variables)
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(len(state["writes"]), 1)
                state["certificates"][0]["issuerMode"] = "custom-ca"
                mismatch = run("certificate-profile", variables)
                self.assertNotEqual(mismatch.returncode, 0)
                self.assertIn("different or unavailable issuer", mismatch.stdout)
                self.assertEqual(len(state["writes"]), 1)
                state["certificates"].clear()
                state["confirm"] = False
                uncertain = run("certificate-profile", variables)
                self.assertNotEqual(uncertain.returncode, 0)
                self.assertIn("inspect CCF before retrying", uncertain.stdout)
                self.assertNotIn("test-secret", created.stdout + uncertain.stdout + uncertain.stderr)
                state["confirm"] = True
                state["certificates"] = [
                    {"id": 20, "organizationId": 7, "name": "other", "issuerMode": "self-signed"},
                    {"id": 21, "organizationId": 7, "name": "internal-ca", "issuerMode": "self-signed"}]
                state["invalid_page"] = True
                invalid = run("certificate-profile", variables)
                self.assertNotEqual(invalid.returncode, 0)
                self.assertIn("incomplete or inconsistent", invalid.stdout)
                state["invalid_page"] = False
                paged = run("certificate-profile", variables)
                self.assertEqual(paged.returncode, 0, paged.stdout + paged.stderr)
                state["certificates"].clear()
                le_vars = {"ccf_certificate_name": "internal-acme",
                           "ccf_certificate_issuer": "letsencrypt",
                           "ccf_certificate_acme_email": "ops@example.test",
                           "ccf_certificate_acme_server": "staging",
                           "ccf_certificate_trust_bundle": [{"name": "approved-root", "pem_bundle": cert.read_text()}]}
                le = run("certificate-profile", le_vars)
                self.assertEqual(le.returncode, 0, le.stdout + le.stderr)
                self.assertEqual(state["writes"][-1]["acmeServer"], "staging")
                self.assertEqual(state["writes"][-1]["trustBundle"],
                                 [{"name": "approved-root", "pemBundle": cert.read_text()}])
                state["certificates"][0]["acmeServer"] = "https://acme-staging-v02.api.letsencrypt.org/directory"
                le_reused = run("certificate-profile", le_vars)
                self.assertEqual(le_reused.returncode, 0, le_reused.stdout + le_reused.stderr)
                le_vars["ccf_certificate_acme_server"] = "production"
                wrong_server = run("certificate-profile", le_vars)
                self.assertNotEqual(wrong_server.returncode, 0)
                self.assertIn("different or unavailable ACME", wrong_server.stdout)
                le_vars["ccf_certificate_acme_server"] = "staging"
                state["certificates"][0]["trustBundle"][0]["name"] = "different-root"
                mismatch = run("certificate-profile", le_vars)
                self.assertNotEqual(mismatch.returncode, 0)
                self.assertIn("trust bundle differs", mismatch.stdout)
                state["certificates"].clear()
                del le_vars["ccf_certificate_issuer"]
                del le_vars["ccf_certificate_acme_server"]
                production = run("certificate-profile", le_vars)
                self.assertEqual(production.returncode, 0, production.stdout + production.stderr)
                self.assertEqual(state["writes"][-1]["acmeServer"], "production")
                before_invalid = len(state["writes"])
                le_vars["ccf_certificate_trust_bundle"][0]["pem_bundle"] += key.read_text()
                invalid_bundle = run("certificate-profile", le_vars)
                self.assertNotEqual(invalid_bundle.returncode, 0)
                self.assertEqual(len(state["writes"]), before_invalid)
                self.assertNotIn("PRIVATE KEY", invalid_bundle.stdout + invalid_bundle.stderr)
                le_vars["ccf_certificate_trust_bundle"][0]["pem_bundle"] = (
                    "-----BEGIN CERTIFICATE-----\ninvalid\n-----END CERTIFICATE-----")
                malformed = run("certificate-profile", le_vars)
                self.assertNotEqual(malformed.returncode, 0)
                self.assertEqual(len(state["writes"]), before_invalid)
                del le_vars["ccf_certificate_trust_bundle"]
                missing_bundle = run("certificate-profile", le_vars)
                self.assertNotEqual(missing_bundle.returncode, 0)
                self.assertIn("explicitly approved CA trust bundle", missing_bundle.stdout)
                self.assertEqual(len(state["writes"]), before_invalid)
                state["certificates"].clear()
                custom_vars = {"ccf_certificate_name": "custom",
                               "ccf_certificate_issuer": "custom-ca",
                               "ccf_certificate_provider_config": {"customCaCert": cert.read_text(),
                                                                   "customCaPrivateKey": key.read_text()},
                               "ccf_certificate_trust_bundle": [{"name": "custom-root",
                                                                  "pem_bundle": cert.read_text()}]}
                custom = run("certificate-profile", custom_vars)
                self.assertEqual(custom.returncode, 0, custom.stdout + custom.stderr)
                self.assertEqual(state["writes"][-1]["trustBundle"][0]["name"], "custom-root")
                self.assertNotIn("PRIVATE KEY", custom.stdout + custom.stderr)
                before = len(state["writes"])
                missing_ca = run("certificate-profile",
                                 {"ccf_certificate_name": "approved-ca", "ccf_certificate_issuer": "custom-ca"})
                self.assertNotEqual(missing_ca.returncode, 0)
                self.assertEqual(len(state["writes"]), before)
                state["dns"] = [{"id": 9, "name": "private-dns", "organizationId": 7,
                                 "providerType": "aws", "awsZoneType": "private", "isLocked": False,
                                 "domainFilter": "internal.example.test", "useLetsEncrypt": False}]
                dns_vars = {"ccf_dns_credential_name": "private-dns",
                            "ccf_dns_credential_domain": "internal.example.test", "ccf_dns_zone_type": "private",
                            "ccf_dns_use_lets_encrypt": False}
                dns = run("dns-credential", dns_vars)
                self.assertEqual(dns.returncode, 0, dns.stdout + dns.stderr)
                state["dns"][0]["awsZoneType"] = "public"
                public = run("dns-credential", dns_vars)
                self.assertNotEqual(public.returncode, 0)
                self.assertIn("different or unavailable", public.stdout)
                state["dns"][0]["awsZoneType"] = "public"
                dns_vars["ccf_dns_zone_type"] = "public"
                self.assertEqual(run("dns-credential", dns_vars).returncode, 0)
                state["cloud"] = [{"id": 11, "name": "existing-aws", "organizationId": 7,
                                   "region": "us-east-1", "vpcMode": "Import", "importedVpcId": "vpc-test",
                                   "isLocked": False}]
                cloud_vars = {"ccf_cloud_credential_name": "existing-aws", "ccf_cloud_aws_region": "us-east-1",
                              "ccf_cloud_vpc_id": "vpc-test"}
                cloud = run("cloud-credential", cloud_vars)
                self.assertEqual(cloud.returncode, 0, cloud.stdout + cloud.stderr)
                state["cloud"].append({**state["cloud"][0], "id": 12})
                duplicate = run("cloud-credential", cloud_vars)
                self.assertNotEqual(duplicate.returncode, 0)
                self.assertIn("Multiple resources", duplicate.stdout)
                self.assertTrue(state["auth"])
                self.assertTrue(all(auth == "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ="
                                    for _, auth in state["auth"]))

                state["cloud"].pop()
                env["AWS_ACCESS_KEY_ID"] = "aws-test-key"
                env["AWS_SECRET_ACCESS_KEY"] = "aws-test-secret"
                dns_create_vars = {"ccf_dns_credential_name": "new-dns", "ccf_dns_credential_domain": "example.test",
                                   "ccf_dns_zone_type": "public", "ccf_dns_use_lets_encrypt": True,
                                   "ccf_dns_hosted_zone_id": "ZTEST", "ccf_dns_aws_region": "us-east-1"}
                dns_created = run("dns-credential", dns_create_vars)
                self.assertEqual(dns_created.returncode, 0, dns_created.stdout + dns_created.stderr)
                self.assertEqual(state["writes"][-1]["hostedZoneId"], "ZTEST")
                self.assertEqual(state["writes"][-1]["awsZoneType"], "public")
                dns_again = run("dns-credential", dns_create_vars)
                self.assertNotEqual(dns_again.returncode, 0)
                self.assertIn("hosted-zone ID differs or cannot be verified", dns_again.stdout)
                dns_reuse = {k: v for k, v in dns_create_vars.items()
                             if k not in ("ccf_dns_hosted_zone_id", "ccf_dns_aws_region")}
                self.assertEqual(run("dns-credential", dns_reuse).returncode, 0)
                aws_create_vars = {"ccf_cloud_credential_name": "new-aws", "ccf_cloud_aws_region": "us-east-1",
                                   "ccf_cloud_vpc_id": "vpc-test", "ccf_cloud_private_only": False,
                                   "ccf_cloud_ip_mode": "Ipv4", "ccf_cloud_az_count": 1,
                                   "ccf_cloud_subnets": [{"awsSubnetId": "subnet-test", "subnetType": "Public"}]}
                aws_created = run("cloud-credential", aws_create_vars)
                self.assertEqual(aws_created.returncode, 0, aws_created.stdout + aws_created.stderr)
                self.assertEqual(state["writes"][-1]["subnets"], aws_create_vars["ccf_cloud_subnets"])
                self.assertFalse(state["writes"][-1]["privateOnly"])
                aws_again = run("cloud-credential", aws_create_vars)
                self.assertNotEqual(aws_again.returncode, 0)
                self.assertIn("privateOnly setting differs or cannot be verified", aws_again.stdout)
                aws_reuse = {k: v for k, v in aws_create_vars.items()
                             if k not in ("ccf_cloud_private_only", "ccf_cloud_subnets")}
                self.assertEqual(run("cloud-credential", aws_reuse).returncode, 0)
                self.assertNotIn("aws-test-secret", dns_created.stdout + aws_created.stdout + dns_again.stdout)
                state["deny"] = "/api/v1/aws/list"
                denied = run("cloud-credential", cloud_vars)
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn("HTTP 403", denied.stdout)
                state["deny"] = None
                state["certificates"].clear()
                state["auth"].clear()
                env_file.write_text(
                    f"CCF_API_URL=https://localhost:{server.server_port}\nCCF_CA_FILE={cert}\n"
                    "CCF_DOMAIN=example\nCCF_EMAIL=admin@example.test\nCCF_PASSWORD=admin-secret\n"
                )
                admin_cert = run("certificate-profile", variables)
                self.assertEqual(admin_cert.returncode, 0, admin_cert.stdout + admin_cert.stderr)
                admin_reuse = run("certificate-profile", variables)
                self.assertEqual(admin_reuse.returncode, 0, admin_reuse.stdout + admin_reuse.stderr)
                admin_dns = run("dns-credential", dns_vars)
                self.assertEqual(admin_dns.returncode, 0, admin_dns.stdout + admin_dns.stderr)
                admin_cloud = run("cloud-credential", cloud_vars)
                self.assertEqual(admin_cloud.returncode, 0, admin_cloud.stdout + admin_cloud.stderr)
                self.assertTrue(state["auth"])
                self.assertTrue(all(auth == "Bearer admin-token" for _, auth in state["auth"]))
                self.assertNotIn("admin-secret", admin_cert.stdout + admin_cert.stderr)
                self.assertNotIn("admin-token", admin_cert.stdout + admin_cert.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
