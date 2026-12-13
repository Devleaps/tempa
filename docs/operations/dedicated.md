# A single-tenant installation (TEMPA-322)

Stories: [TEMPA-322](../backlog/stories/TEMPA-322-single-tenant-default.md), which made it the default, and
[TEMPA-059](../backlog/stories/TEMPA-059-dedicated-installation.md), which introduced it as the *dedicated
installation*. Tempa serves **one tenant** unless it runs a module that provides the multi-tenant lifecycle
(Tempa Cloud's `cloud` module, [modules.md](../modules.md)). That one tenant is the installation's home
tenant, `TEMPA_TENANT_ID`, and nothing else needs to be set up: someone running Tempa themselves (Community),
an Enterprise customer, and an installation Devleaps runs for one customer (Private) all work this way.

The images are the same everywhere (`ghcr.io/devleaps/tempa-api:vX.Y.Z`, `ghcr.io/devleaps/tempa-web:vX.Y.Z`):
there is no separate build, branch or feature flag per customer. The shared installation's runbook
([operations.md](../operations.md)) applies as it is; this page lists only what differs.

## The mode

`TEMPA_MODE` on tempa-api says whether the installation serves one tenant or many:

| `TEMPA_MODE` | What runs |
|---|---|
| unset | `multi` when an active module provides the multi-tenant lifecycle (the `cloud` module), else `single`. Tempa Cloud's shared installations run the `cloud` module and set nothing, so they stay multi-tenant; a Community installation without modules is single-tenant. |
| `single` | one tenant, `TEMPA_TENANT_ID`, also with the `cloud` module (a dedicated installation of Tempa Cloud) |
| `multi` | many tenants. Without a module that provides the multi-tenant lifecycle tempa-api **refuses to start**: *"TEMPA_MODE=multi needs a module that provides the multi-tenant lifecycle (Tempa Cloud's cloud module) and none of the active modules does"*. The core alone cannot create, suspend or delete a tenant. |

`TEMPA_DEDICATED_TENANT=<tenant id>` (TEMPA-059) still works as a **deprecated alias**: it means
`TEMPA_MODE=single` with that tenant as the home tenant (`TEMPA_TENANT_ID` may be left out; another value
refuses to start), and tempa-api logs a warning at the start. Together with `TEMPA_MODE=multi` it refuses to
start. Move to `TEMPA_MODE=single` and `TEMPA_TENANT_ID=<tenant id>`; the alias goes once no installation
sets it.

Discovery (`/.well-known/tempa.json`) and `GET /v1/me` report `"mode": "single"` or `"multi"`. They also keep
`"dedicated"` (true on a single-tenant installation) for clients that read the older name.

## What single-tenant does

| | Multi-tenant (shared installation) | Single-tenant |
|---|---|---|
| Home tenant | `TEMPA_TENANT_ID` | `TEMPA_TENANT_ID`, the only tenant |
| Which tenant a request works in | the caller's ([auth.md](../auth.md#tenants-which-tenant-a-request-works-in)) | always the home tenant: a request that names another tenant (`X-Tempa-Tenant`, `tempa login --tenant`, an invite) or whose login belongs to another tenant answers **403** *"This Tempa installation is dedicated to tenant …"*, before any user is created or synced there |
| `GET /v1/me/tenants` | every tenant the person belongs to | the home tenant only (tempa-web shows no tenant switcher) |
| Self-serve signup | `TEMPA_SIGNUP_ENABLED` | off: `TEMPA_SIGNUP_ENABLED=true` with `TEMPA_MODE=single` refuses to start; without the `cloud` module signup does not exist at all |
| Creating tenants | operators (`POST /v1/operator/tenants`), partners | **404** for both |
| Partner tenants | `/v1/partner/...`, `PATCH /v1/operator/tenants/{id}/partner`, directory requests | **404** |
| Signup allowances | `PUT /v1/operator/signup/allowance` | **404** |
| Operator console | every tenant | the one tenant: health, support view, operator settings, limits, export and the telemetry deletions still work; "New tenant", partner relationships and directory requests are hidden |
| Discovery, `GET /v1/me` | `"mode": "multi"`, `"dedicated": false` | `"mode": "single"`, `"dedicated": true` |

The MCP server's tools call the same routes, so the refusals hold there too. The home tenant can never be
suspended or deleted: decommissioning a single-tenant installation is removing the deployment and its database
([Decommissioning](#decommissioning)).

Code: `Settings.mode` and the deprecated `Settings.dedicated_tenant` (`api/tempa_api/config.py`),
`tenancy.mode`, `tenancy.pinned_tenant`, `tenancy.outside_pin` and `tenancy.check_mode` (the start), the pin in
`auth/deps.authenticate` and the `shared_installation_only` dependency. Tests: `api/tests/test_single_tenant.py`.

## Values

A dedicated installation of Tempa Cloud is a copy of the shared deployment (the `tempa` application in
the operator's GitOps repository, Devleaps' or the customer's own) with these values changed. Everything else, the
image tags included, is the same as on the shared installation. A Community installation without modules
needs only `TEMPA_TENANT_ID` of the first two rows.

| Variable | Value | Why |
|----------|-------|-----|
| `TEMPA_MODE` | `single` | the pin (the `cloud` module would otherwise make it `multi`) |
| `TEMPA_TENANT_ID` | the customer's tenant id, for example `acme` | the one tenant |
| `TEMPA_PUBLIC_URL`, `TEMPA_WEB_URL`, `TEMPA_OTEL_ENDPOINT` | the customer's host, for example `https://tempa.acme.example` | discovery hands these to every client |
| `TEMPA_PRODUCTION_HOSTS` | `["tempa.acme.example"]` | the production rules follow the host: demo mode and console e-mail sign-in refused, operators prove MFA by default, a live Stripe key allowed |
| `TEMPA_ENTRA_TENANT_ID`, `TEMPA_ENTRA_AUDIENCES`, `TEMPA_ENTRA_CLIENT_ID`, `TEMPA_ENTRA_CLIENT_SECRET` | the customer's own Entra directory and an app registration in it | the installation's own directory belongs to the home tenant, so the customer's people sign in with their groups and roles |
| `TEMPA_ENTRA_MULTI_TENANT` | `false` | one directory; more directories are assigned to the tenant by an operator |
| `TEMPA_OPERATORS` | the people who run the installation (the customer's, or Devleaps' as a managed service) | operators sign in through the installation's own directory only |
| `TEMPA_BOOTSTRAP_ADMINS` | the customer's first platform owner, then `[]` | as in [First-time setup](../operations.md#first-time-setup) |
| `TEMPA_CONFIG_REPO`, `TEMPA_CONFIG_BRANCH` | the customer's config repo, whose `tenant.yaml` has `id: <the pinned tenant>` | a publish for another tenant id is refused |
| `TEMPA_MCP_URLS`, `TEMPA_MCP_CREDENTIALS` | the customer's company context, or unset | per installation |
| `TEMPA_SIGNUP_ENABLED` | unset (`false`) | refused on a single-tenant installation |
| `TEMPA_DEFAULT_TENANT_PACKS` | unset | used only when an operator creates a tenant, which is off |
| `TEMPA_STRIPE_*`, `TEMPA_BRIDGE_*` | unset | Enterprise is invoiced by contract; contact requests belong to the public site |

Secrets come from the customer installation's own vault, never from the shared installation's: a new
`token-secret`, `signing-key`, `telemetry`, `web-session-secret` and `secrets-kek`
([Secrets](../operations.md#secrets)). A dedicated installation shares no key, database, ClickHouse or
collector with the shared one.

## Setting one up

1. **Infrastructure.** An `applications` entry for the customer's installation in the infrastructure tfvars
   (or the customer's own): Postgres 16, the empty vaults, ClickHouse. The app registration lives in the
   customer's directory; their admin creates it from [auth.md](../auth.md#app-registrations).
2. **Vaults.** Fill them as in [Secrets](../operations.md#secrets), with new values.
3. **Deployment.** Copy the shared deployment's manifests, set the [values](#values) above, keep the image
   tags of the shared installation's current release. Merging to `main` in the GitOps repository deploys.
4. **Check the pin.** `curl https://tempa.acme.example/.well-known/tempa.json` answers `"mode": "single"`.
   With `TEMPA_MODE=single`, tempa-api refuses to start with `TEMPA_SIGNUP_ENABLED=true` (the pod log names
   the variable).
5. **First platform owner and config**: steps 6 and 7 of [First-time setup](../operations.md#first-time-setup),
   with the customer's config repo and its webhook.
6. **Developers** install the plugin from the private marketplace as on the shared installation
   ([install.md](../install.md)) and log in with `tempa login --endpoint https://tempa.acme.example --default`.
   A customer that manages its laptops can pin the endpoint for everyone instead ([cli.md](../cli.md)).

## Upgrades

The dedicated installation follows the shared one's releases: bump its image tags in a PR after the shared
installation runs the release, both images to the same tag ([Releases and images](../operations.md#releases-and-images)).
Migrations run as the init container, as everywhere.

## Moving a tenant between installations

A tenant moves between the shared installation (Cloud), a dedicated one (Private) and a self-hosted one
(Community) in both directions with its export and an import on the other side (TEMPA-337). Code:
`services/tenant_restore.import_tenant` and `services/tenant_transfer.py`.

**On the source installation**, an operator takes two files:

1. the export: `POST /v1/operator/tenants/<id>/export` (operator console *Export*, the MCP tool
   `export_tenant`), or `python -m tempa_api.restore export --tenant <id> --out <id>.json` on a pod;
2. the **secrets file**, when the tenant has secrets (Git token, deploy key, webhook secret, MCP credentials,
   audit forwarding): `POST /v1/operator/tenants/<id>/export/secrets` with `{"passphrase": "..."}`, or
   `python -m tempa_api.restore export-secrets --tenant <id> --out <id>.secrets.json` (the passphrase from
   `TEMPA_TRANSFER_PASSPHRASE`, else asked for). Both audited (`tenant.export`, `tenant.export_secrets` with the
   secrets' names).

**Why a second file with a passphrase.** The export never holds a secret's value: those are encrypted with
data keys only the source's KEK unwraps, and the export is also the GDPR export. The secrets file holds the
values decrypted with the source KEK and sealed again with AES-256-GCM under a key derived from a passphrase
(scrypt, N = 2^15, r = 8, p = 1, a random salt per file), bound to the tenant id, so it opens for that tenant only
and any change to it is detected. The passphrase (16 characters or more) is never stored or logged; pass it on
separately from the file (a password manager), never in the same channel. A target public key was the
alternative; a passphrase needs no key exchange between installations that may never reach each other.

**On the target installation**, an operator imports both:

```sh
TEMPA_TRANSFER_PASSPHRASE=... python -m tempa_api.restore import --export acme.json \
  --secrets acme.secrets.json --operator you@example.com --confirm acme [--activate]
```

or `POST /v1/operator/tenants/import` with `{"export": {...}, "confirm": "acme", "secrets": {...},
"passphrase": "...", "activate": false}` (the MCP tool `import_tenant` takes the export only, at most 10 MiB: a
passphrase never goes through the MCP server). The import:

- writes every exported table as a restore does ([backup-restore.md](backup-restore.md#restoring-one-tenant)):
  config versions with their stored files (snapshots rebuilt), the tree, repos, users, members and roles, the
  accounts behind them, settings, domains, invitations (as records), devices, drafts and the rest, through a
  session bound to the tenant (row-level security refuses a row of another tenant);
- seals each secret of the secrets file again with the **target's** KEK (`TEMPA_SECRETS_KEK` must be set); a
  secret the file does not hold is left out with a warning, and without the secrets file the secrets' names
  arrive and their values are set again by the platform owner;
- brings the audit log as it was, every hash unchanged, and appends `tenant.import`: the chain verifies on the
  target (`python -m tempa_api.audit verify`);
- leaves the tenant **suspended** for an operator to check, unless `activate`; a single-tenant installation takes
  only its pinned tenant (`TEMPA_TENANT_ID` must be the export's tenant id, otherwise 400), and it arrives
  active there (a suspended pinned tenant would refuse its own operators);
- refuses (nothing written) a tenant id that exists on the target, a document that is no export of this release,
  a wrong passphrase or changed secrets file, and a row that clashes with another tenant's (a verified domain or a
  directory another tenant has: 409).

What does not move: refresh tokens (developers run `tempa login --endpoint <new URL>` again), MCP connections
(clients connect again), sign-ins in flight, identities (people sign in again with the same login and land on
their user), telemetry (ClickHouse is not in the export; the history stays on the source until its retention or
the tenant's delete there), and a partner's own library packs. Import into a fresh installation before anyone
signs in: a pinned tenant that already exists (a sign-in created it) is refused like any existing tenant.

**Afterwards** on the source: check the tenant on the target, then suspend and delete it on the source
([Tenant lifecycle](../operations.md#delete)); its Git source webhook and the GitHub App installation point at
the new URL once the platform owner changes them. Delete both files: they hold personal data, the secrets file
also every secret.

## Decommissioning

Export the tenant (GDPR), then remove the deployment and the database, vaults and ClickHouse through the
infrastructure repository. The pinned tenant itself cannot be deleted through the API.
