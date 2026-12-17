# Microsoft Entra sign-in: one app registration serves tempa-web (the browser sign-in, then calls tempa-api with
# the person's token) and tempa-api (accepts those tokens; the confidential client of the CLI's /device page), as
# docs/auth.md describes. entra.create registers it here; otherwise bring your own client id and secret.

locals {
  entra_create        = var.entra.create
  entra_enabled       = var.entra.create || var.entra.client_id != ""
  entra_client_id     = local.entra_create ? azuread_application.tempa[0].client_id : var.entra.client_id
  entra_client_secret = local.entra_create ? azuread_application_password.tempa[0].value : var.entra_client_secret
  entra_tenant_id     = data.azurerm_client_config.current.tenant_id
}

resource "random_uuid" "access_as_user" {
  count = local.entra_create ? 1 : 0
}

resource "azuread_application" "tempa" {
  count            = local.entra_create ? 1 : 0
  display_name     = "Tempa (${var.host})"
  sign_in_audience = var.entra.multi_tenant ? "AzureADMultipleOrgs" : "AzureADMyOrg"
  owners           = [data.azurerm_client_config.current.object_id]
  # Group object ids in the tokens: the config maps Entra groups to Tempa roles (docs/config.md).
  group_membership_claims = ["SecurityGroup"]

  web {
    redirect_uris = [
      "${local.public_url}/api/auth/callback",
      "${local.public_url}/device/callback",
      # Microsoft sign-in for an MCP connection (docs/mcp-server.md).
      "${local.public_url}/v1/auth/entra/callback",
    ]
    implicit_grant {
      access_token_issuance_enabled = false
      id_token_issuance_enabled     = false
    }
  }

  api {
    requested_access_token_version = 2
    oauth2_permission_scope {
      id                         = random_uuid.access_as_user[0].result
      value                      = "access_as_user"
      type                       = "User"
      enabled                    = true
      admin_consent_display_name = "Use Tempa"
      admin_consent_description  = "Lets Tempa's web console and CLI call the Tempa API as the signed-in person."
      user_consent_display_name  = "Use Tempa"
      user_consent_description   = "Lets Tempa's web console and CLI call the Tempa API as you."
    }
  }

  optional_claims {
    access_token {
      name = "groups"
    }
    id_token {
      name = "groups"
    }
  }

  required_resource_access {
    # Microsoft Graph: openid, profile, email, offline_access (delegated).
    resource_app_id = "00000003-0000-0000-c000-000000000000"
    resource_access {
      id   = "37f7f235-527c-4136-accd-4a02d197296e" # openid
      type = "Scope"
    }
    resource_access {
      id   = "14dad69e-099b-42c9-810b-d002981feec1" # profile
      type = "Scope"
    }
    resource_access {
      id   = "64a6cdd6-aab1-4aaf-94b8-3cc8405e90d0" # email
      type = "Scope"
    }
    resource_access {
      id   = "7427e0e9-2fba-42fe-b0c0-848c9e6a8182" # offline_access
      type = "Scope"
    }
  }
}

resource "azuread_application_identifier_uri" "tempa" {
  count          = local.entra_create ? 1 : 0
  application_id = azuread_application.tempa[0].id
  identifier_uri = "api://${azuread_application.tempa[0].client_id}"
}

resource "azuread_service_principal" "tempa" {
  count     = local.entra_create ? 1 : 0
  client_id = azuread_application.tempa[0].client_id
  owners    = [data.azurerm_client_config.current.object_id]
}

resource "azuread_application_password" "tempa" {
  count          = local.entra_create ? 1 : 0
  application_id = azuread_application.tempa[0].id
  display_name   = "tempa (terraform)"
  end_date       = var.entra.secret_end_date != "" ? var.entra.secret_end_date : null
}
