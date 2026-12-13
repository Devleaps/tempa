# Key Vault: every secret the apps use, read through Key Vault references with the apps' managed identity. Reached
# from the apps over its private endpoint; from the public internet only from key_vault_allowed_ips (where
# Terraform runs, since it writes the secrets).
#
# Terraform generates the installation's secrets (as `tempa-admin init-secrets` would), so they are in the state
# too: keep the state in a protected backend (an Azure Storage container with RBAC, no public access). Never
# regenerate them for a running installation: a new KEK makes every stored tenant secret unreadable
# (docs/operations.md "Key rotation").

resource "azurerm_key_vault" "this" {
  name                          = "${var.name}-kv-${random_string.suffix.result}"
  location                      = var.location
  resource_group_name           = local.rg_name
  tenant_id                     = data.azurerm_client_config.current.tenant_id
  sku_name                      = "standard"
  rbac_authorization_enabled    = true
  purge_protection_enabled      = true
  soft_delete_retention_days    = 90
  public_network_access_enabled = length(var.key_vault_allowed_ips) > 0
  tags                          = local.tags

  # The KEK lives here: losing it makes every stored tenant secret unreadable.
  lifecycle {
    prevent_destroy = true
  }

  network_acls {
    default_action = "Deny"
    bypass         = "AzureServices"
    ip_rules       = var.key_vault_allowed_ips
  }
}

resource "random_string" "suffix" {
  length  = 5
  upper   = false
  special = false
}

resource "azurerm_private_endpoint" "key_vault" {
  name                = "${var.name}-kv-pe"
  location            = var.location
  resource_group_name = local.rg_name
  subnet_id           = azurerm_subnet.private_endpoints.id
  tags                = local.tags

  private_service_connection {
    name                           = "key-vault"
    private_connection_resource_id = azurerm_key_vault.this.id
    subresource_names              = ["vault"]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "key-vault"
    private_dns_zone_ids = [azurerm_private_dns_zone.key_vault.id]
  }
}

# Whoever runs Terraform writes the secrets; the apps only read them.
resource "azurerm_role_assignment" "deployer_secrets" {
  scope                = azurerm_key_vault.this.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "azurerm_role_assignment" "apps_secrets" {
  scope                = azurerm_key_vault.this.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.apps.principal_id
}

# Pulls from your Azure Container Registry with the same identity (var.container_registry).
resource "azurerm_role_assignment" "apps_pull" {
  count                = var.container_registry == null ? 0 : 1
  scope                = var.container_registry.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.apps.principal_id
}

# --- The installation's secrets (docs/operations.md "Secrets") ------------------------------------------------

resource "random_password" "token_secret" {
  length  = 64
  special = false
}

resource "random_password" "telemetry_token_secret" {
  length  = 64
  special = false
}

resource "random_password" "telemetry_pseudonym_secret" {
  length  = 64
  special = false
}

resource "random_password" "collector_token" {
  length  = 64
  special = false
}

resource "random_password" "web_session_secret" {
  length  = 64
  special = false
}

# The Ed25519 seed that signs profiles (32 bytes, base64url) and the KEK of the tenant secret store (32 bytes,
# base64).
resource "random_bytes" "signing_seed" {
  length = 32
}

resource "random_bytes" "kek" {
  length = 32
}

# Letters and digits only: they go into database URLs unescaped.
resource "random_password" "postgres_admin" {
  length  = 40
  special = false
}

resource "random_password" "postgres_app" {
  length  = 40
  special = false
}

locals {
  signing_key_id = "tempa-${formatdate("YYYY-MM", time_static.created.rfc3339)}"
  signing_seed   = trimsuffix(replace(replace(random_bytes.signing_seed.base64, "+", "-"), "/", "_"), "=")
  pg_host        = azurerm_postgresql_flexible_server.this.fqdn
  # The server's certificate checked against the image's CA bundle (Debian's ca-certificates), host name included.
  pg_query = "sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt"

  secrets = merge(
    {
      "token-secret"               = random_password.token_secret.result
      "signing-key-id"             = local.signing_key_id
      "signing-private-key"        = local.signing_seed
      "telemetry-token-secret"     = random_password.telemetry_token_secret.result
      "telemetry-pseudonym-secret" = random_password.telemetry_pseudonym_secret.result
      "otel-collector-token"       = random_password.collector_token.result
      "web-session-secret"         = random_password.web_session_secret.result
      "secrets-kek"                = random_bytes.kek.base64
      "db-owner-password"          = random_password.postgres_admin.result
      "db-app-password"            = random_password.postgres_app.result
      # The migrations run as the server's administrator, the schema owner; tempa-api as tempa_app, rows only.
      "db-owner-url" = "postgresql+psycopg://tempa_owner:${random_password.postgres_admin.result}@${local.pg_host}:5432/tempa?${local.pg_query}"
      "database-url" = "postgresql+psycopg://tempa_app:${random_password.postgres_app.result}@${local.pg_host}:5432/tempa?${local.pg_query}"
    },
    local.entra_enabled ? { "entra-client-secret" = local.entra_client_secret } : {},
    local.oidc_enabled ? { "oidc-client-secret" = var.oidc_client_secret } : {},
    local.smtp_auth ? { "smtp-password" = var.smtp_password } : {},
    var.azure_monitor ? { "appinsights-connection-string" = azurerm_application_insights.this[0].connection_string } : {},
    local.status_report ? { "status-report-token" = var.status_report_token } : {},
  )

  # The names alone, decided by settings that are not secret, so for_each never depends on a secret's value.
  secret_names = concat(
    ["token-secret", "signing-key-id", "signing-private-key", "telemetry-token-secret", "telemetry-pseudonym-secret",
    "otel-collector-token", "web-session-secret", "secrets-kek", "db-owner-password", "db-app-password", "db-owner-url", "database-url"],
    local.entra_enabled ? ["entra-client-secret"] : [],
    local.oidc_enabled ? ["oidc-client-secret"] : [],
    local.smtp_auth ? ["smtp-password"] : [],
    var.azure_monitor ? ["appinsights-connection-string"] : [],
    local.status_report ? ["status-report-token"] : [],
  )
  status_report = var.status_report_url != ""
  oidc_enabled  = var.oidc.issuer != ""
  smtp_auth     = var.smtp.host != "" && var.smtp.username != ""
  # Whether there is a licence is no secret (the licence itself is), and count may not depend on a secret.
  licence = nonsensitive(var.licence != "")
}

resource "time_static" "created" {}

resource "azurerm_key_vault_secret" "this" {
  for_each     = toset(local.secret_names)
  name         = each.key
  value        = local.secrets[each.key]
  key_vault_id = azurerm_key_vault.this.id
  content_type = "tempa"
  tags         = local.tags

  depends_on = [azurerm_role_assignment.deployer_secrets]

  # Rotating is a person's decision (docs/operations.md "Key rotation"), never a side effect of a plan.
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [value]
  }
}

# The enterprise licence (docs/licence.md). Unlike the secrets above it comes from you, so a renewed `licence` is a
# new version of this secret in the next plan, and removing it removes the secret.
resource "azurerm_key_vault_secret" "licence" {
  count        = local.licence ? 1 : 0
  name         = "licence"
  value        = trimspace(var.licence)
  key_vault_id = azurerm_key_vault.this.id
  content_type = "tempa-licence"
  tags         = local.tags

  depends_on = [azurerm_role_assignment.deployer_secrets]
}
