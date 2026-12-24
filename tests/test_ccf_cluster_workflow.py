import http.server
import json
import os
from pathlib import Path
import ssl
import stat
import subprocess
import tempfile
import threading
import unittest
import urllib.parse


ROOT = Path(__file__).resolve().parents[1]
GIB = 1024 ** 3
KUBECONFIG = (
    b"apiVersion: v1\nkind: Config\nclusters:\n"
    b"- name: cluster\n  cluster:\n    server: https://cluster.example\n"
    b"contexts:\n- name: context\n  context:\n    cluster: cluster\n"
    b"users:\n- name: user\n  user:\n    token: kubeconfig-private-token\n"
)


class ClusterWorkflowTest(unittest.TestCase):
    def test_create_and_reuse_cluster(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            path = Path(directory)
            cert, key = path / "cert.pem", path / "key.pem"
            other_cert, other_key = path / "other-cert.pem", path / "other-key.pem"
            for certificate, private_key in ((cert, key), (other_cert, other_key)):
                subprocess.run(
                    ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                     "-keyout", str(private_key), "-out", str(certificate), "-days", "1",
                     "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )

            state = {
                "projects": [], "nodes": [], "flavors": [], "kubeconfigs": [],
                "quota": {"projectId": 42, "serverCpu": 2, "serverRam": 2 * GIB,
                          "serverDiskSize": 30 * GIB, "vmCpu": 3, "vmRam": 8 * GIB,
                          "vmVolumeSize": 12},
                "mutations": [], "requests": [], "transitions": [], "poll_states": [],
            }

            class Handler(http.server.BaseHTTPRequestHandler):
                def respond(self, value, content_type="application/json"):
                    content = json.dumps(value).encode() if content_type == "application/json" else value
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)

                def authorized(self):
                    if self.headers.get("Authorization") != "Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=":
                        self.send_error(401)
                        return False
                    return True

                def page(self, items):
                    query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    offset = int(query.get("Offset", ["0"])[0])
                    limit = int(query.get("Limit", ["100"])[0])
                    batch = items[offset:offset + limit]
                    end = offset + len(batch)
                    return {"data": batch, "totalCount": len(items), "offset": offset,
                            "hasMore": end < len(items), "nextOffset": end if end < len(items) else None}

                def do_GET(self):
                    if not self.authorized():
                        return
                    endpoint = urllib.parse.urlsplit(self.path).path
                    state["requests"].append(("GET", endpoint))
                    if endpoint == "/api/v1/users/userinfo":
                        self.respond({"data": {"domain": {"domainId": 2}}})
                    elif endpoint == "/api/v1/organizations/list":
                        self.respond([{"id": 7, "name": "org", "domainId": 2}])
                    elif endpoint == "/api/v1/cloudcredentials":
                        self.respond([{"id": 11, "fullName": "existing-onprem",
                                       "organizationId": 7, "cloudType": "CLOUDCORE",
                                       "projects": [{"id": p["id"], "name": p["name"]}
                                                    for p in state["projects"]]}])
                    elif endpoint == "/api/v1/projects":
                        self.respond(self.page(state["projects"]))
                    elif endpoint == "/api/v1/accessprofiles":
                        self.respond(self.page([{"id": 13, "name": "team-awc-node-ssh",
                                                 "organizationId": 7, "isLocked": False}]))
                    elif endpoint == "/api/v1/projectquotas":
                        self.respond(self.page([state["quota"]]))
                    elif endpoint == "/api/v1/cloudcredentials/flavors/11":
                        self.respond(self.page([{"name": "small"}]))
                    elif endpoint == "/api/v1/flavors/projects/list":
                        self.respond(self.page(state["flavors"]))
                    elif endpoint == "/api/v1/servers/42":
                        status, health = state["transitions"].pop(0) if state["transitions"] else ("Ready", "Healthy")
                        state["poll_states"].append((status, health))
                        self.respond({"data": state["nodes"], "project": {
                            "id": 42, "name": "team-awc", "organizationId": 7,
                            "accessProfileName": "team-awc-node-ssh", "accessProfileId": 13,
                            "status": status, "health": health,
                            "dnsCredentialId": 23, "ctProfileId": 24,
                        }})
                    elif endpoint == "/api/v1/kubeconfigrole":
                        self.respond({"data": [{"id": 5, "name": "cluster-admin"}], "totalCount": 1})
                    elif endpoint == "/api/v1/kubeconfig":
                        self.respond(self.page(state["kubeconfigs"]))
                    else:
                        self.send_error(404)

                def do_POST(self):
                    if not self.authorized():
                        return
                    endpoint = urllib.parse.urlsplit(self.path).path
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    state["requests"].append(("POST", endpoint))
                    if endpoint == "/api/v1/kubeconfig/download":
                        if body != {"id": 12, "projectId": 42}:
                            self.send_error(400)
                            return
                        self.respond(KUBECONFIG, "application/octet-stream")
                        return
                    state["mutations"].append((endpoint, body))
                    if endpoint == "/api/v1/projects":
                        state["projects"].append({"id": 42, "name": body["name"], "organizationId": 7,
                                                  "quotaId": 99,
                                                  "isMonitoringEnabled": body["isMonitoringEnabled"]})
                        self.respond({"id": "42", "status": 200, "isError": False})
                    elif endpoint == "/api/v1/projectquotas/update":
                        state["quota"].update({key: value for key, value in body.items() if key != "quotaId"})
                        self.respond({"isError": False})
                    elif endpoint == "/api/v1/flavors/bind":
                        state["flavors"].extend({"id": 20 + i, "projectId": 42, "name": name}
                                                for i, name in enumerate(body["flavors"]))
                        self.respond({"isError": False})
                    elif endpoint == "/api/v1/servers/create":
                        state["nodes"].append(dict(body, id=100 + len(state["nodes"])))
                        self.respond({"status": 200, "isError": False})
                    elif endpoint == "/api/v1/project-deployment/commit":
                        state["transitions"] = [("Updating", "Unknown"), ("Ready", "Healthy")]
                        self.respond({"isError": False})
                    elif endpoint == "/api/v1/kubeconfig":
                        state["kubeconfigs"].append({
                            "id": 12, "displayName": body["name"], "projectId": 42,
                            "kubeConfigRoleName": "cluster-admin", "namespace": None,
                            "isAccessibleForAll": True, "canDownload": True,
                        })
                        self.respond({"id": "12", "isError": False})
                    else:
                        self.send_error(404)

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
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith(("CCF_", "TAIKUN_", "ANSIBLE_"))
                       and k not in ("PREFIX", "AWC_ENV_FILE")}
                env.update(AWC_ENV_FILE=str(env_file), ANSIBLE_LOCAL_TEMP=str(path / "ansible-tmp"),
                           ANSIBLE_REMOTE_TMP=str(path / "ansible-remote"), TMPDIR=str(path))
                config_path = path / "kubeconfig"
                variables = {
                    "ccf_cluster_worker_count": 1, "ccf_cluster_master_count": 1,
                    "ccf_cluster_worker_flavor": "small", "ccf_cluster_master_flavor": "small",
                    "ccf_cluster_bastion_flavor": "small", "ccf_cluster_worker_disk_gib": 100,
                    "ccf_cluster_master_disk_gib": 100, "ccf_cluster_bastion_disk_gib": 30,
                    "ccf_cluster_kubeconfig_path": str(config_path),
                    "ccf_cluster_health_delay": 0, "ccf_cluster_health_retries": 5,
                    "ccf_cluster_pending_changes": False,
                    "ccf_project_dns_credential_id": 23, "ccf_project_certificate_profile_id": 24,
                    "ccf_project_cloud_credential_id": 11, "ccf_project_access_profile_id": 13,
                }

                def run(ca, cloud_name="existing-onprem"):
                    env_file.write_text(
                        f"CCF_API_URL=https://localhost:{server.server_port}\n"
                        f"CCF_CA_FILE={ca}\nCCF_DOMAIN=example\nPREFIX=team\n"
                        "CCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n"
                        + (f"CCF_CLOUD_CREDENTIAL_NAME={cloud_name}\n" if cloud_name else "")
                    )
                    result = subprocess.run(
                        ["ansible-playbook", "-i", "inventory/hosts.yml",
                         "playbooks/ccf-provision-cluster.yml",
                         "-e", "@config/ccf-cluster.example.yml", "-e", json.dumps(variables)],
                        cwd=ROOT, env=env, text=True, capture_output=True, timeout=180,
                    )
                    for secret in ("test-key", "test-secret", "kubeconfig-private-token"):
                        self.assertFalse(secret in result.stdout + result.stderr,
                                         "Playbook output exposed a credential or kubeconfig secret")
                    return result

                untrusted = run(other_cert)
                self.assertNotEqual(untrusted.returncode, 0, untrusted.stdout + untrusted.stderr)
                self.assertEqual(state["requests"], [])
                created = run(cert)
                self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
                writes = list(state["mutations"])
                self.assertEqual([body for route, body in writes if route == "/api/v1/projects"], [{
                    "name": "team-awc", "cloudCredentialId": 11, "accessProfileId": 13,
                    "isMonitoringEnabled": True,
                    "dnsCredentialId": 23, "certificateProfileId": 24,
                }])
                quota_writes = [body for route, body in writes if route == "/api/v1/projectquotas/update"]
                self.assertEqual(len(quota_writes), 1)
                self.assertEqual(quota_writes[0]["quotaId"], 99)
                self.assertEqual({key: quota_writes[0][key] for key in ("vmCpu", "vmRam", "vmVolumeSize")},
                                 {"vmCpu": 3, "vmRam": 8 * GIB, "vmVolumeSize": 12})
                self.assertEqual({key: quota_writes[0][key]
                                  for key in ("serverCpu", "serverRam", "serverDiskSize")},
                                 {"serverCpu": 18, "serverRam": 68 * GIB, "serverDiskSize": 230 * GIB})
                self.assertEqual([body for route, body in writes if route == "/api/v1/flavors/bind"],
                                 [{"projectId": 42, "flavors": ["small"]}])
                self.assertEqual([body for route, body in writes if route == "/api/v1/servers/create"], [
                    {"name": name, "role": role, "flavor": "small", "diskSize": disk * GIB,
                     "projectId": 42, "count": 1, "spotInstance": False, "useLocalDisk": False}
                    for name, role, disk in (("team-worker-1", "Kubeworker", 100),
                                             ("team-master-1", "Kubemaster", 100),
                                             ("team-bastion", "Bastion", 30))
                ])
                self.assertEqual([body for route, body in writes if route == "/api/v1/project-deployment/commit"],
                                 [{"projectId": 42}])
                self.assertIn(("Updating", "Unknown"), state["poll_states"])
                self.assertEqual(state["poll_states"][-1], ("Ready", "Healthy"))
                self.assertEqual(len([1 for route, _ in writes if route == "/api/v1/kubeconfig"]), 1)
                self.assertEqual(config_path.read_bytes(), KUBECONFIG)
                self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)

                reused = run(cert, cloud_name=None)
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertEqual(state["mutations"], writes)
                self.assertEqual(config_path.read_bytes(), KUBECONFIG)
                self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
                self.assertEqual(state["requests"].count(("POST", "/api/v1/kubeconfig/download")), 2)

                mismatched = run(cert, cloud_name="different-credential")
                self.assertNotEqual(mismatched.returncode, 0)
                self.assertEqual(state["mutations"], writes)

                variables["ccf_cluster_worker_flavor"] = " small "
                invalid = run(cert)
                self.assertNotEqual(invalid.returncode, 0)
                self.assertEqual(state["mutations"], writes)
                variables["ccf_cluster_worker_flavor"] = "small"
                variables["ccf_cluster_pending_changes"] = True
                recovered = run(cert)
                self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
                self.assertEqual(state["mutations"], writes + [
                    ("/api/v1/project-deployment/commit", {"projectId": 42})
                ])
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
