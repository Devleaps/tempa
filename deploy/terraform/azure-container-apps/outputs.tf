output "url" {
  description = "Tempa's public address, once the DNS record below is in place."
  value       = local.public_url
}

output "dns_records" {
  description = "The DNS records to create for var.host."
  value = local.front_door ? {
    cname      = { name = var.host, value = azurerm_cdn_frontdoor_endpoint.this[0].host_name }
    validation = { name = "_dnsauth.${var.host}", type = "TXT", value = azurerm_cdn_frontdoor_custom_domain.this[0].validation_token }
    } : {
    a = { name = var.host, value = azurerm_public_ip.app_gateway[0].ip_address }
  }
}

output "private_link_approval" {
  description = "front_door: Front Door reaches the environment over Private Link; approve its connection once after the first apply (a person, in the portal or with this command)."
  value = local.front_door ? join(" ", [
    "az network private-endpoint-connection list --id ${azurerm_container_app_environment.this.id}",
    "# then: az network private-endpoint-connection approve --id <the pending connection's id> --description 'Front Door'",
  ]) : null
}

output "first_owner" {
  description = "Invite the first platform owner (prints the link when no mail is configured)."
  value       = "az containerapp exec -n ${azurerm_container_app.api.name} -g ${local.rg_name} --container api --command 'tempa-admin bootstrap-owner you@example.com'"
}

output "login" {
  description = "What developers run to log in."
  value       = "tempa login --endpoint ${local.public_url} --default"
}

output "migrate_job" {
  description = "Run the migrations by hand (tempa-api's init container already runs them on every new revision)."
  value       = "az containerapp job start -n ${azurerm_container_app_job.migrate.name} -g ${local.rg_name}"
}

output "key_vault_name" {
  description = "The Key Vault holding every secret of the installation."
  value       = azurerm_key_vault.this.name
}

output "entra_client_id" {
  description = "The Entra app registration's client id (empty without Entra)."
  value       = local.entra_enabled ? local.entra_client_id : ""
}

output "postgres_server" {
  description = "The Postgres server's host name (private endpoint only)."
  value       = azurerm_postgresql_flexible_server.this.fqdn
}

output "log_analytics_workspace_id" {
  description = "Container logs, WAF logs and, with azure_monitor, the telemetry."
  value       = azurerm_log_analytics_workspace.this.id
}
