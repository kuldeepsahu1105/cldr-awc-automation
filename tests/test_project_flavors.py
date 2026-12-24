import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


MODULE_PATH = (Path(__file__).resolve().parents[1] / 'collections/ansible_collections/cldr/automation'
               / 'plugins/modules/ccf_project_flavors.py')
spec = importlib.util.spec_from_file_location('ccf_project_flavors', MODULE_PATH)
flavors_module = importlib.util.module_from_spec(spec)
basic = types.ModuleType('ansible.module_utils.basic')
basic.AnsibleModule = None
urls = types.ModuleType('ansible.module_utils.urls')
urls.open_url = None
with patch.dict(sys.modules, {'ansible': types.ModuleType('ansible'),
                              'ansible.module_utils': types.ModuleType('ansible.module_utils'),
                              'ansible.module_utils.basic': basic,
                              'ansible.module_utils.urls': urls}):
    spec.loader.exec_module(flavors_module)


class Finished(Exception):
    def __init__(self, result):
        self.result = result


class FakeModule:
    def __init__(self, params, check=False):
        self.params = params
        self.check_mode = check

    def fail_json(self, **kwargs):
        raise Finished(dict(failed=True, **kwargs))

    def exit_json(self, **kwargs):
        raise Finished(kwargs)


class Response:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def getcode(self):
        return 200

    def read(self, _):
        return self.data


class FlavorTests(unittest.TestCase):
    def setUp(self):
        self.params = dict(api_url='https://ccf.example', organization_id=7, project_id=42,
                           cloud_credential_id=9, flavors=['small', 'large', 'small'],
                           token='secret-token', access_key=None, secret_key=None, ca_path=None)
        self.projects = [{'id': 42, 'organizationId': 7}]
        self.credentials = [{'id': 9, 'organizationId': 7, 'projects': [{'id': 42}]}]
        self.available = [{'name': 'small'}, {'name': 'large'}]
        self.bound = [{'id': 10, 'projectId': 42, 'name': 'small'}]
        self.calls = []
        self.writes = []
        self.bad_page = False
        self.apply_write = True

    def request(self, url, **kwargs):
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        self.calls.append((parsed.path, query, kwargs))
        self.assertTrue(kwargs['validate_certs'])
        self.assertEqual(kwargs['follow_redirects'], 'none')
        self.assertFalse(kwargs['use_netrc'])
        if kwargs['method'] == 'POST':
            body = json.loads(kwargs['data'])
            self.writes.append(body)
            if self.apply_write:
                for name in body['flavors']:
                    self.bound.append({'id': len(self.bound) + 10, 'projectId': 42, 'name': name})
            return Response({})
        if parsed.path == '/api/v1/cloudcredentials':
            return Response(self.credentials)
        if parsed.path == '/api/v1/projects':
            data = self.projects
        elif parsed.path == '/api/v1/cloudcredentials/flavors/9':
            data = self.available
        elif parsed.path == '/api/v1/flavors/projects/list':
            self.assertEqual(query['ProjectId'], ['42'])
            self.assertEqual(query['OrganizationId'], ['7'])
            data = self.bound
        else:
            self.fail('unexpected API path')
        offset = int(query['Offset'][0])
        batch = data[offset:offset + 100]
        result = {'data': batch, 'totalCount': len(data)}
        if parsed.path != '/api/v1/cloudcredentials/flavors/9':
            more = offset + len(batch) < len(data)
            result.update(offset=offset, hasMore=more,
                          nextOffset=offset + len(batch) if more else None)
            if self.bad_page:
                result['hasMore'] = not more
        return Response(result)

    def run_module(self, check=False):
        module = FakeModule(self.params, check)
        with patch.object(flavors_module, 'AnsibleModule', return_value=module), \
             patch.object(flavors_module, 'open_url', side_effect=self.request), \
             patch.object(flavors_module.time, 'sleep'):
            with self.assertRaises(Finished) as result:
                flavors_module.main()
        return result.exception.result

    def test_bind_missing_and_reuse(self):
        result = self.run_module()
        self.assertTrue(result['changed'])
        self.assertEqual(result['flavors'], ['small', 'large'])
        self.assertEqual(result['missing_flavors'], ['large'])
        self.assertEqual(self.writes, [{'projectId': 42, 'flavors': ['large']}])
        self.assertFalse(self.run_module()['changed'])
        self.assertEqual(len(self.writes), 1)

    def test_check_mode(self):
        result = self.run_module(check=True)
        self.assertTrue(result['changed'])
        self.assertEqual(result['missing_flavors'], ['large'])
        self.assertEqual(self.writes, [])

    def test_missing_credential_association_or_unavailable_flavor_fails_without_writes(self):
        self.credentials[0]['projects'] = []
        self.assertTrue(self.run_module()['failed'])
        self.credentials[0]['projects'] = [{'id': 42}]
        self.available.pop()
        self.assertTrue(self.run_module()['failed'])
        self.assertEqual(self.writes, [])

    def test_duplicate_association_and_incomplete_page_fail(self):
        self.credentials.append({'id': 11, 'organizationId': 7, 'projects': [{'id': 42}]})
        self.assertTrue(self.run_module()['failed'])
        self.credentials.pop()
        self.bad_page = True
        self.assertTrue(self.run_module()['failed'])
        self.assertEqual(self.writes, [])

    def test_pagination_and_duplicate_available_names(self):
        self.available = [{'name': 'extra-%s' % n} for n in range(101)] + self.available
        self.assertTrue(self.run_module()['changed'])
        self.assertTrue(any(query.get('Offset') == ['100'] for path, query, _ in self.calls
                            if path == '/api/v1/cloudcredentials/flavors/9'))
        self.available.append({'name': 'small'})
        result = self.run_module()
        self.assertTrue(result['failed'])
        self.assertIn('duplicate', result['msg'])
        self.assertEqual(len(self.writes), 1)

    def test_post_verification_failure_reports_possible_change(self):
        self.apply_write = False
        result = self.run_module()
        self.assertTrue(result['failed'])
        self.assertTrue(result['changed'])
        self.assertIn('may have changed', result['msg'])
        self.assertNotIn('secret-token', result['msg'])
        self.assertEqual(len(self.writes), 1)

    def test_invalid_inputs_and_cross_project_binding_fail_closed(self):
        self.params['api_url'] = 'http://ccf.example'
        self.assertTrue(self.run_module()['failed'])
        self.params['api_url'] = 'https://ccf.example'
        self.params['flavors'] = [' small']
        self.assertTrue(self.run_module()['failed'])
        self.params['flavors'] = ['small']
        self.bound[0]['projectId'] = 99
        self.assertTrue(self.run_module()['failed'])
        self.assertEqual(self.writes, [])


if __name__ == '__main__':
    unittest.main()
