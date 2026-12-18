# The Container Apps environment (VNet-integrated, internal: no public address; the front door or the gateway is
# the only way in) and the apps: tempa-api, tempa-web, the collector (internal ingress only), and the migrations,
# both as tempa-api's init container (every new revision migrates before it serves) and as a Job to run by hand.

locals {
  api_image = "${var.image_registry}/${var.image_names.api}:${var.tempa_version}"
  web_image = "${var.image_registry}/${var.image_names.web}:${var.tempa_version}"
  api_name  = "${var.name}-api"
  web_name  = "${var.name}-web"
  otel_name = "${var.name}-otel"
  identity  = azurerm_user_assigned_identity.apps.id
  # A private registry: the apps' identity pulls (AcrPull below); never a password.
  registries = var.container_registry == null ? [] : [var.container_registry.login_server]

  # Secrets each app references from Key Vault, by environment variable. The Key Vault secret (and the app's secret)
  # is the variable's name without TEMPA_, in kebab case: TEMPA_TOKEN_SECRET reads token-secret.
  api_secret_vars = concat(
    ["TEMPA_DATABASE_URL", "TEMPA_TOKEN_SECRET", "TEMPA_SIGNING_KEY_ID", "TEMPA_SIGNING_PRIVATE_KEY",
      "TEMPA_TELEMETRY_TOKEN_SECRET", "TEMPA_TELEMETRY_PSEUDONYM_SECRET", "TEMPA_OTEL_COLLECTOR_TOKEN",
    "TEMPA_SECRETS_KEK"],
    local.entra_enabled ? ["TEMPA_ENTRA_CLIENT_SECRET"] : [],
    local.oidc_enabled ? ["TEMPA_OIDC_CLIENT_SECRET"] : [],
    local.smtp_auth ? ["TEMPA_SMTP_PASSWORD"] : [],
    local.status_report ? ["TEMPA_STATUS_REPORT_TOKEN"] : [],
  )
  api_secret_env = { for v in local.api_secret_vars : v => lower(replace(trimprefix(v, "TEMPA_"), "_", "-")) }
  # The migrations: the owner's URL instead of the app's, and the app role's password to create its login.
  migrate_secret_env = merge(
    local.api_secret_env,
    { for v in ["TEMPA_DB_APP_PASSWORD"] : v => lower(replace(trimprefix(v, "TEMPA_"), "_", "-")) },
    { TEMPA_DATABASE_URL = "db-owner-url" },
  )
  # The enterprise licence: tempa-api's container only (the migrations do not read it).
  licence_secret_env = local.licence ? { TEMPA_LICENCE = "licence" } : {}
  # The Key Vault secret behind each app secret.
  key_vault_secret_ids = merge(
    { for name, secret in azurerm_key_vault_secret.this : name => secret.versionless_id },
    { for secret in azurerm_key_vault_secret.licence : secret.name => secret.versionless_id },
  )
  # tempa-web shares the session secret's and the Entra client secret's Key Vault entries.
  web_secret_env = merge(
    { TEMPA_WEB_SESSION_SECRET = "web-session-secret" },
    local.entra_enabled ? { TEMPA_WEB_ENTRA_CLIENT_SECRET = "entra-client-secret" } : {},
  )

  # The collector forwards to Azure Monitor; telemetry_store = none needs it (a precondition below).
  collector_enabled = var.azure_monitor

  api_env = merge(
    {
      TEMPA_PUBLIC_URL       = local.public_url
      TEMPA_WEB_URL          = local.public_url
      TEMPA_OTEL_ENDPOINT    = "${local.public_url}/v1/otlp"
      TEMPA_PRODUCTION_HOSTS = jsonencode([var.host])
      TEMPA_MODE             = "single"
      TEMPA_TENANT_ID        = var.tenant_id
      TEMPA_CONFIG_REPO      = ""
      TEMPA_CSP_MODE         = "enforce"
      # The client address is two hops from the right: the front door or gateway, then the environment's proxy.
      TEMPA_TRUSTED_PROXY_HOPS = "2"
      FORWARDED_ALLOW_IPS      = "*"
      TEMPA_TELEMETRY_STORE    = var.telemetry_store
      TEMPA_OTEL_COLLECTOR_URL = local.collector_enabled ? "http://${local.otel_name}" : ""
      TEMPA_MAIL_TRANSPORT     = var.smtp.host != "" ? "smtp" : "none"
    },
    local.entra_enabled ? {
      TEMPA_ENTRA_TENANT_ID    = local.entra_tenant_id
      TEMPA_ENTRA_CLIENT_ID    = local.entra_client_id
      TEMPA_ENTRA_AUDIENCES    = jsonencode(["api://${local.entra_client_id}", local.entra_client_id])
      TEMPA_ENTRA_MULTI_TENANT = tostring(var.entra.multi_tenant)
    } : {},
    local.oidc_enabled ? merge(
      {
        TEMPA_OIDC_ISSUER       = var.oidc.issuer
        TEMPA_OIDC_CLIENT_ID    = var.oidc.client_id
        TEMPA_OIDC_DISPLAY_NAME = var.oidc.display_name
      },
      var.oidc.groups_claim != "" ? { TEMPA_OIDC_GROUPS_CLAIM = var.oidc.groups_claim } : {},
    ) : {},
    var.smtp.host != "" ? merge(
      {
        TEMPA_SMTP_HOST     = var.smtp.host
        TEMPA_SMTP_PORT     = tostring(var.smtp.port)
        TEMPA_SMTP_SECURITY = var.smtp.security
        TEMPA_MAIL_FROM     = var.smtp.from != "" ? var.smtp.from : "Tempa <tempa@${var.host}>"
      },
      var.smtp.username != "" ? { TEMPA_SMTP_USERNAME = var.smtp.username } : {},
    ) : {},
    local.status_report ? { TEMPA_STATUS_REPORT_URL = var.status_report_url } : {},
    var.api_env,
  )

  web_env = merge(
    {
      TEMPA_WEB_URL      = local.public_url
      TEMPA_API_URL      = "http://${local.api_name}"
      TEMPA_WEB_CSP_MODE = "enforce"
    },
    local.entra_enabled ? {
      TEMPA_WEB_ENTRA_TENANT_ID    = local.entra_tenant_id
      TEMPA_WEB_ENTRA_CLIENT_ID    = local.entra_client_id
      TEMPA_WEB_ENTRA_SCOPES       = "openid profile email offline_access api://${local.entra_client_id}/access_as_user"
      TEMPA_WEB_ENTRA_MULTI_TENANT = tostring(var.entra.multi_tenant)
    } : {},
    local.oidc_enabled ? { TEMPA_WEB_OIDC_ISSUER = var.oidc.issuer } : {},
    var.web_env,
  )

  # Creates tempa_app's login when it is missing and sets its password, as the owner, before the migrations
  # grant it its rows. Python and psycopg are in the tempa-api image.
  prepare_db      = <<-PY
    import os
    import psycopg
    from psycopg import sql
    url = os.environ["TEMPA_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url, autocommit=True) as conn:
        found = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'tempa_app'").fetchone()
        verb = "ALTER ROLE tempa_app WITH LOGIN PASSWORD {}" if found else "CREATE ROLE tempa_app LOGIN PASSWORD {}"
        conn.execute(sql.SQL(verb).format(sql.Literal(os.environ["TEMPA_DB_APP_PASSWORD"])))
    print("tempa_app login ready")
  PY
  migrate_command = ["sh", "-c", "python -c \"$TEMPA_PREPARE_DB\" && exec tempa-admin migrate"]
  migrate_env = merge(local.api_env, {
    TEMPA_DB_APP_ROLE = "tempa_app"
    TEMPA_PREPARE_DB  = local.prepare_db
  })

  # The collector's configuration: Tempa's forwarding base (deploy/otel-collector/forward.yaml: the token, only what
  # tempa-api stamped, content dropped again) with the Azure Monitor overlay (exporters/azuremonitor.yaml), merged
  # as the collector merges several --config files. Container Apps mounts no files, so it goes in as one variable.
  collector_base    = yamldecode(file("${path.module}/../../otel-collector/forward.yaml"))
  collector_overlay = yamldecode(file("${path.module}/../../otel-collector/exporters/azuremonitor.yaml"))
  collector_config = yamlencode(merge(local.collector_base, {
    exporters = merge(try(local.collector_base.exporters, {}), local.collector_overlay.exporters)
    service = merge(local.collector_base.service, {
      pipelines = merge(try(local.collector_base.service.pipelines, {}), local.collector_overlay.service.pipelines)
    })
  }))
}

resource "azurerm_container_app_environment" "this" {
  name                               = "${var.name}-env"
  location                           = var.location
  resource_group_name                = local.rg_name
  log_analytics_workspace_id         = azurerm_log_analytics_workspace.this.id
  infrastructure_subnet_id           = azurerm_subnet.container_apps.id
  infrastructure_resource_group_name = "${var.name}-env-infra-rg"
  internal_load_balancer_enabled     = true
  tags                               = local.tags

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }

  lifecycle {
    precondition {
      condition     = var.telemetry_store != "none" || var.azure_monitor
      error_message = "telemetry_store = none sends telemetry only to the collector's exporter: set azure_monitor = true."
    }
    precondition {
      # tempa-api refuses to start with only one of the two.
      condition     = local.status_report == nonsensitive(var.status_report_token != "")
      error_message = "status_report_url and status_report_token go together: set both or neither."
    }
    precondition {
      condition     = !local.app_gateway || var.app_gateway_certificate_secret_id != ""
      error_message = "ingress = application_gateway needs app_gateway_certificate_secret_id (the TLS certificate in Key Vault)."
    }
  }
}

# --- tempa-api --------------------------------------------------------------------------------------------------

resource "azurerm_container_app" "api" {
  name                         = local.api_name
  container_app_environment_id = azurerm_container_app_environment.this.id
  resource_group_name          = local.rg_name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.identity]
  }

  dynamic "registry" {
    for_each = local.registries
    content {
      server   = registry.value
      identity = local.identity
    }
  }

  dynamic "secret" {
    for_each = toset(values(merge(local.migrate_secret_env, local.licence_secret_env)))
    content {
      name                = secret.value
      key_vault_secret_id = local.key_vault_secret_ids[secret.value]
      identity            = local.identity
    }
  }

  ingress {
    # Inside the internal environment only: the front door (private link) or the gateway reaches it.
    external_enabled           = true
    target_port                = 8000
    transport                  = "http"
    allow_insecure_connections = true
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = var.api_replicas.min
    max_replicas = var.api_replicas.max

    init_container {
      name    = "migrate"
      image   = local.api_image
      command = local.migrate_command
      cpu     = 0.25
      memory  = "0.5Gi"

      dynamic "env" {
        for_each = local.migrate_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.migrate_secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
    }

    container {
      name   = "api"
      image  = local.api_image
      cpu    = 0.5
      memory = "1Gi"

      dynamic "env" {
        for_each = local.api_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = merge(local.api_secret_env, local.licence_secret_env)
        content {
          name        = env.key
          secret_name = env.value
        }
      }

      readiness_probe {
        transport = "HTTP"
        port      = 8000
        path      = "/readyz"
      }
      liveness_probe {
        transport        = "HTTP"
        port             = 8000
        path             = "/healthz"
        initial_delay    = 20
        interval_seconds = 15
      }

      volume_mounts {
        name = "tmp"
        path = "/tmp"
      }
    }

    volume {
      name         = "tmp"
      storage_type = "EmptyDir"
    }
  }

  depends_on = [
    azurerm_role_assignment.apps_secrets,
    azurerm_role_assignment.apps_pull,
    azurerm_private_endpoint.key_vault,
    azurerm_private_endpoint.postgres,
    azurerm_postgresql_flexible_server_database.tempa,
    azurerm_postgresql_flexible_server_configuration.extensions,
  ]
}

# --- tempa-web --------------------------------------------------------------------------------------------------

resource "azurerm_container_app" "web" {
  name                         = local.web_name
  container_app_environment_id = azurerm_container_app_environment.this.id
  resource_group_name          = local.rg_name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.identity]
  }

  dynamic "registry" {
    for_each = local.registries
    content {
      server   = registry.value
      identity = local.identity
    }
  }

  dynamic "secret" {
    for_each = toset(values(local.web_secret_env))
    content {
      name                = secret.value
      key_vault_secret_id = azurerm_key_vault_secret.this[secret.value].versionless_id
      identity            = local.identity
    }
  }

  ingress {
    external_enabled = true
    target_port      = 3100
    transport        = "http"
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = var.web_replicas.min
    max_replicas = var.web_replicas.max

    container {
      name   = "web"
      image  = local.web_image
      cpu    = 0.5
      memory = "1Gi"

      dynamic "env" {
        for_each = local.web_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.web_secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }

      readiness_probe {
        transport = "HTTP"
        port      = 3100
        path      = "/api/health"
      }
      liveness_probe {
        transport = "TCP"
        port      = 3100
      }

      volume_mounts {
        name = "cache"
        path = "/app/web/.next/cache"
      }
    }

    volume {
      name         = "cache"
      storage_type = "EmptyDir"
    }
  }

  depends_on = [azurerm_role_assignment.apps_secrets, azurerm_role_assignment.apps_pull, azurerm_private_endpoint.key_vault]
}

# --- The collector (Azure Monitor, or telemetry_store = none) -----------------------------------------------

resource "azurerm_application_insights" "this" {
  count               = var.azure_monitor ? 1 : 0
  name                = "${var.name}-appinsights"
  location            = var.location
  resource_group_name = local.rg_name
  workspace_id        = azurerm_log_analytics_workspace.this.id
  application_type    = "other"
  retention_in_days   = var.log_retention_days
  tags                = local.tags
}

resource "azurerm_container_app" "collector" {
  count                        = local.collector_enabled ? 1 : 0
  name                         = local.otel_name
  container_app_environment_id = azurerm_container_app_environment.this.id
  resource_group_name          = local.rg_name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.identity]
  }

  dynamic "registry" {
    for_each = local.registries
    content {
      server   = registry.value
      identity = local.identity
    }
  }

  dynamic "secret" {
    for_each = toset(concat(["otel-collector-token"], var.azure_monitor ? ["appinsights-connection-string"] : []))
    content {
      name                = secret.value
      key_vault_secret_id = azurerm_key_vault_secret.this[secret.value].versionless_id
      identity            = local.identity
    }
  }

  # Internal: only apps in the environment (tempa-api) reach it, and only with the collector token.
  ingress {
    external_enabled           = false
    target_port                = 4318
    transport                  = "http"
    allow_insecure_connections = true
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 1
    max_replicas = 2

    container {
      name   = "otel-collector"
      image  = "otel/opentelemetry-collector-contrib:0.162.0"
      args   = ["--config=env:TEMPA_COLLECTOR_CONFIG"]
      cpu    = 0.25
      memory = "0.5Gi"

      env {
        name  = "TEMPA_COLLECTOR_CONFIG"
        value = local.collector_config
      }
      env {
        name        = "TEMPA_COLLECTOR_TOKEN"
        secret_name = "otel-collector-token"
      }
      dynamic "env" {
        for_each = var.azure_monitor ? [1] : []
        content {
          name        = "APPLICATIONINSIGHTS_CONNECTION_STRING"
          secret_name = "appinsights-connection-string"
        }
      }

      readiness_probe {
        transport = "HTTP"
        port      = 13133
        path      = "/"
      }
      liveness_probe {
        transport = "HTTP"
        port      = 13133
        path      = "/"
      }
    }
  }

  depends_on = [azurerm_role_assignment.apps_secrets, azurerm_role_assignment.apps_pull, azurerm_private_endpoint.key_vault]
}

# --- The migrations as a Job, to run by hand ------------------------------------------------------------------
#   az containerapp job start -n <name>-migrate -g <resource group>
# tempa-api's init container runs the same on every new revision; this Job is for an upgrade you want to run and
# watch first, or after restoring a database.

resource "azurerm_container_app_job" "migrate" {
  name                         = "${var.name}-migrate"
  location                     = var.location
  resource_group_name          = local.rg_name
  container_app_environment_id = azurerm_container_app_environment.this.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 1800
  replica_retry_limit          = 0
  tags                         = local.tags

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [local.identity]
  }

  dynamic "registry" {
    for_each = local.registries
    content {
      server   = registry.value
      identity = local.identity
    }
  }

  dynamic "secret" {
    for_each = toset(values(local.migrate_secret_env))
    content {
      name                = secret.value
      key_vault_secret_id = azurerm_key_vault_secret.this[secret.value].versionless_id
      identity            = local.identity
    }
  }

  template {
    container {
      name    = "migrate"
      image   = local.api_image
      command = local.migrate_command
      cpu     = 0.5
      memory  = "1Gi"

      dynamic "env" {
        for_each = local.migrate_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.migrate_secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
    }
  }

  depends_on = [azurerm_role_assignment.apps_secrets, azurerm_role_assignment.apps_pull, azurerm_private_endpoint.key_vault]
}
