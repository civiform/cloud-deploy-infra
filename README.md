Code for cloud deployment scripts for Civiform.
Documentation: https://docs.civiform.us/it-manual/sre-playbook/terraform-deploy-system

## Updating Terraform providers

Deployments and `bin/validate` read the committed `.terraform.lock.hcl` in each
Terraform root. To update providers, run `terraform init -backend=false -upgrade`
in each affected root listed in `bin/validate`. Review the selected versions,
signers and checksums, then commit the updated lock files with the configuration
changes. Run `bin/validate` from the repository root to check all configurations.
