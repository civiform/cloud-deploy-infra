#! /usr/bin/env python3

import json
import platform
import re
import subprocess
import sys

from cloud.shared.bin.lib.check import Check
from cloud.shared.bin.lib.print import print

detected_platform = platform.system()
is_linux = detected_platform == 'Linux'
is_mac = detected_platform == 'Darwin'

AZURE_VERSION_REGEXP = re.compile(r'^.*\s(\d+\.\d+\.\d+).*$')

if not is_linux and not is_mac:
    raise RuntimeError("Only Linux and macOS are supported.")


class PythonVersionCheck(Check):
    MIN_VERSION = "3.9"

    remedy = f"""
        Python must be at version {MIN_VERSION} or above.
        https://www.python.org/downloads/
    """

    def name(self):
        return "Python version"

    def is_ok(self):
        current_version = f"{sys.version_info.major}.{sys.version_info.minor}"
        return self.version_at_least(self.MIN_VERSION, current_version)


class DockerCheck(Check):
    remedy = "Need to install Docker CLI: https://docs.docker.com/engine/install/"

    def name(self):
        return "Docker CLI"

    def is_ok(self):
        return self._check_command_succeeds(["docker", "--version"])


class TerraformCheck(Check):
    MIN_VERSION = "1.16.7"
    MAX_EXCLUSIVE = "1.18.0"
    remedy = f"""
        Install a stable Terraform CLI release >= {MIN_VERSION} and < {MAX_EXCLUSIVE}.
        https://developer.hashicorp.com/terraform/install
    """

    def name(self):
        return "Terraform CLI"

    def is_ok(self):
        try:
            output = subprocess.check_output(
                ["terraform", "version", "-json"], stderr=subprocess.DEVNULL)
            version = json.loads(output)["terraform_version"]
        except (OSError, subprocess.CalledProcessError, ValueError, KeyError,
                TypeError):
            return False

        if not isinstance(version, str):
            return False
        # Terraform range constraints exclude prereleases and ignore build metadata.
        version = version.split("+", 1)[0]
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            return False
        return (
            self.version_at_least(self.MIN_VERSION, version) and
            not self.version_at_least(self.MAX_EXCLUSIVE, version))


class JavaCheck(Check):

    def name(self):
        return "Java JRE"

    def is_ok(self):
        return self._check_command_succeeds(["java", "-version"])

    def remedy_linux(self):
        return """
            Need to install Java JRE
            https://docs.oracle.com/javase/9/install/installation-jdk-and-jre-linux-platforms.htm#JSJIG-GUID-737A84E4-2EFF-4D38-8E60-3E29D1B884B8
        """

    def remedy_mac(self):
        return """
            Need to install Java JRE
            https://docs.oracle.com/javase/9/install/installation-jdk-and-jre-macos.htm#JSJIG-GUID-2FE451B0-9572-4E38-A1A5-568B77B146DE
        """


class KeytoolCheck(Check):

    def name(self):
        return "Java Keytool"

    def is_ok(self):
        return self._check_command_succeeds(["keytool"])

    def remedy_linux(self):
        return """
            Keytool is usually installed with Java. If this check is failing but the Java JRE check is not, you may need to try reinstalling Java with a newer version.
            https://docs.oracle.com/javase/9/install/installation-jdk-and-jre-linux-platforms.htm#JSJIG-GUID-737A84E4-2EFF-4D38-8E60-3E29D1B884B8
        """

    def remedy_mac(self):
        return """
            Keytool is usually installed with Java. If this check is failing but the Java JRE check is not, you may need to try reinstalling Java with a newer version.
            https://docs.oracle.com/javase/9/install/installation-jdk-and-jre-macos.htm#JSJIG-GUID-2FE451B0-9572-4E38-A1A5-568B77B146DE
        """


class AwsCliCheck(Check):
    remedy = """
        Need to install the AWS CLI tool.
        https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html
    """

    def name(self):
        return "AWS CLI"

    def should_skip(self):
        # AWS SES is used for both Azure and AWS deployments.
        return self._get_cloud_provider() not in ['aws', 'azure']

    def is_ok(self):
        return self._check_command_succeeds(["aws", "--version"])


class AzureCliCheck(Check):
    remedy = """
        Need to install the Azure CLI tool.
        https://docs.microsoft.com/en-us/cli/azure/install-azure-cli
    """

    def name(self):
        return "Azure CLI"

    def should_skip(self):
        return self._get_cloud_provider() != "azure"

    def is_ok(self):
        return self._check_command_succeeds(["az"])


class AzureCliVersionCheck(Check):
    MIN_VERSION = "2.34.1"

    remedy = f"""
        Azure CLI tool must be at version {MIN_VERSION} or above.
        https://docs.microsoft.com/en-us/cli/azure/install-azure-cli
    """

    def name(self):
        return "Azure CLI version"

    def should_skip(self):
        return self._get_cloud_provider() != "azure"

    def is_ok(self):
        azure_version_info = self._get_command_output(
            [
                "/bin/bash",
                "-c",
                "az --version 2> /dev/null",
            ])
        # Search for the azure-cli version. Sample outputs on
        # different systems:
        # azure-cli                         2.36.0
        # azure-cli                         2.34.1 *
        azure_cli_lines = [
            l for l in azure_version_info.split('\n')
            if l.startswith('azure-cli')
        ]
        if len(azure_cli_lines) != 1:
            print(
                'could not find single azure-cli entry in az --version output')
            return False

        cli_version_match = AZURE_VERSION_REGEXP.match(azure_cli_lines[0])
        if not cli_version_match:
            print(
                f'could not determine the azure_cli_version from the az --version output: got "{azure_cli_lines}"'
            )
            return False
        azure_cli_version_string = cli_version_match.groups()[0]
        return self.version_at_least(self.MIN_VERSION, azure_cli_version_string)


class AwsLoginCheck(Check):
    remedy = """
        Need to configure AWS CLI tool. Run `aws configure` and enter credentials
        or for other options visit
        https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-quickstart.html
    """

    def name(self):
        return "AWS login"

    def should_skip(self):
        # AWS SES is used for both Azure and AWS deployments.
        return self._get_cloud_provider() not in ['aws', 'azure']

    def is_ok(self):
        output = self._get_command_output(["aws", "sts", "get-caller-identity"])

        # If AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY are not set, the above
        # command will print nothing to stdout and an error message to stderr.
        # If they are set, a json object with the following keys will be
        # printed to stdout.
        return 'UserId' in output and 'Account' in output and 'Arn' in output


class AzureLoginCheck(Check):
    remedy = """
        Need to authenticate with the Azure CLI tool.
        https://docs.microsoft.com/en-us/cli/azure/authenticate-azure-cli
    """

    def name(self):
        return "Azure login"

    def should_skip(self):
        return self._get_cloud_provider() != "azure"

    def is_ok(self):
        return self._check_command_succeeds(
            ["az", "ad", "signed-in-user", "show"])


def main():
    checks = [
        PythonVersionCheck(),
        DockerCheck(),
        TerraformCheck(),
        JavaCheck(),
        KeytoolCheck(),
        AwsCliCheck(),
        AzureCliCheck(),
        AzureCliVersionCheck(),
        AwsLoginCheck(),
        AzureLoginCheck()
    ]

    problems = []
    for check in checks:
        if check.should_skip():
            continue

        print(check.name().ljust(30, "."), end="")

        if check.is_ok():
            print("OK")
            continue

        print("FAILED")
        problems.append(check)

    if len(problems) == 0:
        print("All checks passed!")
        return 0

    print("\nSome checks failed, please do the fix for each failure:")

    for failed_check in problems:
        print(f"\n{failed_check.name()}")

        if is_linux:
            remedy = failed_check.remedy_linux()
        elif is_mac:
            remedy = failed_check.remedy_mac()
        else:
            raise RuntimeError("Only Linux and macOS are supported.")

        remedy_lines = remedy.splitlines()

        for line in remedy_lines:
            line = line.strip()

            if line == "":
                continue

            print(f"\t{line}")

    return 1


if __name__ == "__main__":
    sys.exit(main())
