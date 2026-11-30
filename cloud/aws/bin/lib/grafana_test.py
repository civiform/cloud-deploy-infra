import json
import os
import subprocess
import unittest

from typing import Dict, List, Optional
from unittest import mock

from cloud.aws.bin.lib.grafana import GRAFANA_CONFIGURATION_TF_VAR
from cloud.aws.bin.lib.grafana import GRAFANA_UPGRADE_TF_VAR
from cloud.aws.bin.lib.grafana import MINIMUM_GRAFANA_VERSION
from cloud.aws.bin.lib.grafana import check_for_upgrade
from cloud.aws.bin.lib.grafana import _parse_version

# The versions FakeAwsCli reports as offered in the region by default.
REGIONAL_VERSIONS = ['8.4', '9.4', '10.4', '11.0', '12.4']


class FakeConfig:

    def __init__(self, config_vars: Optional[Dict[str, str]] = None):
        self.app_prefix = 'test'
        self.aws_region = 'us-east-1'
        self._config_vars = config_vars or {}

    def get_config_var(self, key: str) -> Optional[str]:
        return self._config_vars.get(key)


class FakeAwsCli:

    def __init__(
            self,
            workspace: Optional[Dict] = None,
            upgrade_versions: Optional[List[str]] = None,
            regional_versions: Optional[List[str]] = None,
            regional_versions_raise: bool = False,
            raises: bool = False,
            versions_raise: bool = False,
            configuration: Optional[Dict] = None,
            configuration_raises: bool = False):
        self._workspace = workspace
        self._upgrade_versions = upgrade_versions or []
        self._regional_versions = regional_versions or REGIONAL_VERSIONS
        self._regional_versions_raise = regional_versions_raise
        self._raises = raises
        self._versions_raise = versions_raise
        self._configuration = configuration or alerting(False)
        self._configuration_raises = configuration_raises

    def get_grafana_workspace(self, workspace_id: str) -> Dict:
        if self._raises:
            raise subprocess.CalledProcessError(
                1, 'aws grafana describe-workspace')
        return self._workspace

    def get_grafana_versions(self) -> List[str]:
        if self._regional_versions_raise:
            raise subprocess.CalledProcessError(1, 'aws grafana list-versions')
        return self._regional_versions

    def get_grafana_upgrade_versions(self, workspace_id: str) -> List[str]:
        if self._versions_raise:
            raise subprocess.CalledProcessError(1, 'aws grafana list-versions')
        return self._upgrade_versions

    def get_grafana_workspace_configuration(self, workspace_id: str) -> Dict:
        if self._configuration_raises:
            raise subprocess.CalledProcessError(
                1, 'aws grafana describe-workspace-configuration')
        return self._configuration


WORKSPACE_ID = 'g-0123456789'


def patch_workspace_id(test: unittest.TestCase) -> mock.Mock:
    """
    Stands in for reading the workspace id from the Terraform state. Set
    return_value to None on the returned mock for a deployment without a
    workspace, or side_effect to an exception to make the read fail.
    """
    patcher = mock.patch(
        'cloud.aws.bin.lib.grafana._grafana_workspace_id',
        return_value=WORKSPACE_ID)
    workspace_id = patcher.start()
    test.addCleanup(patcher.stop)
    return workspace_id


def applied_version() -> Optional[str]:
    """The Grafana version the check handed to Terraform, if any."""
    return os.environ.get(GRAFANA_UPGRADE_TF_VAR)


def applied_configuration() -> Optional[Dict]:
    """The workspace configuration the check handed to Terraform, if any."""
    value = os.environ.get(GRAFANA_CONFIGURATION_TF_VAR)
    return None if value is None else json.loads(value)


def workspace(version: str) -> Dict:
    return {
        'id': WORKSPACE_ID,
        'name': 'test-civiform-metrics',
        'grafanaVersion': version
    }


def alerting(enabled: bool, plugins: bool = False) -> Dict:
    return {
        'plugins': {
            'pluginAdminEnabled': plugins
        },
        'unifiedAlerting': {
            'enabled': enabled
        }
    }


class TestParseVersion(unittest.TestCase):

    def test_parses_into_comparable_tuple(self):
        self.assertEqual(_parse_version('10.4'), (10, 4))

    def test_orders_by_number_and_not_by_string(self):
        self.assertLess(_parse_version('9.4'), _parse_version('10.4'))
        self.assertLess(_parse_version('10.4'), _parse_version('12.4'))

    def test_raises_on_unparseable_version(self):
        with self.assertRaises(ValueError):
            _parse_version('10.4-preview')


class TestCheckForGrafanaUpgrade(unittest.TestCase):

    def setUp(self):
        # Skip the confirmation prompt by default. The prompt itself is
        # covered by TestGrafanaUpgradeConfirmation.
        patcher = mock.patch.dict(os.environ, {'SKIP_USER_INPUT': 'true'})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(GRAFANA_UPGRADE_TF_VAR, None)
        os.environ.pop(GRAFANA_CONFIGURATION_TF_VAR, None)
        self.workspace_id = patch_workspace_id(self)

    def test_upgrades_workspace_below_the_floor(self):
        config = FakeConfig()
        aws = FakeAwsCli(
            workspace=workspace('9.4'),
            upgrade_versions=[MINIMUM_GRAFANA_VERSION])

        check_for_upgrade(config, aws)

        self.assertEqual(applied_version(), MINIMUM_GRAFANA_VERSION)

    def test_leaves_workspace_already_at_the_floor_alone(self):
        config = FakeConfig()
        aws = FakeAwsCli(workspace=workspace(MINIMUM_GRAFANA_VERSION))

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_does_not_downgrade_workspace_above_the_floor(self):
        config = FakeConfig()
        aws = FakeAwsCli(workspace=workspace('12.4'))

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_exits_when_configured_version_is_older_than_the_workspace(self):
        config = FakeConfig({'GRAFANA_VERSION': '10.4'})
        aws = FakeAwsCli(workspace=workspace('12.4'))

        with self.assertRaises(SystemExit):
            check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_uses_configured_version_when_it_is_an_upgrade(self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli(
            workspace=workspace('10.4'),
            upgrade_versions=['12.4'],
            configuration=alerting(True))

        check_for_upgrade(config, aws)

        self.assertEqual(applied_version(), '12.4')

    def test_steps_towards_the_target_when_it_is_not_offered_yet(self):
        config = FakeConfig()
        aws = FakeAwsCli(workspace=workspace('8.4'), upgrade_versions=['9.4'])

        check_for_upgrade(config, aws)

        self.assertEqual(applied_version(), '9.4')

    def test_takes_the_largest_step_that_does_not_pass_the_target(self):
        config = FakeConfig({'GRAFANA_VERSION': '10.4'})
        aws = FakeAwsCli(
            workspace=workspace('8.4'),
            upgrade_versions=['9.4', '10.4', '12.4'])

        check_for_upgrade(config, aws)

        self.assertEqual(applied_version(), '10.4')

    def test_skips_when_aws_offers_nothing_towards_the_target(self):
        config = FakeConfig()
        aws = FakeAwsCli(workspace=workspace('9.4'), upgrade_versions=[])

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_configured_version_is_not_offered(self):
        config = FakeConfig({'GRAFANA_VERSION': '11.0'})
        aws = FakeAwsCli(workspace=workspace('10.4'), upgrade_versions=['12.4'])

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_steps_towards_a_configured_target_offered_in_the_region(self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli(workspace=workspace('9.4'), upgrade_versions=['10.4'])

        check_for_upgrade(config, aws)

        self.assertEqual(applied_version(), '10.4')

    def test_exits_before_stepping_when_the_region_does_not_offer_the_target(
            self):
        config = FakeConfig({'GRAFANA_VERSION': '11.0'})
        aws = FakeAwsCli(
            workspace=workspace('9.4'),
            upgrade_versions=['10.4'],
            regional_versions=['9.4', '10.4', '12.4'])

        with self.assertRaises(SystemExit):
            check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_regional_lookup_fails_with_a_configured_version(
            self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli(
            workspace=workspace('9.4'),
            upgrade_versions=['10.4'],
            regional_versions_raise=True)

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_exits_when_configured_version_is_not_numeric(self):
        config = FakeConfig({'GRAFANA_VERSION': '10.4-preview'})
        aws = FakeAwsCli(workspace=workspace('9.4'), upgrade_versions=['10.4'])

        with self.assertRaises(SystemExit):
            check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_workspace_version_is_not_numeric(self):
        config = FakeConfig()
        aws = FakeAwsCli(
            workspace=workspace('9.4-custom'), upgrade_versions=['10.4'])

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_ignores_unparseable_offered_versions(self):
        config = FakeConfig()
        aws = FakeAwsCli(
            workspace=workspace('9.4'),
            upgrade_versions=['10.4-preview', '10.4'])

        check_for_upgrade(config, aws)

        self.assertEqual(applied_version(), '10.4')

    def test_skips_when_there_is_no_workspace(self):
        config = FakeConfig()
        aws = FakeAwsCli()
        self.workspace_id.return_value = None

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_creates_a_new_workspace_at_the_configured_version(self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli()
        self.workspace_id.return_value = None

        check_for_upgrade(config, aws)

        self.assertEqual(applied_version(), '12.4')

    def test_exits_before_creating_a_workspace_at_a_non_numeric_version(self):
        config = FakeConfig({'GRAFANA_VERSION': '10,4'})
        aws = FakeAwsCli()
        self.workspace_id.return_value = None

        with self.assertRaises(SystemExit):
            check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_exits_before_creating_a_workspace_at_a_version_the_region_lacks(
            self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli(regional_versions=['9.4', '10.4'])
        self.workspace_id.return_value = None

        with self.assertRaises(SystemExit):
            check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_creates_a_workspace_at_the_default_when_the_region_lookup_fails(
            self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli(regional_versions_raise=True)
        self.workspace_id.return_value = None

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_workspace_lookup_fails(self):
        config = FakeConfig()
        aws = FakeAwsCli(raises=True)

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_workspace_lookup_fails_with_a_configured_version(
            self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli(raises=True)

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_state_cannot_be_read(self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli(workspace=workspace('9.4'), upgrade_versions=['10.4'])
        self.workspace_id.side_effect = subprocess.CalledProcessError(
            1, 'terraform state pull')

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_version_lookup_fails(self):
        config = FakeConfig()
        aws = FakeAwsCli(workspace=workspace('9.4'), versions_raise=True)

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_version_lookup_fails_with_a_configured_version(
            self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli(workspace=workspace('9.4'), versions_raise=True)

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_workspace_lookup_output_is_not_json(self):
        config = FakeConfig()
        aws = FakeAwsCli(workspace=workspace('9.4'))

        with mock.patch.object(aws, 'get_grafana_workspace',
                               side_effect=json.JSONDecodeError(
                                   'Expecting value', 'warning: ...', 0)):
            check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_workspace_lookup_output_is_not_ascii(self):
        config = FakeConfig()
        aws = FakeAwsCli(workspace=workspace('9.4'))

        with mock.patch.object(aws, 'get_grafana_workspace',
                               side_effect=UnicodeDecodeError(
                                   'ascii', b'\xc3\xa9', 0, 1,
                                   'ordinal not in range(128)')):
            check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_version_output_is_unreadable_with_a_configured_version(
            self):
        config = FakeConfig({'GRAFANA_VERSION': '12.4'})
        aws = FakeAwsCli(workspace=workspace('9.4'), upgrade_versions=['10.4'])

        with mock.patch.object(aws, 'get_grafana_upgrade_versions',
                               side_effect=KeyError('grafanaVersions')):
            check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())

    def test_skips_when_the_workspace_version_is_unparseable(self):
        config = FakeConfig()
        aws = FakeAwsCli(workspace=workspace('unknown'))

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_version())


class TestGrafanaAlertingBeforeV12(unittest.TestCase):

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {'SKIP_USER_INPUT': 'true'})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(GRAFANA_UPGRADE_TF_VAR, None)
        os.environ.pop(GRAFANA_CONFIGURATION_TF_VAR, None)
        self.workspace_id = patch_workspace_id(self)

        self.config = FakeConfig({'GRAFANA_VERSION': '12.4'})

    def test_turns_alerting_on_instead_of_upgrading_to_v12(self):
        aws = FakeAwsCli(
            workspace=workspace('11.0'),
            upgrade_versions=['12.4'],
            configuration=alerting(False, plugins=True))

        check_for_upgrade(self.config, aws)

        self.assertEqual(applied_configuration(), alerting(True, plugins=True))
        self.assertIsNone(applied_version())

    def test_upgrades_to_v12_once_alerting_is_on(self):
        aws = FakeAwsCli(
            workspace=workspace('11.0'),
            upgrade_versions=['12.4'],
            configuration=alerting(True))

        check_for_upgrade(self.config, aws)

        self.assertIsNone(applied_configuration())
        self.assertEqual(applied_version(), '12.4')

    def test_does_not_touch_alerting_below_v12(self):
        config = FakeConfig({'GRAFANA_VERSION': '11.0'})
        aws = FakeAwsCli(
            workspace=workspace('10.4'),
            upgrade_versions=['11.0'],
            configuration_raises=True)

        check_for_upgrade(config, aws)

        self.assertIsNone(applied_configuration())
        self.assertEqual(applied_version(), '11.0')

    def test_skips_when_configuration_cannot_be_read(self):
        aws = FakeAwsCli(
            workspace=workspace('11.0'),
            upgrade_versions=['12.4'],
            configuration_raises=True)

        check_for_upgrade(self.config, aws)

        self.assertIsNone(applied_configuration())
        self.assertIsNone(applied_version())

    def test_does_not_turn_alerting_on_when_user_declines(self):
        aws = FakeAwsCli(workspace=workspace('11.0'), upgrade_versions=['12.4'])

        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch('builtins.input', return_value='n'):
                with self.assertRaises(SystemExit):
                    check_for_upgrade(self.config, aws)

                self.assertIsNone(applied_configuration())
                self.assertIsNone(applied_version())


class TestGrafanaUpgradeConfirmation(unittest.TestCase):

    def setUp(self):
        env = {
            k: v for k, v in os.environ.items() if k not in (
                'SKIP_USER_INPUT', GRAFANA_UPGRADE_TF_VAR,
                GRAFANA_CONFIGURATION_TF_VAR)
        }
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.workspace_id = patch_workspace_id(self)

        self.config = FakeConfig()
        self.aws = FakeAwsCli(
            workspace=workspace('9.4'),
            upgrade_versions=[MINIMUM_GRAFANA_VERSION])

    def test_applies_upgrade_when_user_confirms(self):
        with mock.patch('builtins.input', return_value='y'):
            check_for_upgrade(self.config, self.aws)

        self.assertEqual(applied_version(), MINIMUM_GRAFANA_VERSION)

    def test_skips_upgrade_and_continues_when_user_declines(self):
        with mock.patch('builtins.input', return_value='n'):
            check_for_upgrade(self.config, self.aws)

        self.assertIsNone(applied_version())

    def test_skips_upgrade_and_continues_on_empty_answer(self):
        with mock.patch('builtins.input', return_value=''):
            check_for_upgrade(self.config, self.aws)

        self.assertIsNone(applied_version())

    def test_exits_when_user_declines_an_upgrade_grafana_version_asked_for(
            self):
        config = FakeConfig({'GRAFANA_VERSION': MINIMUM_GRAFANA_VERSION})

        with mock.patch('builtins.input', return_value='n'):
            with self.assertRaises(SystemExit):
                check_for_upgrade(config, self.aws)

        self.assertIsNone(applied_version())

    def test_does_not_prompt_when_skip_user_input_is_set(self):
        with mock.patch.dict(os.environ, {'SKIP_USER_INPUT': 'true'}):
            with mock.patch('builtins.input') as prompt:
                check_for_upgrade(self.config, self.aws)

            self.assertEqual(applied_version(), MINIMUM_GRAFANA_VERSION)

        prompt.assert_not_called()


if __name__ == '__main__':
    unittest.main()
