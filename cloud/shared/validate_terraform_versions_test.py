import unittest
from unittest import mock

from cloud.shared import validate_terraform_versions as validator


def selections(aws_version, modules=None):
    providers = {'hashicorp/aws': aws_version}
    return {
        'version': {
            'provider_selections': providers
        },
        'modules': {
            'modules': modules
        }
    }


def logs(key, version):
    return {'key': key, 'source': 'org/logs/aws', 'version': version}


def conflicts(**roots):
    with mock.patch.object(
            validator, 'terraform_json',
            side_effect=lambda root, command: roots[root][command]):
        return list(validator.version_conflicts(roots))


class TestVersionConflicts(unittest.TestCase):

    def test_matching_versions_and_local_modules(self):
        local = {'key': 'local', 'source': '../local', 'version': ''}
        self.assertEqual(
            conflicts(
                app=selections('6.74.0', [local, logs('one', '1.0.0')]),
                setup=selections('6.74.0', [logs('two', '1.0.0')]),
                dns=selections('6.74.0')), [])

    def test_reports_provider_conflict_across_roots(self):
        errors = conflicts(app=selections('6.74.0'), dns=selections('6.75.0'))
        self.assertEqual(
            errors, [
                'Conflicting provider versions for hashicorp/aws:\n'
                '  6.74.0 in app\n  6.75.0 in dns'
            ])

    def test_reports_module_conflict_within_root(self):
        modules = [logs('one', '1.0.0'), logs('two', '1.1.0')]
        self.assertEqual(
            conflicts(app=selections('6.74.0', modules)), [
                'Conflicting module versions for org/logs/aws:\n'
                '  1.0.0 in app (one)\n  1.1.0 in app (two)'
            ])
