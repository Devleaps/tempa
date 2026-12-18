# --- Where ----------------------------------------------------------------------------------------------------

variable "subscription_id" {
  description = "The Azure subscription to deploy into."
  type        = string
}

variable "location" {
  description = "Azure region, for example westeurope."
  type        = string
  default     = "westeurope"
}

variable "name" {
  description = "Prefix of every resource name (letters and digits, 3 to 12), for example tempaprd."
  type        = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9]{2,11}$", var.name))
    error_message = "name: 3 to 12 lowercase letters and digits, starting with a letter."
  }
}

variable "resource_group_name" {
  description = "An existing resource group to deploy into. Empty: a new one named <name>-rg."
  type        = string
  default     = ""
}

variable "tags" {
  description = "Tags on every resource."
  type        = map(string)
  default     = {}
}

# --- Network --------------------------------------------------------------------------------------------------

variable "vnet_address_space" {
  description = "Address space of the virtual network."
  type        = string
  default     = "10.40.0.0/16"
}

variable "subnets" {
  description = "Subnets: the Container Apps environment (a /23 or larger with workload profiles; /27 is the minimum), private endpoints, and the Application Gateway (only used with ingress = application_gateway)."
  type = object({
    container_apps    = string
    private_endpoints = string
    app_gateway       = string
  })
  default = {
    container_apps    = "10.40.0.0/23"
    private_endpoints = "10.40.2.0/24"
    app_gateway       = "10.40.3.0/24"
  }
}

# --- Tempa ----------------------------------------------------------------------------------------------------

variable "tempa_version" {
  description = "The Tempa release to run, for example v0.47.0. tempa-api and tempa-web always run the same one."
  type        = string
  validation {
    condition     = can(regex("^[A-Za-z0-9._-]+$", var.tempa_version)) && var.tempa_version != "latest"
    error_message = "tempa_version: a release tag such as v0.47.0, never latest."
  }
}

variable "image_registry" {
  description = "Where the images are: <registry>/<image_names.api> and <registry>/<image_names.web>. Pulled anonymously, or from your Azure Container Registry (container_registry), for example myacr.azurecr.io/devleaps."
  type        = string
  default     = "ghcr.io/devleaps"
}

variable "image_names" {
  description = "The api and web image names under image_registry, without the tag. The Community images by default; an Enterprise installation names its edition's images, or the names it mirrored them under."
  type = object({
    api = string
    web = string
  })
  default = {
    api = "tempa-community-api"
    web = "tempa-community-web"
  }
}

variable "container_registry" {
  description = "Your Azure Container Registry with the Tempa images mirrored into it (az acr import, README): the apps pull with their managed identity (AcrPull), no password. login_server: myacr.azurecr.io; id: its resource id. Null: anonymous pulls."
  type = object({
    login_server = string
    id           = string
  })
  default = null
}

variable "host" {
  description = "The public host name, for example tempa.example.com. Point its DNS at the front door endpoint or the gateway's IP (outputs)."
  type        = string
}

variable "tenant_id" {
  description = "Your organisation's id in Tempa (lowercase), for example acme."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9_.-]{0,63}$", var.tenant_id))
    error_message = "tenant_id: lowercase letters, digits, '.', '_' and '-'."
  }
}

variable "api_replicas" {
  description = "Minimum and maximum replicas of tempa-api."
  type        = object({ min = number, max = number })
  default     = { min = 2, max = 4 }
}

variable "web_replicas" {
  description = "Minimum and maximum replicas of tempa-web."
  type        = object({ min = number, max = number })
  default     = { min = 2, max = 4 }
}

variable "api_env" {
  description = "Extra plain settings for tempa-api (TEMPA_*, docs/operations.md). Never secrets."
  type        = map(string)
  default     = {}
}

variable "web_env" {
  description = "Extra plain settings for tempa-web (TEMPA_WEB_*, docs/web.md). Never secrets."
  type        = map(string)
  default     = {}
}

# --- Ingress --------------------------------------------------------------------------------------------------

variable "ingress" {
  description = "What faces the internet, both with a WAF: front_door (Front Door Premium, private link to the environment) or application_gateway (Application Gateway WAF_v2 in the virtual network)."
  type        = string
  default     = "front_door"
  validation {
    condition     = contains(["front_door", "application_gateway"], var.ingress)
    error_message = "ingress: front_door or application_gateway."
  }
}

variable "waf_mode" {
  description = "Prevention blocks what the managed rules flag; Detection only logs it (start there and read the logs if you expect false positives)."
  type        = string
  default     = "Prevention"
  validation {
    condition     = contains(["Prevention", "Detection"], var.waf_mode)
    error_message = "waf_mode: Prevention or Detection."
  }
}

variable "app_gateway_certificate_secret_id" {
  description = "application_gateway only: the Key Vault secret id (versionless) of the TLS certificate for host, a PFX you import into the module's Key Vault or your own."
  type        = string
  default     = ""
}

# --- Login ----------------------------------------------------------------------------------------------------

variable "entra" {
  description = "Microsoft Entra sign-in. create: the module registers the app (needs Application.ReadWrite.OwnedBy or an admin running it); otherwise bring your own client_id and client_secret, with redirect URIs https://<host>/api/auth/callback and https://<host>/device/callback and the scope api://<client_id>/access_as_user (docs/auth.md). Leave client_id empty and create false for no Entra sign-in."
  type = object({
    create          = bool
    client_id       = optional(string, "")
    multi_tenant    = optional(bool, false)
    secret_end_date = optional(string, "")
  })
  default = { create = true }
}

variable "entra_client_secret" {
  description = "The client secret of your own app registration (entra.create = false)."
  type        = string
  default     = ""
  sensitive   = true
}

variable "oidc" {
  description = "Your own OpenID Connect provider (Keycloak, Authentik, Okta), next to or instead of Entra. Empty issuer: off."
  type = object({
    issuer       = string
    client_id    = string
    display_name = optional(string, "Single sign-on")
    groups_claim = optional(string, "")
  })
  default = { issuer = "", client_id = "" }
}

variable "oidc_client_secret" {
  description = "The OIDC client's secret."
  type        = string
  default     = ""
  sensitive   = true
}

# --- Mail -----------------------------------------------------------------------------------------------------

variable "smtp" {
  description = "An SMTP relay for invites, sign-in links and notifications (Azure Communication Services, Office 365, ...). Empty host: no mail; invites print their link."
  type = object({
    host     = string
    port     = optional(number, 587)
    security = optional(string, "starttls")
    username = optional(string, "")
    from     = optional(string, "")
  })
  default = { host = "" }
}

variable "smtp_password" {
  description = "The SMTP relay's password."
  type        = string
  default     = ""
  sensitive   = true
}

# --- Database -------------------------------------------------------------------------------------------------

variable "postgres" {
  description = "Azure Database for PostgreSQL Flexible Server."
  type = object({
    version               = optional(string, "16")
    sku_name              = optional(string, "GP_Standard_D2ds_v5")
    storage_mb            = optional(number, 65536)
    backup_retention_days = optional(number, 14)
    geo_redundant_backup  = optional(bool, false)
    high_availability     = optional(bool, false)
    zone                  = optional(string, "1")
  })
  default = {}
}

# --- Telemetry ------------------------------------------------------------------------------------------------

variable "telemetry_store" {
  description = "Where Tempa's own screens read telemetry from: postgres (tempa-api's database) or none (only forwarded)."
  type        = string
  default     = "postgres"
  validation {
    condition     = contains(["postgres", "none"], var.telemetry_store)
    error_message = "telemetry_store: postgres or none. ClickHouse is for the Helm chart."
  }
}

variable "azure_monitor" {
  description = "Also send the telemetry (already pseudonymised, without content) to Azure Monitor: an Application Insights resource on the Log Analytics workspace, and the collector app that forwards to it."
  type        = bool
  default     = false
}

variable "log_retention_days" {
  description = "Retention of the Log Analytics workspace (container logs, WAF logs, and Application Insights with azure_monitor)."
  type        = number
  default     = 90
}

# --- Status reporting -----------------------------------------------------------------------------------------

variable "status_report_url" {
  description = "Opt-in status reporting to your support provider (TEMPA-346): where tempa-api sends version, health and counts, never content. Empty: off. Needs status_report_token."
  type        = string
  default     = ""
  validation {
    condition     = var.status_report_url == "" || can(regex("^https://", var.status_report_url))
    error_message = "status_report_url: an https URL, or empty."
  }
}

variable "status_report_token" {
  description = "The token for status_report_url (stored in Key Vault, read by tempa-api as TEMPA_STATUS_REPORT_TOKEN). Set together with the URL."
  type        = string
  default     = ""
  sensitive   = true
}

# --- Enterprise licence ---------------------------------------------------------------------------------------

variable "licence" {
  description = "The enterprise licence from Devleaps (docs/licence.md): the licence file's one line, for enterprise modules. Stored in Key Vault and read by tempa-api as TEMPA_LICENCE. Empty: no licence (Community needs none). Pass it as TF_VAR_licence from your pipeline's secret store."
  type        = string
  default     = ""
  sensitive   = true
  validation {
    # A compact JWS: header.payload.signature, base64url without padding.
    condition     = var.licence == "" || can(regex("^[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+$", trimspace(var.licence)))
    error_message = "licence: the licence file's contents (header.payload.signature), or empty."
  }
}

# --- Key Vault ------------------------------------------------------------------------------------------------

variable "key_vault_allowed_ips" {
  description = "Public addresses (CIDR) that may reach the Key Vault besides its private endpoint: where Terraform runs, since it writes the secrets. Empty: the Key Vault takes no public traffic (run Terraform from inside the network)."
  type        = list(string)
  default     = []
}
