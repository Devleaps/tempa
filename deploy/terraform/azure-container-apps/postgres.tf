# Azure Database for PostgreSQL Flexible Server, reachable only through its private endpoint. Tempa's own
# telemetry store lives here too (telemetry_store = postgres): no ClickHouse needed.
#
# Two logins, as on every Tempa installation (docs/operations.md "Database roles"): the administrator
# `tempa_owner` owns the schema and runs the migrations; `tempa_app` is what tempa-api connects as, with rows only,
# so row-level security applies and the app cannot change the schema. The migrations create tempa_app's login
# when it is missing (apps.tf, the migrate init container and Job).

resource "azurerm_postgresql_flexible_server" "this" {
  name                          = "${var.name}-psql-${random_string.suffix.result}"
  location                      = var.location
  resource_group_name           = local.rg_name
  version                       = var.postgres.version
  sku_name                      = var.postgres.sku_name
  storage_mb                    = var.postgres.storage_mb
  zone                          = var.postgres.zone
  backup_retention_days         = var.postgres.backup_retention_days
  geo_redundant_backup_enabled  = var.postgres.geo_redundant_backup
  public_network_access_enabled = false
  administrator_login           = "tempa_owner"
  administrator_password        = random_password.postgres_admin.result
  tags                          = local.tags

  authentication {
    password_auth_enabled         = true
    active_directory_auth_enabled = false
  }

  dynamic "high_availability" {
    for_each = var.postgres.high_availability ? [1] : []
    content {
      mode = "ZoneRedundant"
    }
  }

  lifecycle {
    prevent_destroy = true
    # Azure may move the server to another zone on a failover.
    ignore_changes = [zone, high_availability[0].standby_availability_zone]
  }
}

resource "azurerm_postgresql_flexible_server_database" "tempa" {
  name      = "tempa"
  server_id = azurerm_postgresql_flexible_server.this.id
  charset   = "UTF8"
  collation = "en_US.utf8"

  lifecycle {
    prevent_destroy = true
  }
}

# The first migration creates the ltree extension; Azure allows only listed extensions.
resource "azurerm_postgresql_flexible_server_configuration" "extensions" {
  name      = "azure.extensions"
  server_id = azurerm_postgresql_flexible_server.this.id
  value     = "LTREE"
}

# TLS only, 1.2 or later.
resource "azurerm_postgresql_flexible_server_configuration" "tls" {
  name      = "ssl_min_protocol_version"
  server_id = azurerm_postgresql_flexible_server.this.id
  value     = "TLSv1.2"
}

resource "azurerm_private_endpoint" "postgres" {
  name                = "${var.name}-psql-pe"
  location            = var.location
  resource_group_name = local.rg_name
  subnet_id           = azurerm_subnet.private_endpoints.id
  tags                = local.tags

  private_service_connection {
    name                           = "postgres"
    private_connection_resource_id = azurerm_postgresql_flexible_server.this.id
    subresource_names              = ["postgresqlServer"]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "postgres"
    private_dns_zone_ids = [azurerm_private_dns_zone.postgres.id]
  }
}

resource "azurerm_monitor_diagnostic_setting" "postgres" {
  name                       = "logs"
  target_resource_id         = azurerm_postgresql_flexible_server.this.id
  log_analytics_workspace_id = azurerm_log_analytics_workspace.this.id

  enabled_log {
    category_group = "audit"
  }
  enabled_metric {
    category = "AllMetrics"
  }
}
