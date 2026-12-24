import base64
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


class CatalogInstallTest(unittest.TestCase):
    def test_install_reuse_and_dns_preflight(self):
        work = ROOT / '.ansible'
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as directory:
            path = Path(directory)
            cert, key = path / 'cert.pem', path / 'key.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                            '-keyout', str(key), '-out', str(cert), '-days', '1',
                            '-subj', '/CN=localhost', '-addext',
                            'subjectAltName=DNS:localhost,DNS:console.localhost'],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            plugins = path / 'ansible_collections/kubernetes/core/plugins/modules'
            plugins.mkdir(parents=True)
            executable_dir = path / 'bin'
            executable_dir.mkdir()
            fake_dig = executable_dir / 'dig'
            fake_dig.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$FAKE_DNS_LOG"\n'
                                '[ ! -e "$FAKE_DNS_FAIL" ] || exit 1\nprintf "127.0.0.1\\n"\n')
            fake_dig.chmod(0o755)
            (plugins / 'k8s.py').write_text('''
from ansible.module_utils.basic import AnsibleModule
import json, os
m = AnsibleModule(argument_spec={'kubeconfig': {'type': 'str'}, 'state': {'type': 'str'}, 'definition': {'type': 'dict'}})
with open(os.environ['FAKE_K8S_LOG'], 'a') as f:
    f.write(json.dumps(m.params['definition']) + "\\n")
m.exit_json(changed=False)
''')
            state = {'catalog': [], 'repositories': [], 'apps': [], 'instances': [], 'writes': [], 'dns': True,
                     'requests': 0, 'untrusted_realm': False, 'tokens': 0}

            class Handler(http.server.BaseHTTPRequestHandler):
                def reply(self, body, status=200):
                    self.send_response(status)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps(body).encode())

                def do_GET(self):
                    state['requests'] += 1
                    endpoint = urllib.parse.urlsplit(self.path).path
                    if endpoint == '/':
                        return self.reply({})
                    if endpoint == '/release':
                        return self.reply({'anywhere-cloud': {'images': {'dev': {
                            'helm_oci_url': f'oci://localhost:{self.server.server_port}/charts:2.0'}}}})
                    if endpoint == '/v2/charts/tags/list':
                        if self.headers.get('Authorization') != 'Bearer fixture-registry-token':
                            host = '127.0.0.1' if state['untrusted_realm'] else 'localhost'
                            self.send_response(401)
                            self.send_header('WWW-Authenticate', f'Bearer realm="https://{host}:{self.server.server_port}/token",service="registry",scope="repository:charts:pull"')
                            self.end_headers()
                            return
                        return self.reply({'tags': ['sha256-abcdef', '0.9', '1.0']})
                    if endpoint == '/token':
                        if self.headers.get('Authorization') != 'Basic Y2hhcnQtdXNlcjpjaGFydC1zZWNyZXQ=':
                            self.send_error(401)
                            return
                        state['tokens'] += 1
                        return self.reply({'token': 'fixture-registry-token'})
                    if self.headers.get('Authorization') != 'Basic dGVzdC1rZXk6dGVzdC1zZWNyZXQ=':
                        self.send_error(401)
                        return
                    page = lambda data: {'data': data, 'totalCount': len(data)}
                    responses = {
                        '/api/v1/users/userinfo': {'data': {'domain': {'domainId': 2}}},
                        '/api/v1/organizations/list': [{'id': 7, 'name': 'org', 'domainId': 2}],
                        '/api/v1/projects': {**page([{'id': 42, 'name': 'team-awc', 'organizationId': 7}]),
                                             'offset': 0, 'hasMore': False, 'nextOffset': None},
                        '/api/v1/dns-cert/42': {'externalDnsEnabled': state['dns'], 'dnsCredentialId': 8},
                        '/api/v1/repository/available': page(state['repositories']),
                        '/api/v1/catalog': page(state['catalog']),
                        '/api/v1/catalog-app/list': page(state['apps']),
                        '/api/v1/projectapp/list': {**page(state['instances']), 'offset': 0, 'limit': 100,
                                                    'hasMore': False, 'nextOffset': None},
                    }
                    if endpoint not in responses:
                        self.send_error(404)
                        return
                    self.reply(responses[endpoint])

                def do_POST(self):
                    state['requests'] += 1
                    body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    state['writes'].append((self.path, body))
                    if self.path == '/api/v1/repository/import':
                        state['repositories'].append({'appRepoId': 11, 'name': body['name'],
                                                      'url': body['url'], 'isBound': True})
                    elif self.path == '/api/v1/catalog/create':
                        state['catalog'].append({'id': 19, **body, 'isLocked': False})
                    elif self.path == '/api/v1/catalog-app/create':
                        state['apps'].append({'catalogAppId': 31, 'catalogId': body['catalogId'],
                                              'name': body['packageName'], 'repository': {'url': f'oci://localhost:{self.server.server_port}/charts'},
                                              'version': body['version'], 'isLocked': False})
                    elif self.path == '/api/v1/projectapp/install':
                        state['instances'].append({'id': 51, 'name': body['name'], 'namespace': body['namespace'],
                                                   'projectId': body['projectId'], 'catalogAppId': body['catalogAppId'],
                                                   'autoSync': body['autoSync'], 'status': 'Installing'})
                        return self.reply({'isError': False, 'status': 201}, status=201)
                    else:
                        self.send_error(404)
                        return
                    self.reply({'isError': False})

                def do_PUT(self):
                    state['requests'] += 1
                    if self.path != '/api/v1/catalog-app/edit/version':
                        self.send_error(404)
                        return
                    body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    state['writes'].append((self.path, body))
                    state['apps'][0]['version'] = body['version']
                    self.reply({'isError': False})

                def log_message(self, *_):
                    pass

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                kubeconfig = path / 'kubeconfig'
                kubeconfig.write_text('test')
                envfile = path / 'awc.env'
                common_env = (f'CCF_API_URL=https://localhost:{server.server_port}\nCCF_CA_FILE={cert}\n'
                              'CCF_DOMAIN=example\nPREFIX=team\nCCF_REPOSITORY_NAME=charts\n'
                              'CCF_REPOSITORY_USERNAME=chart-user\nCCF_REPOSITORY_PASSWORD=chart-secret\n'
                              f'CCF_REPOSITORY_URL=oci://localhost:{server.server_port}/charts\n')
                envfile.write_text(common_env + 'CCF_EMAIL=admin@example.test\nCCF_PASSWORD=admin-secret\n')
                settings = {'awc_catalog_kubeconfig': str(kubeconfig), 'awc_catalog_project': 'team-awc',
                            'awc_catalog_internal_dns_resolver': '8.8.8.8',
                            'awc_ccf_robot_credentials': {'access_key': 'test-key', 'secret_key': 'test-secret'},
                            'awc_catalog_account_name': 'example', 'awc_catalog_robot_access_key': 'unused-key',
                            'awc_catalog_robot_secret_key': 'unused-secret', 'awc_catalog_ldap_username': 'admin',
                            'awc_catalog_ldap_password': 'ldap-secret', 'awc_catalog_dns_credential_id': '8',
                            'awc_catalog_base_domain': 'localhost', 'awc_catalog_cluster_domain': 'localhost',
                            'awc_catalog_registry_default': 'registry.example', 'awc_catalog_registry_internal': 'registry.example',
                            'awc_catalog_marketplace_registry': 'registry.example/market',
                            'awc_catalog_registry_auths': {'registry.example': {'username': 'image-user', 'password': 'image-secret'}},
                            'awc_catalog_registry_ca_file': str(cert),
                            'awc_catalog_console_ca_file': str(cert), 'awc_catalog_console_port': server.server_port,
                            'awc_catalog_console_retries': 1, 'awc_catalog_console_delay': 0}
                config = path / 'settings.json'
                config.write_text(json.dumps(settings))
                log = path / 'k8s.jsonl'
                dns_log = path / 'dns.log'
                env = {k: v for k, v in os.environ.items() if not k.startswith('CCF_') and k not in ('PREFIX', 'AWC_ENV_FILE')}
                env.update(AWC_ENV_FILE=str(envfile), ANSIBLE_LOCAL_TEMP=str(path / 'local'), FAKE_K8S_LOG=str(log),
                           FAKE_DNS_LOG=str(dns_log), FAKE_DNS_FAIL=str(path / 'dns-fail'),
                           PATH=f'{executable_dir}:{os.environ["PATH"]}',
                           ANSIBLE_COLLECTIONS_PATH=f'{path}:{ROOT / "collections"}', NO_PROXY='localhost,console.localhost')

                source = ROOT / 'playbooks/install-awc-app-with-ccf-catalog.yml'
                def run():
                    return subprocess.run(['ansible-playbook', '-i', 'inventory/hosts.yml',
                                           str(source), '-e', '@' + str(config)],
                                          cwd=ROOT, env=env, text=True, capture_output=True)

                settings['awc_catalog_internal_dns_resolver'] = 'invalid-resolver'
                config.write_text(json.dumps(settings))
                bad_resolver = run()
                self.assertNotEqual(bad_resolver.returncode, 0)
                self.assertEqual(len(state['writes']), 0)
                self.assertEqual(state['requests'], 0)
                self.assertFalse(dns_log.exists())
                settings['awc_catalog_internal_dns_resolver'] = '8.8.8.8'
                config.write_text(json.dumps(settings))
                state['untrusted_realm'] = True
                rejected_realm = run()
                self.assertNotEqual(rejected_realm.returncode, 0)
                self.assertEqual(state['tokens'], 0)
                self.assertEqual(len(state['writes']), 0)
                state['untrusted_realm'] = False
                first = run()
                self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
                self.assertIn('@8.8.8.8 +short +time=5 +tries=1 console.localhost A', dns_log.read_text())
                self.assertEqual(len(state['writes']), 4)
                self.assertEqual(state['apps'][0]['version'], '1.0')
                install = state['writes'][-1][1]
                values = json.loads(base64.b64decode(install['extraValues']))
                self.assertEqual(values['dns']['ccf']['dnsCredentialId'], '8')
                self.assertEqual(values['apiServerIp'], '{{taikun_ingress}}')
                self.assertEqual(values['marketplace']['registries'], ['registry.example/market'])
                self.assertTrue(install['autoSync'])
                definitions = [json.loads(line) for line in log.read_text().splitlines()]
                secret = next(x for x in definitions if x['metadata']['name'] == 'awc-taikun-secrets')
                self.assertEqual(base64.b64decode(secret['data']['MARKETPLACE_SYNC_INTERVAL']), b'300')
                self.assertEqual(base64.b64decode(secret['data']['TAIKUN_ACCESS_KEY']), b'test-key')
                self.assertEqual(base64.b64decode(secret['data']['TAIKUN_SECRET_KEY']), b'test-secret')
                pull_secret = next(x for x in definitions if x['metadata']['name'] == 'awc-console-registry-creds')
                docker_config = json.loads(base64.b64decode(pull_secret['data']['.dockerconfigjson']))
                self.assertEqual(base64.b64decode(docker_config['auths']['registry.example']['auth']),
                                 b'image-user:image-secret')
                self.assertEqual(base64.b64decode(docker_config['auths'][f'localhost:{server.server_port}']['auth']),
                                 b'chart-user:chart-secret')
                self.assertEqual(base64.b64decode(pull_secret['data']['registry-endpoint']), b'registry.example')
                envfile.write_text(common_env + 'CCF_ACCESS_KEY=test-key\nCCF_SECRET_KEY=test-secret\n')
                del settings['awc_ccf_robot_credentials']
                del settings['awc_catalog_internal_dns_resolver']
                settings.update(awc_catalog_robot_access_key='test-key', awc_catalog_robot_secret_key='test-secret')
                config.write_text(json.dumps(settings))
                dns_calls_before = dns_log.read_text()
                again = run()
                self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
                self.assertEqual(len(state['writes']), 4)
                self.assertEqual(dns_log.read_text(), dns_calls_before)
                settings.update(awc_catalog_mode='nightly', awc_catalog_gbn='1234',
                                awc_catalog_version='', awc_catalog_release_api=f'https://localhost:{server.server_port}/release',
                                awc_catalog_release_ca_file=str(cert), awc_catalog_internal_dns_resolver='8.8.8.8')
                config.write_text(json.dumps(settings))
                nightly = run()
                self.assertEqual(nightly.returncode, 0, nightly.stdout + nightly.stderr)
                self.assertEqual(state['writes'][-1], ('/api/v1/catalog-app/edit/version',
                                                       {'catalogAppId': 31, 'version': '2.0'}))
                self.assertEqual(len(state['writes']), 5)
                definitions = [json.loads(line) for line in log.read_text().splitlines()]
                secret = [x for x in definitions if x['metadata']['name'] == 'awc-taikun-secrets'][-1]
                self.assertEqual(base64.b64decode(secret['data']['MARKETPLACE_SYNC_INTERVAL']), b'60')
                repeated = run()
                self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
                self.assertEqual(len(state['writes']), 5)
                Path(env['FAKE_DNS_FAIL']).touch()
                dns_failed = run()
                self.assertNotEqual(dns_failed.returncode, 0)
                self.assertTrue(all(line.startswith('@8.8.8.8 ') for line in dns_log.read_text().splitlines()))
                self.assertEqual(len(state['writes']), 5)
                Path(env['FAKE_DNS_FAIL']).unlink()
                state['dns'] = False
                failed = run()
                self.assertNotEqual(failed.returncode, 0)
                self.assertIn('Enable external DNS', failed.stdout)
                self.assertEqual(len(state['writes']), 5)
                for result in (bad_resolver, rejected_realm, first, again, nightly, repeated, dns_failed, failed):
                    self.assertNotIn('test-secret', result.stdout + result.stderr)
                    self.assertNotIn('ldap-secret', result.stdout + result.stderr)
                    self.assertNotIn('admin-secret', result.stdout + result.stderr)
                    self.assertNotIn('unused-secret', result.stdout + result.stderr)
                    self.assertNotIn('image-secret', result.stdout + result.stderr)
                    self.assertNotIn('chart-secret', result.stdout + result.stderr)
                    self.assertNotIn('fixture-registry-token', result.stdout + result.stderr)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
