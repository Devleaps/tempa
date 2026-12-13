# One customer installation on Azure Container Apps (deploy/customer-template, TEMPA-345), for the Terraform module
# deploy/terraform/azure-container-apps (its terraform.tfvars.example and README explain every variable). Replace
# every <placeholder>. No secret belongs in this file: secrets come as TF_VAR_* from the pipeline's secret store.

subscription_id = "<customer-subscription-id>"
location        = "westeurope"
name            = "tempa<env>"

# The Tempa release: both images, and the tag of the Terraform module the pipeline checks out
# (git ref v0.51.1 of Devleaps/tempa). Renovate bumps it in the customer's change window (renovate.json).
tempa_version = "v0.51.1"
# Images mirrored into the customer's Azure Container Registry (the module's README, "Images"):
# image_registry     = "<acr>.azurecr.io/devleaps"
# container_registry = { login_server = "<acr>.azurecr.io", id = "<acr resource id>" }

host      = "tempa.<customer-domain>"
tenant_id = "<customer-id>"

vnet_address_space = "10.40.0.0/16"
subnets = {
  container_apps    = "10.40.0.0/23"
  private_endpoints = "10.40.2.0/24"
  app_gateway       = "10.40.3.0/24"
}

ingress  = "front_door"
waf_mode = "Prevention"

entra = { create = true }

api_env = {
  # The installation's operators (Devleaps under Operate), signed in through the customer's directory.
  TEMPA_OPERATORS = "[\"<operator>@devleaps.nl\"]"
}

# Opt-in status report to Devleaps (docs/operations.md "Status report"), only under an Operate contract. The URL
# and the token go together, or tempa-api does not start; the token is a secret: TF_VAR_status_report_token from
# the pipeline's secret store (the module keeps it in Key Vault), never here. Remove the URL to switch it off.
status_report_url = "https://tempa.devleaps.nl/v1/fleet/status-reports"

postgres = {
  sku_name              = "GP_Standard_D2ds_v5"
  storage_mb            = 65536
  backup_retention_days = 14
  high_availability     = false
}

telemetry_store = "postgres"
azure_monitor   = true

key_vault_allowed_ips = ["<pipeline egress ip>/32"]

tags = {
  customer    = "<customer-id>"
  environment = "<env>"
  operated-by = "devleaps"
}
