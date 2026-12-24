"""Resolve catalog chart, image and pull-secret registry settings."""

DOCUMENTATION = r'''
name: awc_catalog_registry
short_description: Resolve AWC chart and image registry settings
description:
  - Selects registry-specific AWC chart and image paths and builds Docker auth entries.
  - Explicit chart, image and per-host authentication settings remain independent.
positional: _input, repository_url, release_image, registry_host, image_host, image_default, image_internal, username, password, auths
options:
  _input:
    type: str
    required: true
    description: Catalog mode, stable or nightly.
  repository_url:
    type: str
    default: ''
    description: Explicit untagged OCI chart URL for stable mode.
  release_image:
    type: str
    default: ''
    description: Tagged OCI chart URL resolved from nightly release metadata.
  registry_host:
    type: str
    default: ''
    description: Optional supported host for standard chart and image paths.
  image_host:
    type: str
    default: ''
    description: Optional independent image registry host.
  image_default:
    type: str
    default: ''
    description: Override for the default image registry path.
  image_internal:
    type: str
    default: ''
    description: Override for the internal image registry path.
  username:
    type: str
    default: ''
    description: Chart registry username.
  password:
    type: str
    default: ''
    description: Chart registry password.
  auths:
    type: dict
    description: Optional per-host Docker authentication entries.
'''

from urllib.parse import urlsplit


_REGISTRIES = {
    'docker-dev.repository.cloudera.com': ('awc-int', 'awc-int'),
    'container.repository.cloudera.com': ('awc', 'awc'),
    'docker-private.infra.cloudera.com': ('awc', ''),
}


def catalog_registry(mode, repository_url='', release_image='', registry_host='', image_host='',
                     image_default='', image_internal='', username='', password='', auths=None):
    if mode not in ('stable', 'nightly'):
        raise ValueError('Unsupported catalog mode')
    if registry_host and registry_host not in _REGISTRIES:
        raise ValueError('Choose a supported registry host or provide an explicit repository URL')
    if bool(username) != bool(password):
        raise ValueError('Chart repository username and password must be supplied together')

    release_chart = ''
    if mode == 'nightly':
        release_chart, separator, tag = release_image.rpartition(':')
        release_parts = urlsplit(release_chart)
        if (not separator or '/' in tag or not tag or release_parts.scheme != 'oci'
                or not release_parts.hostname or not release_parts.path or release_parts.path == '/'
                or release_parts.username or release_parts.password
                or release_parts.query or release_parts.fragment):
            raise ValueError('Release metadata must contain a tagged OCI chart')
    if mode == 'stable' and repository_url:
        chart = repository_url
    elif registry_host:
        chart = f'oci://{registry_host}/{_REGISTRIES[registry_host][0]}/cloudera-helm/awc-core/anywhere-cloud'
    elif mode == 'nightly':
        chart = release_chart
    else:
        raise ValueError('Provide a chart repository URL or a supported registry host')
    try:
        parsed = urlsplit(chart)
        parsed.port
    except ValueError as exc:
        raise ValueError('Invalid chart repository URL') from exc
    if (parsed.scheme != 'oci' or not parsed.hostname or parsed.username or parsed.password
            or not parsed.path or parsed.path == '/' or ':' in parsed.path or '@' in parsed.path
            or parsed.query or parsed.fragment or any(c.isspace() for c in chart)):
        raise ValueError('Chart repository must be an untagged OCI URL without credentials')
    chart_host = parsed.netloc
    if image_default:
        default_parts = urlsplit('https://' + image_default)
        if (not default_parts.hostname or default_parts.username or default_parts.password
                or default_parts.query or default_parts.fragment or '://' in image_default
                or any(c.isspace() for c in image_default)):
            raise ValueError('Default image registry must be a host and optional path')
        if image_host and image_host != default_parts.netloc:
            raise ValueError('Image host and default image registry must match')
    selected_image_host = image_host or (urlsplit('https://' + image_default).netloc if image_default else '') or registry_host or (
        'docker-private.infra.cloudera.com' if mode == 'nightly' else chart_host)
    host = urlsplit('https://' + selected_image_host)
    if (not host.hostname or host.username or host.password or host.path or host.query
            or host.fragment or any(c.isspace() for c in selected_image_host)):
        raise ValueError('Image registry host must be a host, optionally with a port')
    if image_default:
        image_registry = image_default
    elif selected_image_host in _REGISTRIES:
        suffix = _REGISTRIES[selected_image_host][1]
        image_registry = selected_image_host + ('/' + suffix if suffix else '')
    else:
        raise ValueError('Specify an image registry path for an unrecognized registry host')
    internal = image_internal or image_registry
    internal_host = urlsplit('https://' + internal)
    if (not internal_host.hostname or internal_host.username or internal_host.password
            or internal_host.query or internal_host.fragment or '://' in internal
            or any(c.isspace() for c in internal)):
        raise ValueError('Internal image registry must be a host and optional path')

    entries = {}
    if mode == 'nightly':
        entries.update({name: {'auth': ''} for name in (
            'docker-private.infra.cloudera.com', 'docker-dev.repository.cloudera.com',
            'docker-sandbox.infra.cloudera.com', 'container.repository.cloudera.com')})
    entries.setdefault(chart_host, {'auth': ''})
    entries.setdefault(selected_image_host, {'auth': ''})
    entries.setdefault(internal_host.netloc, {'auth': ''})
    if username:
        import base64
        token = base64.b64encode(f'{username}:{password}'.encode()).decode()
        entries[chart_host] = {'auth': token}
    if auths is not None:
        if not isinstance(auths, dict):
            raise ValueError('Registry auths must be a mapping')
        for name, value in auths.items():
            if not isinstance(name, str) or not isinstance(value, dict):
                raise ValueError('Invalid registry authentication entry')
            parsed_name = urlsplit('https://' + name)
            if (not parsed_name.hostname or parsed_name.username or parsed_name.password
                    or parsed_name.path or parsed_name.query or parsed_name.fragment
                    or any(c.isspace() for c in name)):
                raise ValueError('Registry authentication keys must be hosts')
            if any(k not in ('auth', 'username', 'password', 'email') or not isinstance(v, str)
                   for k, v in value.items()):
                raise ValueError('Invalid registry authentication fields')
            if bool(value.get('username')) != bool(value.get('password')):
                raise ValueError('Registry usernames and passwords must be supplied together')
            if 'auth' not in value and value.get('username'):
                import base64
                value = dict(value, auth=base64.b64encode(
                    f"{value['username']}:{value['password']}".encode()).decode())
            entries[name] = value
    return {'chart': chart, 'chart_host': chart_host, 'image_host': selected_image_host,
            'image_default': image_registry, 'image_internal': internal, 'auths': entries}


class FilterModule:
    def filters(self):
        return {'awc_catalog_registry': catalog_registry}
