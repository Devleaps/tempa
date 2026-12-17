# The way in, with a WAF either way (var.ingress):
#   front_door           Front Door Premium with a managed certificate for var.host, reaching the internal environment
#                        over Private Link (approve the connection once, see the outputs).
#   application_gateway  Application Gateway WAF_v2 in the virtual network, with your certificate from Key Vault.
# tempa-api gets its machine paths (local.api_paths); tempa-web everything else, /.well-known/security.txt included.

# The environment's default domain inside the network, so the gateway (and anything else in the VNet) resolves the
# apps' internal addresses.
resource "azurerm_private_dns_zone" "environment" {
  name                = azurerm_container_app_environment.this.default_domain
  resource_group_name = local.rg_name
  tags                = local.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "environment" {
  name                  = "container-apps"
  resource_group_name   = local.rg_name
  private_dns_zone_name = azurerm_private_dns_zone.environment.name
  virtual_network_id    = azurerm_virtual_network.this.id
  tags                  = local.tags
}

resource "azurerm_private_dns_a_record" "environment" {
  name                = "*"
  zone_name           = azurerm_private_dns_zone.environment.name
  resource_group_name = local.rg_name
  ttl                 = 300
  records             = [azurerm_container_app_environment.this.static_ip_address]
  tags                = local.tags
}

# --- Front Door Premium -----------------------------------------------------------------------------------------

resource "azurerm_cdn_frontdoor_profile" "this" {
  count                    = local.front_door ? 1 : 0
  name                     = "${var.name}-fd"
  resource_group_name      = local.rg_name
  sku_name                 = "Premium_AzureFrontDoor"
  response_timeout_seconds = 120
  tags                     = local.tags
}

resource "azurerm_cdn_frontdoor_endpoint" "this" {
  count                    = local.front_door ? 1 : 0
  name                     = "${var.name}-${random_string.suffix.result}"
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.this[0].id
  tags                     = local.tags
}

resource "azurerm_cdn_frontdoor_custom_domain" "this" {
  count                    = local.front_door ? 1 : 0
  name                     = replace(var.host, ".", "-")
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.this[0].id
  host_name                = var.host

  tls {
    certificate_type = "ManagedCertificate"
  }
}

locals {
  fd_origins = local.front_door ? {
    api = { fqdn = azurerm_container_app.api.ingress[0].fqdn, probe = "/readyz" }
    web = { fqdn = azurerm_container_app.web.ingress[0].fqdn, probe = "/api/health" }
  } : {}
}

resource "azurerm_cdn_frontdoor_origin_group" "this" {
  for_each                 = local.fd_origins
  name                     = each.key
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.this[0].id
  session_affinity_enabled = false

  load_balancing {
    sample_size                 = 4
    successful_samples_required = 3
  }

  health_probe {
    path                = each.value.probe
    protocol            = "Https"
    request_type        = "GET"
    interval_in_seconds = 60
  }
}

resource "azurerm_cdn_frontdoor_origin" "this" {
  for_each                       = local.fd_origins
  name                           = each.key
  cdn_frontdoor_origin_group_id  = azurerm_cdn_frontdoor_origin_group.this[each.key].id
  enabled                        = true
  host_name                      = each.value.fqdn
  origin_host_header             = each.value.fqdn
  certificate_name_check_enabled = true
  http_port                      = 80
  https_port                     = 443
  priority                       = 1
  weight                         = 1000

  # The environment has no public address: Front Door reaches it over Private Link. The connection waits for an
  # approval on the environment (outputs.private_link_approval).
  private_link {
    location               = var.location
    private_link_target_id = azurerm_container_app_environment.this.id
    target_type            = "managedEnvironments"
    request_message        = "Front Door ${var.name} to Tempa"
  }
}

resource "azurerm_cdn_frontdoor_route" "this" {
  for_each                        = local.fd_origins
  name                            = each.key
  cdn_frontdoor_endpoint_id       = azurerm_cdn_frontdoor_endpoint.this[0].id
  cdn_frontdoor_origin_group_id   = azurerm_cdn_frontdoor_origin_group.this[each.key].id
  cdn_frontdoor_origin_ids        = [azurerm_cdn_frontdoor_origin.this[each.key].id]
  cdn_frontdoor_custom_domain_ids = [azurerm_cdn_frontdoor_custom_domain.this[0].id]
  # Front Door takes the most specific pattern: security.txt (exact) wins over tempa-api's /.well-known/*.
  patterns_to_match      = each.key == "api" ? local.api_paths : ["/*", "/.well-known/security.txt"]
  supported_protocols    = ["Http", "Https"]
  https_redirect_enabled = true
  forwarding_protocol    = "HttpsOnly"
  link_to_default_domain = false
  # No cache block: nothing is cached; every answer is per person.
}

resource "azurerm_cdn_frontdoor_custom_domain_association" "this" {
  count                          = local.front_door ? 1 : 0
  cdn_frontdoor_custom_domain_id = azurerm_cdn_frontdoor_custom_domain.this[0].id
  cdn_frontdoor_route_ids        = [for route in azurerm_cdn_frontdoor_route.this : route.id]
}

resource "azurerm_cdn_frontdoor_firewall_policy" "this" {
  count               = local.front_door ? 1 : 0
  name                = "${var.name}waf"
  resource_group_name = local.rg_name
  sku_name            = "Premium_AzureFrontDoor"
  enabled             = true
  mode                = var.waf_mode
  tags                = local.tags

  managed_rule {
    type    = "Microsoft_DefaultRuleSet"
    version = "2.1"
    action  = "Block"
  }

  managed_rule {
    type    = "Microsoft_BotManagerRuleSet"
    version = "1.1"
    action  = "Block"
  }
}

resource "azurerm_cdn_frontdoor_security_policy" "this" {
  count                    = local.front_door ? 1 : 0
  name                     = "${var.name}-waf"
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.this[0].id

  security_policies {
    firewall {
      cdn_frontdoor_firewall_policy_id = azurerm_cdn_frontdoor_firewall_policy.this[0].id
      association {
        domain {
          cdn_frontdoor_domain_id = azurerm_cdn_frontdoor_custom_domain.this[0].id
        }
        patterns_to_match = ["/*"]
      }
    }
  }
}

resource "azurerm_monitor_diagnostic_setting" "front_door" {
  count                      = local.front_door ? 1 : 0
  name                       = "logs"
  target_resource_id         = azurerm_cdn_frontdoor_profile.this[0].id
  log_analytics_workspace_id = azurerm_log_analytics_workspace.this.id

  enabled_log {
    category = "FrontDoorWebApplicationFirewallLog"
  }
  enabled_log {
    category = "FrontDoorHealthProbeLog"
  }
}

# --- Application Gateway WAF_v2 ---------------------------------------------------------------------------------

resource "azurerm_public_ip" "app_gateway" {
  count               = local.app_gateway ? 1 : 0
  name                = "${var.name}-agw-ip"
  location            = var.location
  resource_group_name = local.rg_name
  allocation_method   = "Static"
  sku                 = "Standard"
  zones               = ["1", "2", "3"]
  tags                = local.tags
}

# The gateway reads its TLS certificate from Key Vault.
resource "azurerm_user_assigned_identity" "app_gateway" {
  count               = local.app_gateway ? 1 : 0
  name                = "${var.name}-agw"
  location            = var.location
  resource_group_name = local.rg_name
  tags                = local.tags
}

resource "azurerm_role_assignment" "app_gateway_secrets" {
  count                = local.app_gateway ? 1 : 0
  scope                = azurerm_key_vault.this.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.app_gateway[0].principal_id
}

resource "azurerm_web_application_firewall_policy" "this" {
  count               = local.app_gateway ? 1 : 0
  name                = "${var.name}-agw-waf"
  location            = var.location
  resource_group_name = local.rg_name
  tags                = local.tags

  policy_settings {
    enabled = true
    mode    = var.waf_mode
    # Bodies are inspected up to 128 KiB and not refused above it: telemetry batches, config uploads and
    # decision trails (up to 8 MiB) are larger, and tempa-api checks and limits them itself.
    request_body_check               = true
    request_body_enforcement         = false
    request_body_inspect_limit_in_kb = 128
    file_upload_limit_in_mb          = 100
  }

  managed_rules {
    managed_rule_set {
      type    = "OWASP"
      version = "3.2"
    }
    managed_rule_set {
      type    = "Microsoft_BotManagerRuleSet"
      version = "1.0"
    }
  }
}

locals {
  agw_backends = { api = { fqdn = azurerm_container_app.api.ingress[0].fqdn, probe = "/readyz" }, web = { fqdn = azurerm_container_app.web.ingress[0].fqdn, probe = "/api/health" } }
}

resource "azurerm_application_gateway" "this" {
  count               = local.app_gateway ? 1 : 0
  name                = "${var.name}-agw"
  location            = var.location
  resource_group_name = local.rg_name
  firewall_policy_id  = azurerm_web_application_firewall_policy.this[0].id
  zones               = ["1", "2", "3"]
  tags                = local.tags

  sku {
    name = "WAF_v2"
    tier = "WAF_v2"
  }

  autoscale_configuration {
    min_capacity = 1
    max_capacity = 3
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app_gateway[0].id]
  }

  gateway_ip_configuration {
    name      = "gateway"
    subnet_id = azurerm_subnet.app_gateway[0].id
  }

  frontend_ip_configuration {
    name                 = "public"
    public_ip_address_id = azurerm_public_ip.app_gateway[0].id
  }

  frontend_port {
    name = "https"
    port = 443
  }

  frontend_port {
    name = "http"
    port = 80
  }

  ssl_certificate {
    name                = "tempa"
    key_vault_secret_id = var.app_gateway_certificate_secret_id
  }

  ssl_policy {
    policy_type = "Predefined"
    policy_name = "AppGwSslPolicy20220101"
  }

  dynamic "backend_address_pool" {
    for_each = local.agw_backends
    content {
      name  = backend_address_pool.key
      fqdns = [backend_address_pool.value.fqdn]
    }
  }

  dynamic "probe" {
    for_each = local.agw_backends
    content {
      name                                      = probe.key
      protocol                                  = "Https"
      path                                      = probe.value.probe
      interval                                  = 30
      timeout                                   = 10
      unhealthy_threshold                       = 3
      pick_host_name_from_backend_http_settings = true
      match {
        status_code = ["200-399"]
      }
    }
  }

  dynamic "backend_http_settings" {
    for_each = local.agw_backends
    content {
      name                                = backend_http_settings.key
      port                                = 443
      protocol                            = "Https"
      cookie_based_affinity               = "Disabled"
      request_timeout                     = 120
      pick_host_name_from_backend_address = true
      probe_name                          = backend_http_settings.key
    }
  }

  http_listener {
    name                           = "https"
    frontend_ip_configuration_name = "public"
    frontend_port_name             = "https"
    protocol                       = "Https"
    ssl_certificate_name           = "tempa"
    host_name                      = var.host
  }

  http_listener {
    name                           = "http"
    frontend_ip_configuration_name = "public"
    frontend_port_name             = "http"
    protocol                       = "Http"
    host_name                      = var.host
  }

  redirect_configuration {
    name                 = "to-https"
    redirect_type        = "Permanent"
    target_listener_name = "https"
    include_path         = true
    include_query_string = true
  }

  url_path_map {
    name                               = "tempa"
    default_backend_address_pool_name  = "web"
    default_backend_http_settings_name = "web"

    path_rule {
      name                       = "security-txt"
      paths                      = ["/.well-known/security.txt"]
      backend_address_pool_name  = "web"
      backend_http_settings_name = "web"
    }

    path_rule {
      name                       = "api"
      paths                      = local.api_paths
      backend_address_pool_name  = "api"
      backend_http_settings_name = "api"
    }
  }

  request_routing_rule {
    name               = "https"
    priority           = 100
    rule_type          = "PathBasedRouting"
    http_listener_name = "https"
    url_path_map_name  = "tempa"
  }

  request_routing_rule {
    name                        = "http"
    priority                    = 200
    rule_type                   = "Basic"
    http_listener_name          = "http"
    redirect_configuration_name = "to-https"
  }

  depends_on = [azurerm_role_assignment.app_gateway_secrets, azurerm_private_dns_a_record.environment]
}

resource "azurerm_monitor_diagnostic_setting" "app_gateway" {
  count                      = local.app_gateway ? 1 : 0
  name                       = "logs"
  target_resource_id         = azurerm_application_gateway.this[0].id
  log_analytics_workspace_id = azurerm_log_analytics_workspace.this.id

  enabled_log {
    category = "ApplicationGatewayFirewallLog"
  }
  enabled_log {
    category = "ApplicationGatewayAccessLog"
  }
}
