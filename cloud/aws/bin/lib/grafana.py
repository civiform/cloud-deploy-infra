"""
Keeps the Amazon Managed Grafana workspace on a supported version during
deploys. See check_for_upgrade.
"""

import json
import textwrap
import os
import subprocess

from typing import Optional

from cloud.aws.templates.aws_oidc.bin import resources
from cloud.aws.templates.aws_oidc.bin.aws_cli import AwsCli
from cloud.shared.bin.lib import terraform
from cloud.shared.bin.lib.print import print
from cloud.shared.bin.lib.color import red, yellow, cyan
from cloud.shared.bin.lib.config_loader import ConfigLoader

MINIMUM_GRAFANA_VERSION = '10.4'

# Grafana 12 removed classic dashboard alerting, and Amazon Managed Grafana
# refuses to upgrade a workspace to it while Grafana alerting is still off.
GRAFANA_ALERTING_REQUIRED_VERSION = '12'

# The Grafana version Terraform applies. GRAFANA_VERSION in civiform_config.sh
# is only the target; this check sets this variable to the next step once it
# has verified it. Every other command leaves it unset, and a null
# grafana_upgrade_version makes Terraform leave the workspace alone.
GRAFANA_UPGRADE_TF_VAR = 'TF_VAR_grafana_upgrade_version'

# The workspace configuration Terraform applies, set the same way. It is only
# set to turn Grafana alerting on ahead of an upgrade to Grafana 12, so a
# deploy that does not need that leaves the configuration alone.
GRAFANA_CONFIGURATION_TF_VAR = 'TF_VAR_grafana_configuration'

# What a read-only Grafana lookup can raise. Besides a failed command,
# AwsCli raises ValueError when the output is not ASCII JSON (a warning on
# stderr, or a non-ASCII workspace description) and KeyError when a field
# is missing.
GRAFANA_LOOKUP_ERRORS = (subprocess.CalledProcessError, ValueError, KeyError)


def _parse_version(version: str) -> tuple:
    """Parses '10.4' into (10, 4) so versions can be compared numerically."""
    return tuple(int(part) for part in version.split('.'))


def check_for_upgrade(config: ConfigLoader, aws: AwsCli):
    """
    Sets GRAFANA_UPGRADE_TF_VAR when the workspace needs upgrading, so
    Terraform applies it. Amazon Managed Grafana rejects downgrades and
    upgrades one version at a time, so the next step is taken from the
    versions AWS offers, towards GRAFANA_VERSION if it is set and
    MINIMUM_GRAFANA_VERSION otherwise.
    """
    workspace_name = f'{config.app_prefix}-{resources.GRAFANA_WORKSPACE}'
    specified_version = config.get_config_var('GRAFANA_VERSION')

    try:
        workspace_id = _grafana_workspace_id(config)
        workspace = None if workspace_id is None else aws.get_grafana_workspace(
            workspace_id)
    except GRAFANA_LOOKUP_ERRORS:
        _skip_grafana_upgrade(
            f'Could not read the Grafana workspace {workspace_name} to check its version.'
        )
        return

    if workspace is None:
        # Terraform creates the workspace on this deploy, if monitoring is on.
        # Check GRAFANA_VERSION here so a bad value stops the deploy before
        # Terraform applies anything, rather than failing partway through.
        if not specified_version:
            return

        try:
            _parse_version(specified_version)
        except ValueError:
            _exit_for_unparseable_grafana_version(specified_version)

        if not _check_offered_in_region(config, aws, specified_version):
            print(
                yellow(
                    f'Could not list the Grafana versions offered in {config.aws_region}. Terraform creates {workspace_name} at the AWS default Grafana version instead of {specified_version}, and later deploys upgrade it.'
                ))
            return

        os.environ[GRAFANA_UPGRADE_TF_VAR] = specified_version
        return

    current_version = workspace['grafanaVersion']
    target_version = specified_version or MINIMUM_GRAFANA_VERSION

    try:
        current = _parse_version(current_version)
        target = _parse_version(target_version)
    except ValueError:
        if specified_version:
            _exit_for_unparseable_grafana_version(specified_version)

        print(
            yellow(
                f'Could not parse the Grafana version {workspace_name} is running ({current_version}) as a numeric version. Skipping the Grafana version check and leaving the workspace as it is.'
            ))
        return

    if current > target:
        if specified_version:
            print(
                red(
                    f'GRAFANA_VERSION is set to {specified_version}, but {workspace_name} is already running Grafana {current_version}. Amazon Managed Grafana does not support downgrades. Remove GRAFANA_VERSION from your civiform_config.sh or set it to {current_version} or newer.'
                ))
            exit(1)
        return

    if current == target:
        return

    # A configured target is reached over several deploys, and each step is
    # permanent. Check that the region offers the target at all before taking
    # the first step, so the workspace is not left partway on a path that can
    # never finish.
    if specified_version and not _check_offered_in_region(config, aws,
                                                          specified_version):
        _skip_grafana_upgrade(
            f'Could not list the Grafana versions offered in {config.aws_region}.'
        )
        return

    # Take the largest offered version that does not pass the target.
    try:
        available_versions = aws.get_grafana_upgrade_versions(workspace['id'])
    except GRAFANA_LOOKUP_ERRORS:
        _skip_grafana_upgrade(
            f'Could not list the Grafana versions available to {workspace_name}.'
        )
        return

    steps = []
    for version in available_versions:
        try:
            parsed = _parse_version(version)
        except ValueError:
            continue
        if current < parsed <= target:
            steps.append((parsed, version))

    offered = ", ".join(available_versions) or "none"

    if not steps:
        if specified_version:
            print(
                yellow(
                    f'GRAFANA_VERSION is set to {specified_version}, but AWS does not currently offer an upgrade from Grafana {current_version} towards it for {workspace_name}. The versions it does offer are: {offered}. Skipping the Grafana upgrade and leaving the workspace as it is.'
                ))
            return

        print(
            yellow(
                textwrap.dedent(
                    f'''
                {workspace_name} is running Grafana {current_version}, which is older than the {target_version} this version of CiviForm expects, but AWS does not currently offer an upgrade towards it for this workspace. The versions it does offer are: {offered}.

                You can upgrade from the workspace page in the AWS console, or by setting GRAFANA_VERSION in your civiform_config.sh. Support for Grafana 9.4 in Amazon Managed Grafana ends on 2026-12-20.
                ''')))
        return

    _, next_version = max(steps)
    remaining = '' if next_version == target_version else f' This is one step towards {target_version}; later deploys will keep upgrading until the workspace reaches it.'

    try:
        configuration = _grafana_configuration_needing_alerting(
            aws, workspace, next_version)
    except GRAFANA_LOOKUP_ERRORS:
        _skip_grafana_upgrade(
            f'Could not read the configuration of {workspace_name} to check whether Grafana alerting is on, which Grafana {GRAFANA_ALERTING_REQUIRED_VERSION} requires.'
        )
        return

    if configuration is not None:
        _turn_on_grafana_alerting(
            workspace_name, configuration, next_version, specified_version)
        return

    print(
        cyan(
            textwrap.dedent(
                f'''
        Upgrading the {workspace_name} Grafana workspace from version {current_version} to {next_version}.{remaining}

        The workspace is briefly unavailable while it upgrades. This does not affect the CiviForm application itself, only the Grafana dashboards.
        ''')))

    if not _confirm_grafana_change(
            'Would you like to proceed with the Grafana upgrade? (y/N): ',
            specified_version):
        print(
            yellow(
                f'Skipping the Grafana upgrade and leaving {workspace_name} at Grafana {current_version}. To stop being asked, set GRAFANA_VERSION to {current_version} in your civiform_config.sh.'
            ))
        return

    os.environ[GRAFANA_UPGRADE_TF_VAR] = next_version


def _grafana_workspace_id(config: ConfigLoader) -> Optional[str]:
    """
    Returns the id of the Grafana workspace Terraform manages, or None if
    there is none yet. Reading it from the state rather than looking the
    workspace up by name means a second workspace with the same name, which
    Amazon Managed Grafana allows, can't be mistaken for it.
    """
    return terraform.find_resource_id(
        config, 'aws_grafana_workspace', 'CiviForm_metrics')


def _exit_for_unparseable_grafana_version(specified_version: str):
    """Stops the deploy because GRAFANA_VERSION is not a numeric version."""
    print(
        red(
            f'GRAFANA_VERSION is set to {specified_version}, which is not a numeric version like {MINIMUM_GRAFANA_VERSION}. Fix or remove GRAFANA_VERSION in your civiform_config.sh.'
        ))
    exit(1)


def _check_offered_in_region(
        config: ConfigLoader, aws: AwsCli, specified_version: str) -> bool:
    """
    Stops the deploy if Amazon Managed Grafana does not offer
    GRAFANA_VERSION in the region. Returns True once the version is
    confirmed offered, and False if the offered versions could not be
    listed.
    """
    try:
        regional_versions = aws.get_grafana_versions()
    except GRAFANA_LOOKUP_ERRORS:
        return False

    if specified_version not in regional_versions:
        regional = ", ".join(regional_versions) or "none"
        print(
            red(
                f'GRAFANA_VERSION is set to {specified_version}, but Amazon Managed Grafana does not offer that version in {config.aws_region}. The versions it does offer are: {regional}. Set GRAFANA_VERSION to one of those, or remove it from your civiform_config.sh.'
            ))
        exit(1)

    return True


def _skip_grafana_upgrade(reason: str):
    """
    Handles a Grafana lookup that failed. Terraform only changes the Grafana
    version when this check sets TF_VAR_grafana_upgrade_version, so skipping
    leaves the workspace as it is and the rest of the deploy carries on.
    """
    print(
        yellow(
            f'{reason} Skipping the Grafana upgrade and leaving the workspace as it is.'
        ))


def _confirm_grafana_change(
        question: str, specified_version: Optional[str]) -> bool:
    """
    Asks before changing the workspace, unless SKIP_USER_INPUT is set.
    Returns whether to go ahead. Declining stops the deploy only when
    GRAFANA_VERSION asked for the change; otherwise the change is skipped
    and the rest of the deploy carries on.
    """
    if os.getenv('SKIP_USER_INPUT'):
        print(
            'Proceeding with the Grafana change since SKIP_USER_INPUT is set.')
        return True

    answer = input(yellow(question))
    if answer.lower().strip() in ['y', 'yes']:
        return True

    if specified_version:
        print(
            red(
                f'GRAFANA_VERSION is set to {specified_version}. Remove it from your civiform_config.sh to deploy without changing Grafana.'
            ))
        exit(1)

    return False


def _turn_on_grafana_alerting(
        workspace_name: str, configuration: dict, next_version: str,
        specified_version: Optional[str]):
    """
    Has Terraform turn Grafana alerting on, keeping the workspace's other
    settings. Amazon Managed Grafana refuses to upgrade to Grafana 12 while
    alerting is off, so the upgrade itself waits for the next deploy.
    """
    print(
        cyan(
            textwrap.dedent(
                f'''
        Grafana {GRAFANA_ALERTING_REQUIRED_VERSION} removed classic dashboard alerts and requires Grafana alerting, which is off for {workspace_name}. This deploy turns it on, which migrates any classic alerts you created by hand: https://docs.aws.amazon.com/grafana/latest/userguide/v10-alerting-use-grafana-alerts.html

        The next deploy upgrades the workspace to Grafana {next_version}.
        ''')))

    if not _confirm_grafana_change(
            'Would you like to turn on Grafana alerting? (y/N): ',
            specified_version):
        print(
            yellow(
                f'Skipping the Grafana change and leaving alerting off for {workspace_name}.'
            ))
        return

    alerting = dict(configuration.get('unifiedAlerting', {}), enabled=True)
    os.environ[GRAFANA_CONFIGURATION_TF_VAR] = json.dumps(
        {
            **configuration, 'unifiedAlerting': alerting
        })


def _grafana_configuration_needing_alerting(
        aws: AwsCli, workspace: dict, next_version: str) -> Optional[dict]:
    """
    Returns the workspace configuration when upgrading to next_version
    requires Grafana alerting and the workspace does not have it on yet.
    Returns None when nothing needs to change. Raises if the configuration
    cannot be read.
    """
    if _parse_version(next_version) < _parse_version(
            GRAFANA_ALERTING_REQUIRED_VERSION):
        return None

    configuration = aws.get_grafana_workspace_configuration(workspace['id'])

    if configuration.get('unifiedAlerting', {}).get('enabled') is True:
        return None

    return configuration
