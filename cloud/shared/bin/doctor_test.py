import json
import subprocess
import unittest
from unittest import mock

from cloud.shared.bin.doctor import TerraformCheck


@mock.patch('subprocess.check_output')
class TestTerraformCheck(unittest.TestCase):

    def test_supported_versions(self, command):
        for version in ('1.16.7', '1.16.8', '1.17.0', '1.17.3', '1.17.3+build'):
            with self.subTest(version=version):
                command.return_value = json.dumps(
                    {'terraform_version': version})
                self.assertTrue(TerraformCheck().is_ok())

    def test_unsupported_versions(self, command):
        for version in ('1.14.9', '1.16.6', '1.17.0-rc1', '1.18.0', '2.0.0'):
            with self.subTest(version=version):
                command.return_value = json.dumps(
                    {'terraform_version': version})
                self.assertFalse(TerraformCheck().is_ok())

    def test_missing_or_failed_command(self, command):
        for error in (FileNotFoundError(),
                      subprocess.CalledProcessError(1, 'terraform')):
            with self.subTest(error=error):
                command.side_effect = error
                self.assertFalse(TerraformCheck().is_ok())

    def test_invalid_output(self, command):
        for output in ('not JSON', '{}', '{"terraform_version": null}',
                       '{"terraform_version": "unknown"}'):
            with self.subTest(output=output):
                command.return_value = output
                self.assertFalse(TerraformCheck().is_ok())
