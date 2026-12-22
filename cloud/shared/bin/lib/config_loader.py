import importlib
import inspect
import io
import os
import requests
import re
import ssl
import typing
import urllib.error
import urllib.request
from typing import List
from typing import Optional
from typing import Set

from cloud.shared.bin.lib.color import red, yellow
from cloud.shared.bin.lib.config_parser import ConfigParser
from cloud.shared.bin.lib.print import print
from cloud.shared.bin.lib.write_tfvars import TfVarWriter
from cloud.shared.bin.lib.variable_definition_loader import \
    load_variables_definitions

CIVIFORM_SERVER_VARIABLES_KEY = "civiform_server_environment_variables"

# Config keys the deploy tooling reads directly. They are neither infra
# variables nor server settings.
KEYS_READ_BY_DEPLOY_TOOLING = frozenset(
    [
        # Read by civiform-deploy's bin/lib/checkout.sh.
        "CIVIFORM_CLOUD_DEPLOYMENT_VERSION",
        "ALLOW_ADMIN_WRITEABLE",
        # Read by cloud/aws/bin/deploy.py and the deploy test workflows.
        "SKIP_USER_INPUT",
        # Read by civiform-deploy's bin/deploy, bin/setup, bin/run and
        # bin/doctor.
        "USE_DOCKER",
        # Read by civiform-staging-deploy's bin/lib/config.sh.
        "ACCOUNT_ID",
        # Read by bin/lib/checkout.sh in civiform-deploy and
        # civiform-staging-deploy.
        "CLOUD_DEPLOY_INFRA_REMOTE",
    ])


class ConfigLoader:
    """Handles validating and getting data from the configuration/variable
    files.
    
    Call load_config to get the variable definitions and corresponding env
    variables. Will return if the config is valid and the validation errors.
    
    Provides getters to return values from the config.
    """

    def __init__(self):
        self._config_fields = {}
        """Configuration fields passed to this deployment via civiform_config.sh file. 
        Each field may or may not be a known configuration option.
        """

        self._civiform_server_env_var_docs = {}
        """Environment variable configuration options that the CiviForm server
        reads from, as documented in
        https://github.com/civiform/civiform/blob/main/server/conf/env-var-docs.json.
        """

        self._infra_variable_definitions = {}
        """Additional configuration options declared by the cloud deploy system in the
        variable definition files:

        - https://github.com/civiform/cloud-deploy-infra/blob/main/cloud/shared/variable_definitions.json
        - https://github.com/civiform/cloud-deploy-infra/blob/main/cloud/aws/templates/aws_oidc/variable_definitions.json
        - https://github.com/civiform/cloud-deploy-infra/blob/main/cloud/azure/templates/azure_saml_ses/variable_definitions.json
        
        TODO(https://github.com/civiform/civiform/issues/4293): Currently this also includes
        the env variables that are defined in env-var-docs and passed to the server.
        Remove them when other required changes are completed.
        """

    class VersionNotFoundError(Exception):
        pass

    def load_config(self, config_file: str):
        self._config_fields = self._load_config_fields(config_file)
        self._infra_variable_definitions = self._load_infra_variables()
        self._civiform_server_env_var_docs = self._load_civiform_server_env_vars(
        )
        self._warn_unknown_config_keys(
            self._load_all_infra_variable_names(),
            os.environ.get('TF_VAR_image_tag', ''))

        return self.validate_config()

    def _load_config_fields(self, config_file: str):
        """Returns a map containing key value pairs from all entries in the config file.
        """
        config_parser = ConfigParser()
        config_fields = config_parser.parse_config(config_file)

        if config_fields.get(
                "ALLOW_ADMIN_WRITEABLE") and not os.getenv('SKIP_USER_INPUT'):
            msg = inspect.cleandoc(
                yellow(
                    '''
                ###########################################################################
                                                WARNING                                                       
                ###########################################################################
                ALLOW_ADMIN_WRITEABLE is set to true in your deploy config. This should only 
                be set to true if this is the first time you are deploying and you want the custom
                values for ADMIN_WRITEABLE to be applied. If this is not the case, 
                please remove ALLOW_ADMIN_WRITEABLE and any ADMIN_WRITEABLE variables from 
                your deploy config and update ADMIN_WRITEABLE variables via the admin settings
                panel.

                Would you like to continue with the deploy? [y/N] > 
                '''))
            answer = input(msg)
            if answer.lower().strip() not in ['y', 'yes']:
                exit(1)

        self._export_env_variables(config_fields)
        return config_fields

    def add_config_value(self, key: str, value: str):
        self._config_fields[key] = value
        os.environ[key] = value
        self.write_tfvars_file()

    # TODO(https://github.com/civiform/civiform/issues/4293): remove this when
    # the local deploy system does not read values from env variables anymore.
    # Currently some env variables are read from local deploy code (legacy
    # because the system used to be written in bash)
    def _export_env_variables(self, config: dict):
        """Accepts a map of env variable names and values and exports them as
        environment variables.
        """
        for key, value in config.items():
            os.environ[key] = value

    def _load_infra_variables(self) -> dict:
        """Returns variable definitions in the shared and cloud-specific
        variable_definitions.json files.
        """
        shared_vars = load_variables_definitions(
            os.path.join(
                os.getcwd(), "cloud", "shared", "variable_definitions.json"))
        template_vars = load_variables_definitions(
            os.path.join(self.get_template_dir(), "variable_definitions.json"))
        return {**shared_vars, **template_vars}

    def _load_civiform_server_env_vars(self) -> dict:
        """Returns environment variables in
        https://github.com/civiform/civiform/tree/main/server/conf/env-var-docs.json.
        _load_config_fields() MUST be called before calling this function.
        """

        try:
            env_var_docs_parser = importlib.import_module("env_var_docs.parser")
        except ModuleNotFoundError:
            print(
                "env_var_docs package not installed, disabling dynamic civiform server environment variable forwarding"
            )
            return {}

        # Download the env-var-docs.json if there is a version that corresponds to the
        # civiform version of this deployment.
        env_var_docs = self._download_env_var_docs(
            os.environ['TF_VAR_image_tag'])
        if env_var_docs is None:
            return {}

        out = {}

        def record_var(node):
            if isinstance(node.details, env_var_docs_parser.Variable):
                out[node.name] = node.details

        errors = env_var_docs_parser.visit(env_var_docs, record_var)
        if len(errors) != 0:
            # Should never happen because we ensure env-var-docs.json file
            # is valid before allowing changes to be committed.
            raise RuntimeError(
                f"the downloaded env-var-docs file is not valid: {errors}")
        return out

    def _download_env_var_docs(self, civiform_version: str):
        """ 
        Downloads the env-var-docs.json from the civiform git repository if there is a version that corresponds to the
        civiform version of this deployment. The env-var-docs.json defines all server variables. 
        """
        try:
            commit_sha = self._get_commit_sha_for_tag(civiform_version)
        except:
            return None
        url = f"https://raw.githubusercontent.com/civiform/civiform/{commit_sha}/server/conf/env-var-docs.json"

        try:
            with urllib.request.urlopen(url) as f:
                env_var_docs_bytes = f.read()
        except urllib.error.URLError as e:
            exit(f"Could not download {url}: {e}")
        env_var_docs_text = env_var_docs_bytes.decode("utf-8")
        env_var_docs = io.StringIO(env_var_docs_text)
        print("Downloaded env-var-docs.json")
        return env_var_docs

    def _load_all_infra_variable_names(self) -> Set[str]:
        """Returns the names defined for any template, not only the one being
        deployed, so a config shared between clouds doesn't warn.
        """
        definition_files = [
            os.path.join("cloud", "shared", "variable_definitions.json"),
            os.path.join(
                "cloud", "aws", "templates", "aws_oidc",
                "variable_definitions.json"),
            os.path.join(
                "cloud", "azure", "templates", "azure_saml_ses",
                "variable_definitions.json"),
        ]
        names = set()
        for definition_file in definition_files:
            names.update(
                load_variables_definitions(
                    os.path.join(os.getcwd(), definition_file)))
        return names

    def _warn_unknown_config_keys(
            self, infra_variable_names: Set[str], civiform_version: str):
        """Prints a warning for each config key that is neither an infra
        variable, a server setting for civiform_version, nor an allowlisted key.
        Never blocks the deploy.
        """
        if not self._civiform_server_env_var_docs:
            print(
                "Skipping the check for unknown config keys because the server settings could not be loaded."
            )
            return

        for key in self._config_fields:
            if (key in infra_variable_names or
                    key in self._civiform_server_env_var_docs or
                    key in KEYS_READ_BY_DEPLOY_TOOLING):
                continue
            print(
                yellow(
                    f"Warning: '{key}' in your config is not a known infra variable or server setting for {civiform_version}. It may have been removed or misspelled."
                ))

    def validate_config(self):
        errors = []
        errors.extend(
            self._validate_infra_variables(
                self._infra_variable_definitions, self._config_fields))
        errors.extend(
            self._validate_civiform_server_env_vars(
                self._civiform_server_env_var_docs, self._config_fields))
        errors.extend(
            self._validate_cloudflare_dns_variables(self._config_fields))
        return errors

    def _validate_cloudflare_dns_variables(self,
                                           config_fields: dict) -> List[str]:
        validation_errors = []
        if config_fields.get("ENABLE_CLOUDFLARE_DNS") == "true":
            if config_fields.get("CIVIFORM_CLOUD_PROVIDER") != "aws":
                validation_errors.append(
                    red(
                        "Cloudflare DNS management is currently only supported for AWS. "
                        f"CIVIFORM_CLOUD_PROVIDER must be 'aws', but got '{config_fields.get('CIVIFORM_CLOUD_PROVIDER')}'."
                    ))

            if not config_fields.get("CLOUDFLARE_RECORD_NAME"):
                validation_errors.append(
                    red(
                        "'CLOUDFLARE_RECORD_NAME' is required when ENABLE_CLOUDFLARE_DNS is set to true. "
                        "Please specify the DNS record name to create."))

            if not config_fields.get("CLOUDFLARE_ZONE_ID"):
                validation_errors.append(
                    red(
                        "'CLOUDFLARE_ZONE_ID' is required when ENABLE_CLOUDFLARE_DNS is set to true."
                    ))
        return validation_errors

    def _validate_infra_variables(
            self, infra_variable_definitions: dict,
            config_fields: dict) -> List[str]:
        """
        Returns any validation errors for fields in config_fields that have
        definitions in infra_variable_definitions.
        """
        validation_errors = []

        for name, definition in infra_variable_definitions.items():
            config_value = config_fields.get(name)

            if config_value is None:
                is_required = definition.get("required", False)
                if is_required:
                    validation_errors.append(
                        f"'{name}' is required but not set")
                continue

            if definition.get("type") == "enum":
                enum_values = definition.get("values")
                if config_value not in enum_values:
                    validation_errors.append(
                        f"'{name}': '{config_value}' is not a valid enum value. Valid values are {enum_values}"
                    )
                    continue

            value_regex = definition.get("value_regex", None)
            if value_regex:
                # TODO(#2887): If we validate variable definitions prior to
                # trying to validate an actual configuration, we can assume that
                # this will always be set if value_regex is provided.
                # There is currently a presumbit check (validate_variable_definitions)
                # but no code that does the check at runtime to catch isses
                # during development.
                validation_error_message = definition.get(
                    "value_regex_error_message", None)
                if not validation_error_message:
                    raise ValueError(
                        f"'{name}': no value_regex_error_message configured")
                if not re.compile(value_regex).fullmatch(config_value):
                    validation_errors.append(
                        f"'{name}': '{config_value}' not valid: {validation_error_message}"
                    )

        return validation_errors

    def _get_commit_sha_for_tag(self, tag: str) -> Optional[str]:
        """Get the commit SHA for the release specified in the tag.
        
          The tag can be a release version number such as "v1.24.0", a specific docker snapshot 
          tag such as "SNAPSHOT-920bc49-1685642238" or "DEV-920bc49-some-branch-name "(where
          the middle secion is the shortened sha for the commit the docker image was built
          from), or the string "latest".

          We are calling the GitHub API with unauthenticated requests, which are rate-limited.
          The rate limit allows for up to 60 requests per hour associated with the originating 
          IP address.
        """
        tag = tag.strip()
        print(f"Resolving commit sha for tag {tag}.")

        try:
            if "SNAPSHOT" in tag or "DEV" in tag:
                short_sha = tag.split("-")[1]
                return self._fetch_json_val(
                    f"https://api.github.com/repos/civiform/civiform/commits/{short_sha}",
                    "sha")
            else:
                tag_url = self._fetch_json_val(
                    f"https://api.github.com/repos/civiform/civiform/git/refs/tags/{tag}",
                    "object", "url")
                return self._fetch_json_val(tag_url, "object", "sha")
        except self.VersionNotFoundError as e:
            print(e)
            return None

    def _fetch_json_val(self, url, field_one, field_two=None) -> Optional[str]:
        print(f"Fetching json from url {url}.")
        response = requests.get(url)

        if response.status_code == 200:
            return self._apply_json_fields(
                response.json(), field_one, field_two)
        else:
            raise self.VersionNotFoundError(
                f"Error: could not resolve json at {url}. {response.status_code} - {response.json()['message']}"
            )

    def _apply_json_fields(self, json, field_one, field_two) -> Optional[str]:
        error_string = f"Error parsing json with fields [{field_one}]"

        try:
            if (field_two is not None):
                error_string += f"[{field_two}]"
                return json[field_one][field_two]
            else:
                return json[field_one]
        except:
            print(f"{error_string}. json: {json}")
            return None

    def _validate_civiform_server_env_vars(
            self, env_var_docs: dict, config_fields: dict) -> List[str]:
        """
        Returns any validation errors for fields in config_fields that have
        definitions in env_var_docs.
        """
        validation_errors = []

        for name, variable in env_var_docs.items():
            is_admin_writeable = variable.mode.name == "ADMIN_WRITEABLE"

            config_value = config_fields.get(name)
            if config_value is None:
                # Vars that are admin writeable are set via the admin settings panel
                # and are not required in the config
                if variable.required and not is_admin_writeable:
                    validation_errors.append(
                        red(f"'{name}' is required but not set"))
                continue

            # Throw an error if an admin writeable var is set in the deploy config
            disallow_admin_writeable = is_admin_writeable and not config_fields.get(
                "ALLOW_ADMIN_WRITEABLE")
            if config_value is not None and disallow_admin_writeable:
                validation_errors.append(
                    red(
                        f"'{name}' is editable via the admin settings panel and should not be set in the deploy config. Please remove it from your config file and try again. Set ALLOW_ADMIN_WRITEABLE=true in your config file to ignore this warning (use with caution)."
                    ))

            # Variable types are 'string', 'int', 'bool', or 'index-list'.
            # Validation for 'index-list' is not implemented at this time because
            # 'index-list' does not yet support subtyping.
            if variable.type == "string":
                if variable.values is not None:
                    if config_value not in variable.values:
                        validation_errors.append(
                            red(
                                f"'{name}': '{config_value}' is not a valid value. Valid values are {variable.values}"
                            ))
                        continue

                if variable.regex is not None:
                    if re.match(variable.regex, config_value) == None:
                        validation_errors.append(
                            red(
                                f"'{name}': '{config_value}' does not match validation regular expression '{variable.regex}'"
                            ))
                        continue

            if variable.type == "int":
                try:
                    int(config_value)
                except ValueError as e:
                    validation_errors.append(
                        red(f"'{name}' is required to be an integer: {e}"))
                    continue

            if variable.type == "bool":
                if config_value not in ["true", "false"]:
                    validation_errors.append(
                        red(
                            f"'{name}' is required to be either 'true' or 'false', got '{config_value}'"
                        ))
                    continue

        return validation_errors

    def get_terraform_variables(self):
        return self._get_terraform_variables(
            self._config_fields, self._infra_variable_definitions,
            self._civiform_server_env_var_docs)

    def _get_terraform_variables(
            self, config_fields: dict, infra_variable_definitions: dict,
            civiform_server_env_var_definitions: dict):
        out = {}

        for name, definition in infra_variable_definitions.items():
            if not definition.get("tfvar", False):
                continue

            if name in config_fields:
                out[name] = config_fields[name]

        if civiform_server_env_var_definitions:
            env_vars = {}
            for name, variable in civiform_server_env_var_definitions.items():
                if name in config_fields:
                    if variable.type == "index-list":
                        i = -1
                        for item in config_fields[name].split(","):
                            i += 1
                            env_vars[f"{name}.{i}"] = item.strip()
                    else:
                        env_vars[name] = config_fields[name]

            out[CIVIFORM_SERVER_VARIABLES_KEY] = env_vars

        return out

    @property
    def backend_vars_filename(self):
        return "backend_vars"

    @property
    def tfvars_filename(self):
        return "setup.auto.tfvars"

    @property
    def app_prefix(self):
        return self._config_fields.get("APP_PREFIX")

    @property
    def aws_region(self):
        return self._config_fields.get("AWS_REGION", "us-east-1")

    @property
    def civiform_mode(self):
        return self._config_fields.get("CIVIFORM_MODE")

    def is_test(self):
        return self.civiform_mode == "test"

    @property
    def use_local_backend(self):
        return self._config_fields.get("USE_LOCAL_BACKEND", False)

    @property
    def is_cloudflare_dns_enabled(self):
        return self._config_fields.get("ENABLE_CLOUDFLARE_DNS") == "true"

    @property
    def skip_confirmations(self):
        return os.getenv("SKIP_CONFIRMATIONS", False)

    def get_config_var(self, variable_name):
        return self._config_fields.get(variable_name)

    def get_cloud_provider(self):
        return self._config_fields.get("CIVIFORM_CLOUD_PROVIDER")

    def get_base_url(self):
        return self._config_fields.get("BASE_URL")

    def get_template_dir(self):
        template_dir = self._config_fields.get("TERRAFORM_TEMPLATE_DIR")
        if template_dir is None or not os.path.exists(template_dir):
            exit(f"Could not find template directory {template_dir}")
        return template_dir

    def write_tfvars_file(self):
        terraform_tfvars_path = os.path.join(
            self.get_template_dir(), self.tfvars_filename)
        tf_var_writer = TfVarWriter(terraform_tfvars_path)
        tf_var_writer.write_variables(self.get_terraform_variables())
