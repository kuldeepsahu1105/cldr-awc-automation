#!/usr/bin/python
"""Read OCI chart tags using basic or scoped bearer authentication."""

DOCUMENTATION = r'''
---
module: awc_catalog_tags
short_description: Read chart tags from a trusted OCI registry
description:
  - Reads OCI chart tags with HTTPS and basic or bearer authentication.
  - Bearer credentials are sent only to the registry or explicitly trusted token hosts.
  - Paginated responses are rejected rather than returning an incomplete tag list.
author:
  - CCF and AWC automation contributors
options:
  repository:
    type: str
    required: true
    description: Untagged OCI repository URL.
  username:
    type: str
    description: Registry username.
  password:
    type: str
    description: Registry password.
  ca_path:
    type: path
    description: CA bundle for registry and token endpoints.
  token_hosts:
    type: list
    elements: str
    default: []
    description: Additional trusted token endpoint authorities (host and optional port).
'''

EXAMPLES = r'''
- name: Read tags from a chart registry
  cldr.automation.awc_catalog_tags:
    repository: oci://registry.example.com/awc/charts/anywhere-cloud
    username: "{{ registry_user }}"
    password: "{{ registry_password }}"
    ca_path: /etc/ssl/certs/internal-ca.pem
    token_hosts: [auth.example.com]
  register: chart_tags
'''

RETURN = r'''
tags:
  description: Complete tag list returned by the registry.
  returned: success
  type: list
  elements: str
'''

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import parse_http_list, parse_keqv_list

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def main():
    module = AnsibleModule(argument_spec={
        'repository': {'type': 'str', 'required': True},
        'username': {'type': 'str', 'no_log': True},
        'password': {'type': 'str', 'no_log': True},
        'ca_path': {'type': 'path'},
        'token_hosts': {'type': 'list', 'elements': 'str', 'default': []},
    }, required_together=[['username', 'password']], supports_check_mode=True)
    p = module.params
    repo = urlsplit(p['repository'])
    if (repo.scheme != 'oci' or not repo.hostname or repo.username or repo.password
            or not repo.path or repo.path == '/' or repo.query or repo.fragment
            or ':' in repo.path or '@' in repo.path or any(c.isspace() for c in p['repository'])):
        module.fail_json(msg='An untagged OCI repository URL is required.')
    repository = repo.path.lstrip('/')
    tags_url = f'https://{repo.netloc}/v2/{repository}/tags/list'
    scope = f'repository:{repository}:pull'
    allowed = {repo.netloc}
    for value in p['token_hosts']:
        host = urlsplit('https://' + value)
        if (not host.hostname or host.username or host.password or host.path or host.query
                or host.fragment or any(c.isspace() for c in value)):
            module.fail_json(msg='Token hosts must be hostnames with optional ports.')
        allowed.add(host.netloc)

    def get(url, headers=None, basic=False):
        return open_url(url, method='GET', headers=headers or {'Accept': 'application/json'},
                        url_username=p['username'] if basic else None,
                        url_password=p['password'] if basic else None,
                        force_basic_auth=basic and bool(p['username']), validate_certs=True,
                        ca_path=p['ca_path'], timeout=20, follow_redirects='none', use_netrc=False,
                        unredirected_headers=['Authorization'])

    def read_json(response):
        with response:
            data = response.read(2 * 1024 * 1024 + 1)
            if len(data) > 2 * 1024 * 1024:
                raise ValueError('Response too large')
            return json.loads(data)

    try:
        try:
            response = get(tags_url, basic=True)
        except HTTPError as exc:
            challenge = exc.headers.get('WWW-Authenticate', '')
            if exc.code != 401 or not challenge.lower().startswith('bearer '):
                raise
            params = parse_keqv_list(parse_http_list(challenge[7:]))
            realm = urlsplit(params.get('realm', ''))
            if (realm.scheme != 'https' or realm.netloc not in allowed or not realm.hostname
                    or realm.username or realm.password or realm.query or realm.fragment
                    or params.get('scope', scope) != scope):
                module.fail_json(msg='Registry requested an untrusted or invalid bearer token endpoint.')
            query = urlencode({'service': params.get('service', repo.netloc), 'scope': scope})
            credentials = read_json(get(realm.geturl() + '?' + query, basic=True))
            token = credentials.get('token') or credentials.get('access_token')
            if not isinstance(token, str) or not token or '\n' in token or '\r' in token:
                raise ValueError('Invalid token')
            response = get(tags_url, headers={'Accept': 'application/json', 'Authorization': 'Bearer ' + token})
        if response.headers.get('Link'):
            module.fail_json(msg='The registry returned paginated tags; specify an explicit chart version.')
        body = read_json(response)
        tags = body.get('tags') if isinstance(body, dict) else None
        if not isinstance(tags, list) or not all(isinstance(item, str) for item in tags):
            raise ValueError('Invalid tags')
    except (HTTPError, URLError, OSError, ValueError, UnicodeError, TypeError):
        module.fail_json(msg='Could not read registry tags; check credentials, trusted token hosts and TLS.')
    module.exit_json(changed=False, tags=tags)


if __name__ == '__main__':
    main()
