# Self-hosting Tempa

Run Tempa in your own infrastructure: on Kubernetes with the Helm chart, on Azure Container Apps with the
Terraform module, or on one machine with Docker Compose. Every option runs the same two images, `tempa-api` and
`tempa-web`, of the same release; they differ only in what runs around them. This guide takes you from choosing an
option to a working installation, and covers logins, telemetry, backups, upgrades, moving a tenant and enterprise
modules. Every setting is in the [configuration reference](configuration.md).

## What you need

| | Minimum | Notes |
| --- | --- | --- |
| Compute | 2 vCPU and 4 GB of memory for tempa-api and tempa-web together | two replicas of each for production; add 1 vCPU and 4 GB for ClickHouse |
| Postgres | 16 or later, with the `ltree` extension allowed | a managed database with backups: Azure Database for PostgreSQL Flexible Server, Amazon RDS, Cloud SQL, or your own |
| A host name | for example `tempa.example.com`, with a TLS certificate | one host serves both images: tempa-api gets the machine paths, tempa-web the rest |
| A login | Microsoft Entra, your own OpenID Connect provider, Google, GitHub, or the e-mail sign-in | see [Logins](#logins) |
| Mail (optional) | an SMTP relay, or Microsoft Graph | invites, sign-in links and notifications; without it an invite prints its link |
| Outbound HTTPS | to your login provider, your Git hosts and your telemetry product | tempa-api also needs SSH (22) for config repositories reached over SSH |

Developers need the `tempa` CLI and a supported coding harness ([Install](install.md)). Their CLI talks to your
host only.

## Choose an installation

| | Helm chart | Azure Container Apps | One machine |
| --- | --- | --- | --- |
| Where | any Kubernetes 1.27+ | your Azure subscription, no Kubernetes | one Linux VM with Docker |
| Folder | `deploy/helm/tempa` | `deploy/terraform/azure-container-apps` | `deploy/compose/production` |
| Database | your managed Postgres (a bundled one for evaluation) | Postgres Flexible Server, private endpoint | Postgres in a container |
| TLS and WAF | your ingress controller (Ingress or Traefik IngressRoute) | Front Door Premium or Application Gateway, both with a WAF | Caddy with Let's Encrypt |
| Secrets | Kubernetes Secrets or External Secrets | Key Vault, through a managed identity | `.env` (mode 0600) |
| Scale | replicas, PodDisruptionBudgets, NetworkPolicies | replicas per app | one of each |
| For | most production installations | Azure-only organisations | trials and small teams |

All three run the migrations before a new version serves, connect tempa-api to Postgres as a role that can only
read and write rows (so row-level security applies and the app cannot change the schema), and run the containers
as a non-root user.

### Kubernetes with Helm

The chart is published with every release as an OCI artifact:

```sh
helm install tempa oci://ghcr.io/devleaps/charts/tempa --version 0.47.0 -n tempa --create-namespace -f values.yaml
```

The least `values.yaml` sets is the host, your organisation's id, and the three Secrets the containers read (their
keys are the environment variable names, which is what `tempa-admin init-secrets` prints):

```yaml
host: tempa.example.com
tenant:
  id: acme
secrets:
  api: { existingSecret: tempa-api }        # TEMPA_DATABASE_URL (the app role), the generated secrets, login and mail
  migrate: { existingSecret: tempa-migrate } # TEMPA_DATABASE_URL as the schema owner
  web: { existingSecret: tempa-web }        # TEMPA_WEB_SESSION_SECRET
ingress:
  className: nginx
  annotations: { cert-manager.io/cluster-issuer: letsencrypt }
```

`helm install` prints the next steps. The chart's README in `deploy/helm/tempa` covers every value: External
Secrets, the collector and ClickHouse, the Traefik IngressRoute, NetworkPolicies with egress allow-lists, and the
audit CronJobs.

### Azure Container Apps

A Terraform root module in `deploy/terraform/azure-container-apps`: a VNet with an internal Container Apps
environment, the apps, a Container Apps Job for the migrations, Postgres Flexible Server and Key Vault behind
private endpoints, Front Door Premium or Application Gateway with a WAF, and optionally the Entra app registration
and Azure Monitor.

```sh
cp terraform.tfvars.example terraform.tfvars   # fill it in; secrets as TF_VAR_* from your pipeline
terraform init && terraform plan -out tempa.plan && terraform apply tempa.plan
```

After the first apply, once: create the DNS records the outputs list, approve Front Door's private link on the
environment, and invite the first owner. Terraform generates the installation's secrets into Key Vault, so its
state holds them: keep the state in a protected backend. Mirror the images into your own Azure Container Registry
when you run the enterprise images; the apps pull with their managed identity.

### One machine

```sh
git clone https://github.com/Devleaps/tempa.git && cd tempa && git checkout v0.47.0
deploy/compose/production/install.sh
```

`install.sh` checks Docker, asks for the host, your organisation's id, the first owner, mail and the login,
generates the secrets, writes `.env`, starts the stack behind Caddy, invites the first owner and prints the login
command. Running it again changes nothing that exists. `upgrade.sh v0.48.0` moves to a release.
`install.sh --non-interactive` takes its answers from the environment.

## First steps on any installation

1. **Check it**: `tempa-admin doctor` in a tempa-api container (`kubectl exec deploy/tempa-api -- tempa-admin
   doctor`, `docker compose exec api tempa-admin doctor`, `az containerapp exec ... --command 'tempa-admin
   doctor'`). Every line says `ok`, `warn` or `fail`: the database and its roles, row-level security, the
   migrations, the telemetry store, mail, the login providers, the secrets.
2. **Invite the first platform owner**: `tempa-admin bootstrap-owner you@example.com`. With mail configured the
   invite is mailed; otherwise the command prints the link. Open it and sign in with your login.
3. **Make the baseline your own**: the console's first-run checklist walks through the first decision, your
   teams and inviting developers.
4. **Log developers in**: `tempa login --endpoint https://tempa.example.com --default`. A managed fleet can pin
   the endpoint for everyone ([The tempa CLI](cli.md)).

`tempa-admin` is in the tempa-api image; its other commands: `init-secrets`, `migrate`, `backup`, `restore`,
`upgrade-check` and `support-bundle` (versions and settings with every secret and address redacted, for whoever
helps you).

## Secrets

`tempa-admin init-secrets` prints fresh values for every secret that is not a credential from somewhere else:

| Variable | What |
| --- | --- |
| `TEMPA_TOKEN_SECRET` | signs device and user tokens (at least 32 bytes) |
| `TEMPA_SIGNING_KEY_ID`, `TEMPA_SIGNING_PRIVATE_KEY` | the Ed25519 key that signs every effective profile; the CLI pins it |
| `TEMPA_TELEMETRY_TOKEN_SECRET`, `TEMPA_TELEMETRY_PSEUDONYM_SECRET` | telemetry tokens and the per-tenant pseudonyms |
| `TEMPA_OTEL_COLLECTOR_TOKEN` | between tempa-api and the collector (the collector's `TEMPA_COLLECTOR_TOKEN`) |
| `TEMPA_SECRETS_KEK` | wraps every tenant secret (Git tokens, deploy keys, webhook secrets) |
| `TEMPA_WEB_SESSION_SECRET` | tempa-web's session cookies |

Put them in your secret store and never generate new ones for a running installation: a new KEK makes every
stored tenant secret unreadable, a new signing key makes every CLI refuse its profile, a new pseudonym secret
gives every developer a new pseudonym. Rotate them with the documented procedures instead. Keep every KEK a backup
still needs.

## Logins

Configure one or more; the sign-in page offers each one that is complete. A login with half its settings stops
tempa-api at startup with the missing names.

| Login | tempa-api | tempa-web | At the provider |
| --- | --- | --- | --- |
| Microsoft Entra | `TEMPA_ENTRA_TENANT_ID`, `TEMPA_ENTRA_CLIENT_ID`, `TEMPA_ENTRA_CLIENT_SECRET`, `TEMPA_ENTRA_AUDIENCES` (`["api://<client id>", "<client id>"]`) | `TEMPA_WEB_ENTRA_TENANT_ID`, `TEMPA_WEB_ENTRA_CLIENT_ID`, `TEMPA_WEB_ENTRA_CLIENT_SECRET`, `TEMPA_WEB_ENTRA_SCOPES` | one app registration: redirect URIs `https://<host>/api/auth/callback`, `https://<host>/device/callback` and `https://<host>/v1/auth/entra/callback`, the identifier URI `api://<client id>` with the scope `access_as_user`, group claims for role mapping |
| Your OIDC provider (Keycloak, Authentik, Okta, ...) | `TEMPA_OIDC_ISSUER`, `TEMPA_OIDC_CLIENT_ID`, `TEMPA_OIDC_CLIENT_SECRET`; optional `TEMPA_OIDC_GROUPS_CLAIM`, `TEMPA_OIDC_DISPLAY_NAME` | `TEMPA_WEB_OIDC_ISSUER` (the same issuer, for the Content-Security-Policy) | a confidential client with redirect URI `https://<host>/v1/auth/oidc/callback` |
| Google | `TEMPA_GOOGLE_CLIENT_ID`, `TEMPA_GOOGLE_CLIENT_SECRET` | | a web OAuth client, redirect URI `https://<host>/v1/auth/google/callback` |
| GitHub | `TEMPA_GITHUB_CLIENT_ID`, `TEMPA_GITHUB_CLIENT_SECRET` | | an OAuth app, callback `https://<host>/v1/auth/github/callback` |
| E-mail link and code | a mail transport (`TEMPA_MAIL_TRANSPORT=smtp` or `graph`); on by default then (`TEMPA_EMAIL_LOGIN`) | | |

Google, GitHub, OIDC and e-mail sign-ins need `TEMPA_TOKEN_SECRET`, which signs Tempa's own user tokens. Roles come
from Tempa, or from your directory's groups: Entra groups, or the OIDC provider's groups claim, mapped to roles in
your config ([Config as code](config.md)).

Mail through SMTP: `TEMPA_MAIL_TRANSPORT=smtp`, `TEMPA_SMTP_HOST`, `TEMPA_SMTP_PORT` (587), `TEMPA_SMTP_SECURITY`
(`starttls`, `tls` or `none`), `TEMPA_SMTP_USERNAME`, `TEMPA_SMTP_PASSWORD`, `TEMPA_MAIL_FROM`.

### tempa-web's settings

| Variable | What |
| --- | --- |
| `TEMPA_WEB_URL` | the public URL; every redirect is built from it |
| `TEMPA_API_URL` | tempa-api's internal address, called server-side only (`http://tempa-api:8000` in Kubernetes) |
| `TEMPA_WEB_SESSION_SECRET` | secret; at least 32 characters, required in production |
| `TEMPA_WEB_ENTRA_*`, `TEMPA_WEB_OIDC_ISSUER` | the login settings above |
| `TEMPA_WEB_CSP_MODE` | `enforce` in production (the default only reports) |
| `TEMPA_WEB_SECURITY_CONTACT`, `TEMPA_WEB_SECURITY_POLICY_URL` | your `/.well-known/security.txt`; without a contact it answers 404 |
| `TEMPA_WEB_CONFIG_REPO_URL`, `TEMPA_WEB_CONFIG_BRANCH` | where the console's "edit" links point |
| `TEMPA_WEB_THEME` | `orange`, `temper` or `red` |

## Telemetry

Developers' harnesses send OpenTelemetry to tempa-api's `/v1/otlp`. tempa-api authenticates every device, keeps
only the attributes it knows, drops prompt and tool content unless a node opted in, replaces people with
per-tenant pseudonyms, and then stores it, forwards it, or both. `TEMPA_TELEMETRY_STORE` decides where Tempa's own
screens (insights, the work board, guardrail decisions) read from:

| Store | Where | Collector | For |
| --- | --- | --- | --- |
| `postgres` | tempa-api's own database, partitioned by day, with daily rollups | optional | most installations (about 110 MB a day for 50 developers) |
| `clickhouse` | ClickHouse, written by the collector | required | large installations |
| `none` | nowhere: Tempa's screens say telemetry goes to your own product | required | when your observability platform is the only place for it |

To also send telemetry to the product you already use, run the OpenTelemetry Collector and set
`TEMPA_OTEL_COLLECTOR_URL` (empty: no forwarding). Its configuration is `deploy/otel-collector/forward.yaml` plus
one file per product from `deploy/otel-collector/exporters/`: Azure Monitor and Application Insights, Elastic,
Datadog, Grafana Cloud, Splunk, or ClickHouse. Every file keeps the guard: only what tempa-api stamped passes, and
content is dropped again. What leaves is never more than what Tempa's own store would keep. The Helm chart takes
the collector's configuration as `collector.config`; the Azure module adds Azure Monitor with `azure_monitor = true`.

Retention is per tenant (default 90 days for events, 13 months for aggregates), purged daily; deleting a tenant
deletes its telemetry.

## Backups

- **Postgres holds everything** except telemetry in ClickHouse: the config versions, the tree, people and roles,
  the audit log, the tenant secrets (encrypted with the KEK). Use your provider's point-in-time recovery, or
  `pg_dump -Fc` (`tempa-admin backup` prints the exact command and a manifest with the version and the migration).
- **Keep the KEK with the backups**, in your secret store and not next to the dump: a backup without the KEK it
  was written with has unreadable tenant secrets. `tempa-admin backup` records which KEK it needs.
- **Restore into a new database**, never over the damaged one: `tempa-admin restore <dump> --confirm <database>`
  restores, migrates, verifies the audit log's hash chain and runs `doctor`.
- **The audit log** is append-only and hash-chained; the daily verify job (the chart's `audit-verify` CronJob)
  fails on any edited, removed or reordered row.
- On one machine: `docker compose exec -T postgres pg_dump -U postgres -Fc tempa > tempa.dump`, and back up `.env`.

Test a restore before you need one.

## Upgrades

Releases are tags `vX.Y.Z`; tempa-api and tempa-web always run the same one. Migrations run before the new
version serves, one at a time, and only ever add in a release (the old version keeps working while the new one
migrates), so a rolling update has no downtime.

1. Read the release notes.
2. `tempa-admin upgrade-check`: the image's version, the database's migration and what would be applied.
3. Upgrade: `helm upgrade` with the next chart version, `tempa_version` in Terraform, or `./upgrade.sh <release>`.
4. `tempa-admin upgrade-check` and `doctor` again.

Never run an older release against a database a newer one migrated; `upgrade-check` says so. To go back, restore
the backup from before the upgrade.

## Moving a tenant between installations

A tenant moves between Tempa Cloud, a Private installation and a self-hosted one in both directions. On the
source, an operator exports the tenant (`POST /v1/operator/tenants/<id>/export`) and, when it has secrets, a
secrets file sealed with a passphrase. On the target, before anyone signs in:

```sh
TEMPA_TRANSFER_PASSPHRASE=... python -m tempa_api.restore import --export acme.json \
  --secrets acme.secrets.json --operator you@example.com --confirm acme
```

The import brings the config versions, the tree, members and roles, settings and the audit log (whose chain still
verifies), and seals the tenant's secrets again with the target's KEK. Developers then run `tempa login
--endpoint <new URL>` again. Telemetry stays on the source until its retention ends.

## Enterprise modules and the licence file

The open source installation has every feature of Tempa. Enterprise modules, such as the Evidence module (the
evidence report and the DPIA starter), come in the enterprise images and add their own pages and menu items. A
module runs only with a licence from Devleaps, checked offline against keys in the image, so an installation
without internet works the same: it names your organisation, the modules, the number of developers and an end
date.

Each installation option takes the licence file as it is:

| Installation | How | Renewal |
| --- | --- | --- |
| Helm | a Secret with the file, named in `licence.existingSecret` (and `licence.key`, default `licence`); the chart mounts it at `/etc/tempa/licence/licence` and sets `TEMPA_LICENCE_FILE` | update the Secret; tempa-api reads it again the next day, no restart (`deploy/helm/tempa/README.md`) |
| Azure Container Apps | `TF_VAR_licence="$(cat example.licence)"`: a Key Vault secret `licence`, read by tempa-api as `TEMPA_LICENCE` | set the new one and apply, then restart tempa-api's revision (`deploy/terraform/azure-container-apps/README.md`) |
| One machine | the file in `licence/licence` next to `compose.yaml`, mounted by a `compose.override.yaml` that sets `TEMPA_LICENCE_FILE` | copy the new file over it; read again the next day, no restart (`deploy/compose/production/README.md`) |

Underneath, tempa-api reads one of two variables (setting both refuses to start):

| Variable | Value |
| --- | --- |
| `TEMPA_LICENCE_FILE` | a path to the licence file, for example a mounted Secret |
| `TEMPA_LICENCE` | or the licence itself, one line |
| `TEMPA_LICENCE_CHECK_HOURS` | how often it is read again (default 24), so a renewed licence in the same file applies without a restart |

Check a licence before you install it: `python -m tempa_api.licence verify <file>` in a tempa-api container. A
licence that cannot be read never stops tempa-api: its modules stay inactive and the log says why.
After the end date a module keeps working for its grace period, then turns read-only (reads work, changes are
refused) until you renew. The guardrails, the profile, telemetry and every core feature never look at the
licence. How modules are found and loaded, and what a licence holds, is in `docs/modules.md` and
`docs/licence.md` in the repository.

## Getting help

`tempa-admin support-bundle --out support.json` collects versions, settings (secrets as `<set>`, addresses
redacted) and the health checks for whoever helps you; read it before you send it. Security issues: see the
security policy at `/security`.
