import base64
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('awc_catalog_registry', ROOT / 'collections/ansible_collections/cldr/automation/plugins/filter/awc_catalog_registry.py')
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)


class CatalogRegistryTest(unittest.TestCase):
    def test_supported_registry_defaults_and_pull_auth(self):
        cases = (
            ('docker-dev.repository.cloudera.com', 'awc-int', '/awc-int'),
            ('container.repository.cloudera.com', 'awc', '/awc'),
            ('docker-private.infra.cloudera.com', 'awc', ''),
        )
        for host, chart_prefix, image_suffix in cases:
            with self.subTest(host=host):
                result = registry.catalog_registry('stable', registry_host=host,
                                                   username='chart-user', password='chart-password')
                self.assertEqual(result['chart'], f'oci://{host}/{chart_prefix}/cloudera-helm/awc-core/anywhere-cloud')
                self.assertEqual(result['image_default'], host + image_suffix)
                self.assertEqual(result['image_internal'], host + image_suffix)
                self.assertEqual(result['image_host'], host)
                self.assertEqual(base64.b64decode(result['auths'][host]['auth']), b'chart-user:chart-password')

    def test_explicit_chart_and_distinct_image_credentials(self):
        result = registry.catalog_registry(
            'stable', repository_url='oci://container.repository.cloudera.com/custom/chart',
            registry_host='docker-dev.repository.cloudera.com', username='chart-user', password='chart-password',
            auths={'docker-dev.repository.cloudera.com': {'username': 'image-user', 'password': 'image-password'}})
        self.assertEqual(result['chart'], 'oci://container.repository.cloudera.com/custom/chart')
        self.assertEqual(result['image_default'], 'docker-dev.repository.cloudera.com/awc-int')
        self.assertEqual(base64.b64decode(result['auths']['container.repository.cloudera.com']['auth']), b'chart-user:chart-password')
        self.assertEqual(base64.b64decode(result['auths']['docker-dev.repository.cloudera.com']['auth']), b'image-user:image-password')

    def test_nightly_release_source_and_explicit_registry_override(self):
        release = 'oci://docker-private.infra.cloudera.com/releases/anywhere-cloud:2.0'
        original = registry.catalog_registry('nightly', release_image=release)
        self.assertEqual(original['chart'], release.rsplit(':', 1)[0])
        self.assertEqual(original['image_default'], 'docker-private.infra.cloudera.com')
        for host, prefix, image_path in (
                ('docker-dev.repository.cloudera.com', 'awc-int', '/awc-int'),
                ('container.repository.cloudera.com', 'awc', '/awc'),
                ('docker-private.infra.cloudera.com', 'awc', '')):
            with self.subTest(host=host):
                selected = registry.catalog_registry('nightly', release_image=release, registry_host=host)
                self.assertEqual(selected['chart'], f'oci://{host}/{prefix}/cloudera-helm/awc-core/anywhere-cloud')
                self.assertEqual(selected['image_default'], host + image_path)
                self.assertIn(host, selected['auths'])

    def test_custom_values_and_invalid_credential_inputs(self):
        result = registry.catalog_registry('stable', repository_url='oci://custom.example/custom/chart',
                                           image_default='images.example/team', image_internal='internal.example/team')
        self.assertEqual(result['chart'], 'oci://custom.example/custom/chart')
        self.assertEqual(result['image_host'], 'images.example')
        self.assertEqual(result['image_internal'], 'internal.example/team')
        self.assertIn('images.example', result['auths'])
        self.assertIn('internal.example', result['auths'])
        with self.assertRaises(ValueError):
            registry.catalog_registry('stable', registry_host='container.repository.cloudera.com', username='only-user')
        with self.assertRaises(ValueError):
            registry.catalog_registry('stable', repository_url='oci://user:password@registry.example/chart', image_default='images.example/team')
        with self.assertRaises(ValueError):
            registry.catalog_registry('stable', registry_host='container.repository.cloudera.com',
                                      auths={'images.example': {'username': 'user'}})
        with self.assertRaises(ValueError):
            registry.catalog_registry('stable', repository_url='oci://custom.example/chart')
        with self.assertRaises(ValueError):
            registry.catalog_registry('nightly', registry_host='docker-dev.repository.cloudera.com', release_image='not-a-tag')
        with self.assertRaises(ValueError):
            registry.catalog_registry('nightly', registry_host='docker-dev.repository.cloudera.com', release_image='oci://registry.example:443')


if __name__ == '__main__':
    unittest.main()
