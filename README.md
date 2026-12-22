Code for cloud deployment scripts for Civiform.

Local deployments require a stable Terraform CLI release in the range
`>= 1.16.7, < 1.18.0`. The deployment doctor checks your installed version.
GitHub Actions and the deployment image use 1.16.7.

Documentation: https://docs.civiform.us/it-manual/sre-playbook/terraform-deploy-system

## Updating Terraform providers and modules

Use the same version of each provider and external registry module everywhere
it appears. Update the version pins in the relevant `.tf` files together.
Terraform records provider versions and checksums in each root's
`.terraform.lock.hcl`. External module versions are pinned in the `.tf` files.

For provider updates, run these commands in each affected Terraform root
listed in `bin/validate`, including roots that use a changed shared module.

```sh
terraform init -backend=false -upgrade
terraform providers lock -platform=linux_amd64 -platform=linux_arm64 \
  -platform=darwin_amd64 -platform=darwin_arm64
```

Review the selected versions, signers and checksums. Run `bin/validate` from
the repository root with Terraform 1.10 or later and Python 3. It checks each
configuration and reports conflicting provider or module versions. Commit
the updated lock files with the configuration changes.
