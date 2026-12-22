terraform {
  required_version = ">= 1.16.7, < 1.18.0"
}

module "setup" {
  source        = "../../../modules/setup"
  app_prefix    = var.app_prefix
  civiform_mode = var.civiform_mode
  aws_region    = var.aws_region
}
