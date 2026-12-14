import json
import unittest

from typing import Dict, List
from unittest import mock

from cloud.shared.bin.lib import terraform


def state(resources: List[Dict]) -> bytes:
    return json.dumps({'version': 4, 'resources': resources}).encode()


def grafana_workspace(workspace_id: str, module: str = None) -> Dict:
    resource = {
        'mode': 'managed',
        'type': 'aws_grafana_workspace',
        'name': 'CiviForm_metrics',
        'instances': [{
            'index_key': 0,
            'attributes': {
                'id': workspace_id
            }
        }]
    }
    if module:
        resource['module'] = module
    return resource


@mock.patch.object(terraform, 'capture_stderr', return_value=('', 0))
class TestPerformInit(unittest.TestCase):

    def test_local_backend_uses_locked_providers(self, run):
        config = mock.Mock(use_local_backend=True)
        config.get_template_dir.return_value = 'template'
        terraform.perform_init(config)
        run.assert_called_once_with(
            'terraform -chdir=template init -lockfile=readonly -reconfigure')

    def test_remote_backend_uses_locked_providers(self, run):
        config = mock.Mock(
            use_local_backend=False, backend_vars_filename='backend_vars')
        with mock.patch('os.path.exists', return_value=True):
            terraform.perform_init(config, 'template')
        run.assert_called_once_with(
            'terraform -chdir=template init -lockfile=readonly -input=false '
            '-backend-config=backend_vars')


class TestFindResourceId(unittest.TestCase):

    def setUp(self):
        self.config = mock.Mock()

    def find(self, state_json: bytes):
        with mock.patch('subprocess.check_output', return_value=state_json):
            return terraform.find_resource_id(
                self.config,
                'aws_grafana_workspace',
                'CiviForm_metrics',
                terraform_template_dir='template')

    def test_returns_the_id_of_the_resource(self):
        self.assertEqual(self.find(state([grafana_workspace('g-1')])), 'g-1')

    def test_returns_none_when_the_state_has_no_such_resource(self):
        self.assertIsNone(self.find(state([])))

    def test_returns_none_for_an_empty_state(self):
        self.assertIsNone(self.find(b''))

    def test_returns_none_when_the_resource_has_no_instances(self):
        resource = dict(grafana_workspace('g-1'), instances=[])

        self.assertIsNone(self.find(state([resource])))

    def test_ignores_a_resource_with_the_same_name_in_a_module(self):
        self.assertEqual(
            self.find(
                state(
                    [
                        grafana_workspace('g-module', module='module.other'),
                        grafana_workspace('g-1'),
                    ])), 'g-1')

    def test_ignores_a_data_source_with_the_same_name(self):
        data_source = dict(grafana_workspace('g-data'), mode='data')

        self.assertEqual(
            self.find(state([data_source, grafana_workspace('g-1')])), 'g-1')


if __name__ == '__main__':
    unittest.main()
