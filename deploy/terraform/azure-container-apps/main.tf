provider "azurerm" {
  subscription_id = var.subscription_id
  features {
    key_vault {
      purge_soft_delete_on_destroy = false
    }
    resource_group {
      prevent_deletion_if_contains_resources = true
    }
  }
}

provider "azuread" {}

data "azurerm_client_config" "current" {}

locals {
  create_rg  = var.resource_group_name == ""
  rg_name    = local.create_rg ? azurerm_resource_group.this[0].name : data.azurerm_resource_group.existing[0].name
  public_url = "https://${var.host}"
  tags       = merge({ app = "tempa", "managed-by" = "terraform" }, var.tags)

  front_door  = var.ingress == "front_door"
  app_gateway = var.ingress == "application_gateway"

  # tempa-api's machine paths; tempa-web gets everything else, /.well-known/security.txt included.
  api_paths = ["/v1/*", "/.well-known/*", "/device", "/device/*", "/mcp", "/mcp/*", "/healthz", "/readyz"]
}

resource "azurerm_resource_group" "this" {
  count    = local.create_rg ? 1 : 0
  name     = "${var.name}-rg"
  location = var.location
  tags     = local.tags
}

data "azurerm_resource_group" "existing" {
  count = local.create_rg ? 0 : 1
  name  = var.resource_group_name
}

resource "azurerm_log_analytics_workspace" "this" {
  name                = "${var.name}-logs"
  location            = var.location
  resource_group_name = local.rg_name
  sku                 = "PerGB2018"
  retention_in_days   = var.log_retention_days
  tags                = local.tags
}

# The apps' identity: reads the Key Vault secrets the apps reference, nothing else.
resource "azurerm_user_assigned_identity" "apps" {
  name                = "${var.name}-apps"
  location            = var.location
  resource_group_name = local.rg_name
  tags                = local.tags
}
