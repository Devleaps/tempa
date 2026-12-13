# Operations

How to run Tempa on Kubernetes in production: what is deployed where, how to set it up the first time, and
how to release, roll back and rotate keys. Story: TEMPA-028. To install Tempa yourself, start with
[self-hosting.md](self-hosting.md); this page goes deeper for an installation with a staging and a production
environment.

The examples follow one reference setup: a managed Kubernetes cluster per environment, a managed Postgres,
cloud resources created with Terraform and Kubernetes manifests in a GitOps repository that Argo CD
reconciles. Hosts (`tempa.example.com`, `tempa.staging.example.com`), vault entries (`<vault>/<name>`),
repositories and paths are placeholders: put in your own, and translate the steps to your own tools where
they differ. The deployment itself lives in two repositories of your own:

| Repo | Path | What |
|------|------|------|
| your infrastructure repo (Terraform) | the environment's variables (for example `environments/<env>/terraform.tfvars`), entry `tempa` | Entra app registration, Postgres, empty secret vaults |
| your GitOps repo | a folder per environment | Kubernetes manifests; **merging to `main` deploys** |

We recommend that Terraform never runs from a laptop (the plan runs in the pull request's CI workflow and the
apply after the merge), and that nobody runs `kubectl apply` against the clusters: Argo CD (or another GitOps
controller) reconciles from `main`.

## Architecture

Both environments run on a managed Kubernetes cluster (for example Scaleway Kapsule, AKS, EKS or GKE), in
the namespace `tempa`.

```
                       https://tempa[.staging].example.com   (Traefik, cert-manager letsencrypt)
                                         │
     /v1/ /.well-known/ /device /mcp /healthz /readyz            everything else (/)
                     │                                                 │
                     ▼                                                 ▼
               tempa-api :8000  ◀──── in-cluster, user's Entra token ── tempa-web :3100
      │            │            │
      ▼            ▼            ▼
 managed Postgres tempa-otel-collector :4318    ClickHouse (KPI reads, HTTP)
 (Postgres 16)       │ (internal, bearer token)
                     ▼
                ClickHouse (writes, native)
```

| Workload | Image | Notes |
|----------|-------|-------|
| `tempa-api` | `ghcr.io/devleaps/tempa-api:vX.Y.Z` | FastAPI on 8000, uid 10001, read-only root with `/tmp` emptyDir, `alembic upgrade head` as initContainer, two or more replicas in production ([Running several replicas](#running-several-replicas)) |
| `tempa-web` | `ghcr.io/devleaps/tempa-web:vX.Y.Z` | Next.js standalone on 3100, calls tempa-api at `http://tempa-api:8000` |
| `tempa-otel-collector` | `otel/opentelemetry-collector-contrib:0.162.0` | `deploy/otel-collector/config.yaml` mounted unchanged, reachable from tempa-api only |

| | staging | production |
|---|---|---|
| Host | `tempa.staging.example.com` | `tempa.example.com` |
| Postgres | a small managed instance; backups optional | a managed instance with daily backups (at least 7 days) |
| ClickHouse | `tempa-clickhouse` in the cluster | `tempa-clickhouse` in the cluster |
| Company docs MCP | `https://docs.staging.example.com/mcp` | `https://docs.example.com/mcp` |
| Image updates | an image updater (for example argocd-image-updater), auto-merging PR | promote PR after each staging bump, merged by a human |

NetworkPolicies: tempa-web is reachable from Traefik only; tempa-api from Traefik and tempa-web; the
collector from tempa-api only. When ClickHouse runs outside the cluster (a managed service), restrict it with
the service's own allowed-IP list (the cluster's egress IPs). Egress is open (the managed database, Entra,
Microsoft Graph, GitHub, ghcr, the company docs MCP server and a managed ClickHouse have no stable selectors).
tempa-api also needs DNS for the verified domains'
TXT checks (TEMPA-065, [below](#verified-domains-migration-0012)): the cluster DNS (CoreDNS, port 53 UDP and
TCP), which resolves public names through its upstream; if egress is ever restricted, keep DNS open. Tenants'
Git config sources (TEMPA-079, [below](#git-config-sources-tempa-079)) need egress from tempa-api to their Git
hosts on 443 (HTTPS) and 22 or the URL's port (SSH: GitLab, Bitbucket, Azure DevOps, self-hosted servers); a
restricted egress needs those hosts' ranges (or an egress proxy, which git does not use today).

One Entra app registration serves both services: tempa-web signs people in and asks for
`api://<client-id>/access_as_user`, tempa-api accepts those tokens (`TEMPA_ENTRA_AUDIENCES` lists both
`api://<client-id>` and the bare client id, because v2 tokens carry the latter) and uses the same
registration as the confidential client of the `/device` page. This differs from the two registrations
sketched in [auth.md](auth.md); the behaviour is the same. Outgoing mail uses a second, app-only registration,
`tempa-mail` ([Outgoing mail (Microsoft Graph)](#outgoing-mail-microsoft-graph-tempa-196)), so the login
registration's secret can never send mail.

## Releases and images

Every push to `main` in this repo runs `.github/workflows/release.yml`: the next semver tag, then
`ghcr.io/devleaps/tempa-api:<tag>` and `ghcr.io/devleaps/tempa-web:<tag>` (and `:latest` and `:edge`, which the
clusters never use), then a GitHub release with generated notes. That is the `edge` channel; the `stable` and
`lts` channels, `release/X.Y` branches and backports are in [releases.md](releases.md).

In the reference setup a new release reaches the environments like this:

1. An image updater on staging (for example argocd-image-updater) sees the new tag and pushes a branch to
   your GitOps repo; the PR it opens merges itself (minor and patch bumps only), which deploys staging.
2. A promote workflow in the GitOps repo then opens a production PR with the same tags. Verify on staging,
   then merge it.

Both images always carry the same tag; let the promote workflow refuse mixed tags. The collector and
ClickHouse images are third-party pins in their own manifests and are bumped by hand, in both environments.

## Secrets

In the reference setup all secrets live in a cloud secret manager (for example Scaleway Secret Manager, Azure
Key Vault or AWS Secrets Manager) under the installation's vault (`<vault>`) and reach the pods through
External Secrets Operator `ExternalSecret`s (`external-secret.yaml` in the GitOps repo). Terraform creates the
vaults empty; people fill them in the secret manager's console. **Use different values in staging and
production.** Never put a value in git.

| Vault | Written by | Shape | Feeds | How to generate |
|-------|-----------|-------|-------|-----------------|
| `sso` | Terraform | `{azure-tenant-id, azure-client-id, azure-client-secret}` | `TEMPA_ENTRA_*`, `TEMPA_WEB_ENTRA_*` | automatic |
| `psql` | Terraform | `{host, port, username, password, database}` | the schema owner: `TEMPA_DATABASE_URL` of the `migrate` initContainer (`postgresql+psycopg://…?sslmode=require`) | automatic |
| `psql-app` | Terraform | the same shape | the app role `tempa_app`: `TEMPA_DATABASE_URL` of the tempa-api container ([Database roles](#database-roles-tempa-172)) | automatic, once the second database user exists |
| `token-secret` | hand | raw value | `TEMPA_TOKEN_SECRET` (at least 32 bytes) | `openssl rand -base64 48` |
| `signing-key` | hand | `{key-id, private-key}` | `TEMPA_SIGNING_KEY_ID`, `TEMPA_SIGNING_PRIVATE_KEY` | key-id `tempa-YYYY-MM`; private key: see below |
| `github` | hand | `{token, webhook-secret}` | `TEMPA_GITHUB_TOKEN`, `TEMPA_GITHUB_WEBHOOK_SECRET` | fine-grained token on `acme/tempa-config` (Contents: read, Commit statuses: read and write); `openssl rand -base64 48` |
| `telemetry` | hand | `{token-secret, pseudonym-secret, collector-token}` | `TEMPA_TELEMETRY_TOKEN_SECRET`, `TEMPA_TELEMETRY_PSEUDONYM_SECRET`, `TEMPA_OTEL_COLLECTOR_TOKEN` and the collector's `TEMPA_COLLECTOR_TOKEN` | `openssl rand -base64 48` each |
| `clickhouse` | Terraform | `{url, username, password, database, collector-endpoint, collector-username, collector-password}` | `url` = `https://<host>:<port>` with `tempa_reader` for the KPIs, `collector-endpoint` = `tcp://<host>:<port>?secure=true` with `tempa_writer` | for a managed ClickHouse, written by Terraform from the service's public endpoint; for ClickHouse in the cluster, generated there ([ClickHouse in the cluster](#clickhouse-in-the-cluster)) |
| `company-docs` | hand | raw value: the API key alone | `TEMPA_MCP_CREDENTIALS`; the `tempa-mcp` ExternalSecret wraps the key as `{"company-docs": {"Authorization": "Bearer <key>"}}` | API key of a read-only user of that environment's company documentation MCP server |
| `web-session-secret` | hand | raw value | `TEMPA_WEB_SESSION_SECRET` | `openssl rand -base64 48` |
| `google-login` | hand, optional | `{client-id, client-secret}` | `TEMPA_GOOGLE_CLIENT_ID`, `TEMPA_GOOGLE_CLIENT_SECRET` on tempa-api | the Google OAuth client ([Google and GitHub sign-in](#google-and-github-sign-in-tempa-062)) |
| `github-login` | hand, optional | `{client-id, client-secret}` | `TEMPA_GITHUB_CLIENT_ID`, `TEMPA_GITHUB_CLIENT_SECRET` on tempa-api | the GitHub OAuth app (not the `github` vault, which is the config repo's token) |
| `oidc-login` | hand, optional | `{client-id, client-secret}` | `TEMPA_OIDC_CLIENT_ID`, `TEMPA_OIDC_CLIENT_SECRET` on tempa-api (with `TEMPA_OIDC_ISSUER` in plain config) | the installation's own OIDC provider's client ([Your own OIDC provider](#your-own-oidc-provider-tempa-336)) |
| `<vault>/tempa-mail/sso` (its own app, not under the installation's vault (`<vault>`)) | Terraform | `{azure-tenant-id, azure-client-id, azure-client-secret}` | `TEMPA_GRAPH_TENANT_ID`, `TEMPA_GRAPH_CLIENT_ID`, `TEMPA_GRAPH_CLIENT_SECRET` on tempa-api | automatic: the app-only mail registration `tempa-mail` ([Outgoing mail (Microsoft Graph)](#outgoing-mail-microsoft-graph-tempa-196)) |
| `smtp` | hand, optional | `{host, port, username, password}` | `TEMPA_SMTP_HOST`, `TEMPA_SMTP_PORT`, `TEMPA_SMTP_USERNAME`, `TEMPA_SMTP_PASSWORD` on tempa-api | the mail relay's credentials ([Outgoing mail (SMTP)](#outgoing-mail-smtp-tempa-063)); not needed when mail goes through Graph |
| `secrets-kek` | hand, optional | `{kek, kek-previous}` (`kek-previous` only during a rotation) | `TEMPA_SECRETS_KEK`, `TEMPA_SECRETS_KEK_PREVIOUS` on tempa-api | `openssl rand -base64 32`; the key that wraps every tenant secret ([Tenant secrets](#tenant-secrets-tempa-053)) |

Signing key (32-byte Ed25519 seed, base64url):

```sh
cd api && uv run python -c "import os,base64; print(base64.urlsafe_b64encode(os.urandom(32)).rstrip(b'=').decode())"
```

Pods refuse to start (`CreateContainerConfigError`) while a required vault is empty: `psql`, `sso`,
`token-secret`, `signing-key`, `telemetry` and `web-session-secret`. The `github` and `clickhouse` refs on
tempa-api are optional: without them the API starts, config publishing fails, and the ClickHouse KPIs answer
503. The collector needs `telemetry` and `clickhouse`. `secrets-kek` is optional too: without it the tenant
secret store is off (writes 503, reads find nothing); a value that is set but not 32 bytes of base64 stops
tempa-api from starting.

## Logging

tempa-api logs to stdout: its own loggers (`tempa_api.*`, `tempa.mail`) and uvicorn's (`uvicorn.error`, and
the access log `uvicorn.access`, one line per request: client, method, path with query string, status).
Neither carries a token, a secret or an e-mail address:

- **The access log redacts query strings** (`tempa_api/access_log.py`, installed when the app starts, so in
  the container as locally). The value of a sensitive key becomes `[redacted]`; the path and the other keys
  stay readable, for example
  `"POST /v1/auth/email/start?state=[redacted]&code_challenge=[redacted]&tenant=acme&invite=[redacted] HTTP/1.1" 200`.
  Sensitive are the keys `device`, `mcp`, `user`, `actor`, `target`, `repo`, `remote`, `sig`, `jwt`, `otp`
  and `pin`, every key whose name contains `token`, `secret`, `password`, `passwd`, `code`, `state`,
  `verifier`, `nonce`, `invite`, `ticket`, `signature`, `credential`, `session`, `assertion`, `auth`, `key`
  or `email` (so `invite`, the e-mail link's `token`, OAuth's `code` and `state`, the device `user_code`, the
  PKCE `code_challenge`), and under any key a value with an `@` in it (an e-mail address, a git remote with
  credentials). A test (`tests/test_access_log.py`) lists every query parameter of the API: a new one must be
  redacted or named as harmless there.
- **Own log lines** name ids (user, tenant, invitation, client), never a token, a code or an address. The one
  exception is `TEMPA_MAIL_TRANSPORT=console`, development only: it writes the whole mail, link and address
  included, to the log (`tempa.mail`).
- `httpx` logs at WARNING only: its INFO line carries request URLs, and GitHub's tarball redirect has a
  download token in its query.

A log line from before this redaction (written by a release older than the one that added it) can hold an invite
token, an e-mail sign-in link or an OAuth code. The sign-in values are single-use and expire within minutes;
an invite stays valid until it is accepted, revoked or expires (`TEMPA_INVITATION_TTL_DAYS`). Revoke and
re-issue a pending invite whose token may be in such a log, or let it expire.

## First-time setup

In this order, staging first; repeat for production only after staging works end to end.

1. **Infrastructure PR**: read the Terraform plan for both environments (only creations under `tempa`),
   merge, and let the apply run. Check the registration with `az ad app show --id <client-id>`: both
   redirect URIs (`/api/auth/callback`, `/device/callback`), the identifier URI `api://<client-id>` and the
   scope `access_as_user`.
2. **Fill the vaults** (table above). `psql` and `sso` are written by Terraform, and so is `clickhouse` when
   ClickHouse is a managed service (for example Scaleway's Data Warehouse for ClickHouse): database `tempa`,
   the users `tempa_writer` (admin) and `tempa_reader`, and the vault. A managed ClickHouse in another region
   than the cluster is reached over its public TLS endpoint; restrict it with its allowed-IP list where the
   service offers one. ClickHouse in the cluster needs no vault: see
   [ClickHouse in the cluster](#clickhouse-in-the-cluster).
3. **Entra groups.** Configure the app registration to emit `groups` in access tokens and, in ID tokens, to
   emit them as `roles` (`group_membership_claims = ["SecurityGroup"]` with `emit_as_roles`); tempa-api reads
   either, so device logins sync roles too. Create the Entra security groups Tempa will map (for example a
   platform owners group) and note their object ids.
4. **Config repo webhook** on `acme/tempa-config` (Settings → Webhooks): payload URL
   `https://<host>/v1/config/webhook`, content type `application/json`, secret = `github.webhook-secret`,
   just the push event. See [config.md](config.md).
5. **Release and GitOps PR.** Pick the Tempa release to run, put its tag in both environments' manifests
   (for example the `kustomization.yaml` files, in place of a placeholder tag; or let the image updater do it
   on staging), check that the `TEMPA_WEB_*` names in `deployment-web.yaml` match `web/`, and merge. Argo CD
   creates the namespace, external-dns the DNS record, cert-manager the certificate. Check the app is Synced
   and Healthy, and that `https://<host>/.well-known/tempa.json` lists the signing key.
6. **Bootstrap admin.** Set `TEMPA_BOOTSTRAP_ADMINS` in `deployment-api.yaml` to `["ops@example.com"]`
   (a PR in the GitOps repo), sign in to tempa-web **with Microsoft** (bootstrap admins only count for an Entra
   sign-in through the installation's own directory, not Google, GitHub or the CLI), and confirm you are `platform_owner` of the home tenant
   (`TEMPA_TENANT_ID`, for example `acme`; the variable is only the home tenant's fallback for its
   `bootstrap_admins` setting and never reaches another tenant, see [auth.md](auth.md)).
7. **Publish config.** Merge a config to `acme/tempa-config` whose `tenant.yaml` maps the
   platform owners group to `platform_owner`. Check the commit gets a green `tempa/config` status and
   `GET /v1/config/versions` shows it live. Then set `TEMPA_BOOTSTRAP_ADMINS` back to `[]`.
8. **Telemetry.** Once the collector has created `otel_logs` and `otel_metrics_sum`, the
   `tempa-clickhouse-views` PostSync Job applies `views.sql`: retention, the views, the reader's grant and the
   tenant row policies (see [ClickHouse in the cluster](#clickhouse-in-the-cluster)). Until then the KPI endpoints
   answer errors. Then run `tempa login` on a laptop and check rows arrive in `sessions`.

## tempa-admin (TEMPA-335)

The routine work of an installation as one command in the API image: `tempa-admin <command>` (the console
script of `api/pyproject.toml`), the same as `python -m tempa_api.admin <command>`. It reads the settings from
the environment like tempa-api does, so run it in a tempa-api container (`docker compose run --rm api
tempa-admin doctor`, `kubectl exec deploy/tempa-api -- tempa-admin doctor`). Exit codes: 0 done, 1 failed (a
`doctor` check failed, `upgrade-check` found a problem), 2 refused (a bad argument, a file that exists, a
wrong `--confirm`). Code: `api/tempa_api/admin/`.

| Command | Does |
|---------|------|
| `init-secrets [--out FILE] [--format env\|json]` | fresh values for every secret of [Secrets](#secrets) that is not an external credential: `TEMPA_TOKEN_SECRET`, `TEMPA_SIGNING_KEY_ID` (`tempa-YYYY-MM`) and `TEMPA_SIGNING_PRIVATE_KEY` (an Ed25519 seed, base64url), `TEMPA_TELEMETRY_TOKEN_SECRET`, `TEMPA_TELEMETRY_PSEUDONYM_SECRET`, `TEMPA_OTEL_COLLECTOR_TOKEN` (the collector's `TEMPA_COLLECTOR_TOKEN` too), `TEMPA_WEB_SESSION_SECRET` (tempa-web) and `TEMPA_SECRETS_KEK` (32 bytes, base64), each checked as tempa-api checks it. Printed, or written to a new file with mode 0600 (never over an existing one). Put them in the secret store, then delete the file; never generate new ones for a running installation (a new `TEMPA_SECRETS_KEK` makes every tenant secret unreadable, see [Key rotation](#key-rotation)) |
| `migrate` | `alembic upgrade heads` against `TEMPA_DATABASE_URL`: run it as the schema owner, as the migrate init container does ([Migrations](#migrations)) |
| `bootstrap-owner <email> [--tenant ID] [--name NAME]` | the first platform owner of a fresh installation, whatever login they use (Entra, Google, GitHub, your own OIDC provider, e-mail): a pending `platform_owner` invite on the tenant node of the home tenant (`TEMPA_TENANT_ID`, or `TEMPA_DEDICATED_TENANT`), which it creates when it is not there yet. Mailed when a mail transport is configured, else the command prints the accept link to pass on. Audited as `member.invite` by `tempa-admin` |
| `backup [--out DIR]` | `pg_dump -Fc --no-owner` of the database into `tempa-<time>.dump` with a manifest next to it (version, migration, the KEK's id, never the key). The password goes to pg_dump in its environment, never on the command line. The API image has no pg_dump: there the command prints what to run where it is (the password as a placeholder), with the manifest. ClickHouse and the secret store are not in it: keep the KEK version a backup needs ([backup-restore.md](operations/backup-restore.md)) |
| `restore <dump> --confirm <database>` | `pg_restore --clean --if-exists --no-owner` into `TEMPA_DATABASE_URL`, whose database name `--confirm` must repeat; then `tempa-admin migrate`, `python -m tempa_api.audit verify` and `tempa-admin doctor`. Restore into a **new** database, never over the damaged one. Without pg_restore it prints the commands. One tenant: `python -m tempa_api.restore tenant` ([backup-restore.md](operations/backup-restore.md#restoring-one-tenant)) |
| `upgrade-check` | before or after an upgrade: the image's version, the database's migration and the ones `migrate` would apply, a revision this image does not know (an older image on a newer database: do not run it), and the modules this image loads with the module interface version |
| `support-bundle [--out FILE]` | for whoever helps you: versions, Python and platform, every setting with secrets as `<set>`/`<unset>`, e-mail addresses and lists of them redacted, URLs without credentials or query; `upgrade-check`, the offline `doctor`; and per tenant the number of failed config syncs and mails in the last 7 days and of failing audit forwardings (counts and times only, never the error text, which can name a repository or a person). Read it before you send it |
| `doctor [--offline]` | whether the installation can work: the database answers, row-level security applies to the role, the role is the app role (not the owner), the migrations match the image; the telemetry store answers; the mail transport (SMTP: a connection to the server); the login providers configured (your OIDC provider: its discovery answers); the required secrets and the KEK. `--offline` skips the mail server and the OIDC provider. `ok`, `warn` (works, look at it) or `fail` per line |

| `status-report [--dry-run]` | the opt-in status report to Devleaps ([Status report](#status-report-tempa-346)): `--dry-run` prints exactly the JSON tempa-api would send (and says on stderr whether reporting is on); without it, sends one now, refused (2) when reporting is off |

A fresh self-hosted installation: `tempa-admin init-secrets --out tempa.env`, put the values in the secret
store, `tempa-admin migrate` (as the owner), start tempa-api, `tempa-admin doctor`, then `tempa-admin
bootstrap-owner you@example.com`, and open the link.

## Status report (TEMPA-346)

An installation that Devleaps operates (Tempa Private under an Operate contract) can report its version and
health to Devleaps once a day, so Devleaps sees the whole fleet without signing in to each one. **It is off by
default** and nothing is sent until both variables are set; the Operate contract gives the values:

| Variable | What |
|----------|------|
| `TEMPA_STATUS_REPORT_URL` | where the report goes: Devleaps' `https://<tempa cloud host>/v1/fleet/status-reports` (https; http only for localhost) |
| `TEMPA_STATUS_REPORT_TOKEN` | this installation's own token, issued by Devleaps' operators (a secret: put it in the secret store) |

One without the other, or a URL that is not https, stops tempa-api from starting. With both, every replica sends
a report a few minutes after it starts (a random 1 to 15 minutes, so a fleet restarted at once spreads out) and
then once a day (give or take an hour). A failed send is one warning line in the log (`tempa_api.status_report`),
never the token; the next day's report tries again. Turn it off by removing the variables.

**Exactly what is sent** (`api/tempa_api/status_report.py`, a test holds this table and the code equal):

| Field | What |
|-------|------|
| `format` | `tempa.status-report/1` |
| `installation_id` | a random UUID made once for this installation (table `installation`, migration 0066); it names no customer, tenant or host |
| `version` | tempa-api's version (`TEMPA_VERSION`, the image tag) |
| `edition` | `community`, `enterprise` or `cloud`, as discovery reports it |
| `modules` | the active modules with their versions and licence states (`[{"id": "evidence", "version": "1.0.0", "licence": "active"}]`) |
| `licence` | the licence file's state (`none`, `valid`, `grace`, `expired`, ...) and its expiry and grace dates, as discovery shows them; never the licence's id, customer or developer count |
| `health` | the `/readyz` checks as booleans (`{"database": true}`) |
| `migrations` | the database's core migration, the one this image expects, and whether they match |
| `telemetry_store` | the telemetry store's kind: `postgres`, `clickhouse`, `none` or `null` |
| `developers_30d` | how many people had a device seen in the last 30 days, over every tenant: a number only |
| `sent_at` | when the report was made (UTC) |

Never sent: content, names, e-mail addresses, tenants, nodes, repositories, config, policies, decisions,
telemetry, settings or secrets. `tempa-admin status-report --dry-run` prints the report the installation would send now.

**Devleaps' side** is part of Tempa Cloud (the `cloud` module, `modules/cloud/tempa_cloud/fleet.py`), not the open
core: a Community or Private installation does not receive reports.

1. **Add the installation** in the operator console, **Fleet** (`/operator/installations`): a key such as
   `acme-prd` and a name. The token is shown once; put it in the customer's secret store as
   `TEMPA_STATUS_REPORT_TOKEN` (Devleaps keeps only its SHA-256). Audited as `installation.create`.
2. The fleet view lists every installation with its last report: version, edition, modules, health (every
   `/readyz` check true and the migrations up to date), developers, and **stale** when no report arrived for
   48 hours (down, cannot reach Devleaps, or reporting switched off). The MCP tool `list_installations` reads
   the same (`GET /v1/operator/installations`).
3. **New token** replaces the old one at once (`installation.token`); **Revoke** stops accepting the
   installation's reports and keeps its history (`installation.revoke`, MCP `revoke_installation`). A token is
   never issued through an MCP tool: its value must not reach a model's context.

The endpoint (`POST /v1/fleet/status-reports`, bearer token) keeps only the fields above (anything else in the
body is dropped), takes one report a minute per installation (429 after that), and deletes an installation's
reports older than 90 days when its next one arrives. The tables `cloud_installations` and
`cloud_status_reports` are the cloud module's own (migration `cloud_0001`, version table
`alembic_version_cloud`), system-only like `incidents`.

## ClickHouse in the cluster

- **Both environments** of the reference setup run ClickHouse in the cluster: the `tempa-clickhouse`
  StatefulSet (`clickhouse/clickhouse-server:26.8.28.14`, the version compose runs) on a persistent volume with
  the `Retain` reclaim policy, defined in the GitOps repo's `clickhouse.yaml`. A managed ClickHouse works the
  same way for Tempa (the users, `views.sql` and the order of the steps below); only the server's
  configuration is then the provider's. Staging holds test telemetry only.
- Users: `tempa_writer` (the collector; administrator, from `clickhouse-users.xml` with its password from the
  environment) and `tempa_reader` (tempa-api's KPI reads; created by the StatefulSet's postStart hook, granted
  `SELECT` and bound to a tenant by the row policies in `views.sql`). Both passwords are generated in the
  cluster (`tempa-clickhouse-users`). The least-privilege split (a collector user that only creates and
  inserts into `otel_*`, a deleter for tenant deletions) is in
  [deploy-hardening.md](operations/deploy-hardening.md#clickhouse-users) (TEMPA-174), not applied yet.
- `views.sql` is applied by the `tempa-clickhouse-views` PostSync Job after every Argo CD sync, once the
  collector has created its tables, so a change reaches a cluster by changing its copy in the GitOps repo.

### Files copied into the deploy repo

These files are copied by hand into the GitOps repo, for **every** environment (for example into
`<env>/applications/tempa/manifests/`). When you change one here, change the copies in the same release,
staging first (`cmp` should show no difference):

| Here | In the GitOps repo | Applied by |
|------|-----------|------------|
| `deploy/clickhouse/views.sql` | `clickhouse-views.sql` (ConfigMap `tempa-clickhouse-views`) | the `tempa-clickhouse-views` PostSync Job |
| `deploy/otel-collector/config.yaml` | `otel-collector-config.yaml` | the collector Deployment |

`clickhouse-config.xml` and `clickhouse-users.xml` live only in the GitOps repo. They need nothing for Tempa
beyond the image defaults, with one rule: **keep `SQL_` in `custom_settings_prefixes`** (the image's default
`config.xml` has it; a `config.d` override must not remove it). The tenant row policies read the
custom setting `SQL_tempa_tenant`; without the prefix every KPI query fails. Do not make `tempa_reader`
`readonly = 1` either: a read-only user may not set `SQL_tempa_tenant` (`readonly = 2` would do).

**Order for a new view that tempa-api reads** (such as `sessions_since`): copy `views.sql` first (staging,
then production), check the PostSync Job ran, then release tempa-api. The views only add; an older tempa-api keeps working
with the new ones, while a newer tempa-api's queries fail (503) until its views exist.

**Order for a views change that tightens access** (TEMPA-054's row policies): release tempa-api first (it
sends `SQL_tempa_tenant`, which an older `views.sql` simply ignores), then copy `views.sql`. The other way
round, the old tempa-api's KPI queries see no rows (closed, not open) until the new image is out.

### ClickHouse rollups

`views.sql` creates two rollup tables and the materialized views that fill them at ingest (#674,
[telemetry.md](telemetry.md#rollups)): `rollup_session_days` (four materialized views
`rollup_session_days_logs`, `_metrics`, `_histograms`, `_agent_turns`) and `rollup_decision_days`
(`rollup_decision_days_logs`), and the views `sessions_rollup_since` and `tempa_decisions_between` that
tempa-api reads. The asks report (#679, [telemetry.md](telemetry.md#asks-679)) adds `rollup_ask_calls` and
`rollup_answer_calls` (`rollup_ask_calls_logs`, `rollup_answer_calls_logs_v2`) and the view `tempa_asks_between`;
they follow the same steps below (apply, then backfill once on a later day). Tables and materialized views are `IF NOT EXISTS`: the PostSync Job re-applies `views.sql` on
every sync without touching them or their rows, and never backfills.

A materialized view only sees rows inserted after it was created. On an installation with telemetry from before,
and per environment, staging first:

1. **Views first.** Copy `deploy/clickhouse/views.sql` to the environment's `clickhouse-views.sql` in the
   GitOps repo and let the PostSync Job apply it. From then on every insert also lands in the rollups. The tempa-api image
   that is running does not read them yet, so nothing changes for it.
2. **The deleter's grant.** `clickhouse-users.xml` (GitOps repo, both environments) grants `tempa_deleter`
   `ALTER DELETE ON tempa.otel_*` only. Add `<query>GRANT ALTER DELETE ON tempa.rollup_*</query>` next to it,
   or tenant deletions stop at the rollups (the raw rows are deleted first; the deletion stays pending in
   `telemetry_deletions` and the retention purge logs a failure for the rollups every run).
3. **Backfill, once, on a later day.** On a day after the one the Job first created the rollups (check with
   `SELECT metadata_modification_time FROM system.tables WHERE database = 'tempa' AND name =
   'rollup_session_days'`), and not around midnight, run the backfill as the administrator:

   ```sh
   kubectl -n tempa exec -i tempa-clickhouse-0 -- sh -c \
     'clickhouse-client --user tempa_admin --password "$CLICKHOUSE_ADMIN_PASSWORD" --database tempa --multiquery' \
     < deploy/clickhouse/backfill-rollups.sql
   ```

   (the administrator's password is in the server pod's environment, as `clickhouse-users.xml` reads it).

   It deletes the rollups' rows of every day before today and adds those days up again from the raw tables,
   with the materialized views' own SELECTs; today stays as the materialized views wrote it (the whole day came
   in after they were created). It reads the whole retention once: for a few months of telemetry of a team that
   is seconds. Running it again is safe (it recomputes the same days). Check:
   `SELECT count() FROM rollup_session_days` is not 0, and on staging compare a KPI with and without the rollup
   (`active_use` against the same SQL on `sessions_since`, as `tests/integration/test_rollups.py` does).
4. **Then the image.** Release the tempa-api that reads the rollups. Before the backfill its KPIs would count
   only the days since step 1.

To change a materialized view's SELECT later: give it a new name in `views.sql` and drop the old one right
before it (`DROP VIEW IF EXISTS <old name>;`, listed in `RETIRED_VIEWS` in `tests/test_telemetry_deploy.py`),
so the PostSync Job replaces it on the next sync and stays idempotent; move its `REVOKE` to the new name.
Change `backfill-rollups.sql` with it (a unit test checks it repeats every materialized view's SELECT) and run
the backfill again on a later day: the rows the old definition wrote before today are recomputed then, and the
day of the switch is whole in the rollup only from the next day's backfill on.

**#679 follow-up: `rollup_answer_calls_logs` became `rollup_answer_calls_logs_v2`.** The first definition kept
Claude Code's `tool_decision` with `source` hook (a hook's own decision, Tempa's among them) as a developer's
answer. Deploy as usual: copy `views.sql` to `clickhouse-views.sql` in the GitOps repo, staging then
production; the PostSync Job
drops the old materialized view and creates the new one (answers that arrive in the moment between the two are
not in the rollup). Then, on a later day and per environment, re-run `backfill-rollups.sql` (step 3 above): it
recomputes every day before today without the hook decisions. tempa-api needs no new image.

### Where a screen's time goes

The routes behind Insights, the work board, the evidence report and Guardrails (`/v1/kpis/*`, `/v1/overview`,
`/v1/work/*`, `/v1/tenant/evidence-report`, `/v1/guardrails`) answer with a `Server-Timing` header (#674):
`total` (the whole answer in tempa-api) and one `chN` entry per ClickHouse query with its time in milliseconds
and, in `desc`, its name (the `-- kpi:` or `-- query:` header of its SQL file) and the rows ClickHouse read
(`X-ClickHouse-Summary`), or `cached` for an answer from the one-minute cache. The browser's network panel
shows it. tempa-api also logs one line per query (logger `tempa_api.timing`, INFO):

```text
clickhouse_query name=active_use ms=412.3 read_rows=182340 read_bytes=9123456 cached=false tenant=acme route=/v1/kpis/active_use
```

tempa-web logs every timed call it makes on the server as one JSON line (`console.info`):
`{"event":"tempa_api_timing","call":"kpi","status":200,"ms":431,"server_timing":"total;dur=420.1, ch1;…"}`.
Neither carries SQL, parameters or pseudonyms. To measure a page in production, open it and read the lines of the
tempa-api and tempa-web pods for the same minute (`kubectl logs … | grep -E 'clickhouse_query|tempa_api_timing'`).

## Migrations

`alembic upgrade head` runs in the `migrate` initContainer of every new tempa-api pod, from the same image.
A failing migration leaves the pod in `Init:CrashLoopBackOff` and the previous pod keeps serving. Read the
initContainer logs in the Argo CD UI or with `kubectl -n tempa logs <pod> -c migrate`.

- **One upgrade at a time.** With several replicas, every new pod's initContainer runs the upgrade. The upgrade
  holds a Postgres session-level advisory lock (`migrations/env.py`, `MIGRATION_LOCK`) from before alembic
  reads the current revision until it is done, so a second upgrade waits, then finds the schema at head and
  does nothing (it still grants the app role again, which is harmless). A killed initContainer drops its
  connection and with it the lock. An upgrade that waits longer than expected is waiting for another one:
  `SELECT pid, granted FROM pg_locks WHERE locktype = 'advisory' AND objid = 2117771744` (0x7E3AA1E0).

- The first migration runs `CREATE EXTENSION IF NOT EXISTS ltree`. The common managed Postgres services
  (for example Scaleway RDB, Amazon RDS and Azure Database for PostgreSQL) support `ltree` and it is a trusted
  extension (PostgreSQL 13+), so the database owner Terraform creates may install it. If it fails with a
  permission error, create it once as an admin user (in the provider's console, or allow-list the extension
  where the service asks for that) and roll the pod.
- **Two roles** (TEMPA-172, [Database roles](#database-roles-tempa-172)): the migrations run as the schema
  owner, tempa-api connects as `TEMPA_DB_APP_ROLE`, which only reads and writes rows. With
  `TEMPA_DB_APP_ROLE` set on the `migrate` initContainer, every `alembic upgrade` ends by granting that role
  (`tempa_grant_app_role`, migration 0044), so a table a new migration adds is reachable at once. `audit_log`
  stays append-only through its triggers (every role, the owner included), the app role's grants (`SELECT,
  INSERT` only) and the hash chain.
- Migrations must stay backward compatible with the previous release (expand, then contract in a later
  release), because the old pod keeps serving while the new one migrates, and because image rollback does
  not run downgrades. Migration 0005 is the exception: once it commits, the old pod (which sets no tenant)
  sees empty tenant tables until the new pod is ready, a few seconds with one replica.
- Migrations run in the **system context** (`migrations/env.py`), so a data-rewriting migration sees every
  tenant's rows despite row-level security (next section). Statements outside alembic (a `psql` session as
  the owner) see nothing until they `SELECT set_config('tempa.system', 'on', true)` inside their transaction.

## Running several replicas

tempa-api and tempa-web may run with two or more replicas each (production: at least two, so a node drain or a
rollout never takes Tempa down). Neither needs session affinity: every request may land on any replica.

### What is shared, what is per replica

| Component | With several replicas |
|-----------|-----------------------|
| Migrations (`migrate` initContainer) | **Safe**: one upgrade at a time on an advisory lock ([Migrations](#migrations)); the second finds nothing to do |
| Config catch-up loop and webhook ingest | **Safe**: every replica polls; a per-tenant `pg_try_advisory_xact_lock` lets one ingest a head, a known version is skipped. A webhook is handled by the replica it reaches |
| Verified domains recheck | **Safe**: due domains are claimed with `FOR UPDATE SKIP LOCKED` and their `checked_at` moved, so each is checked once per period |
| Library update proposals | **Safe**: each subscription row is locked while it is looked at, never a second open proposal |
| Usage metering | **Safe**: idempotent upserts of the same values; replicas may repeat the work (ClickHouse reads ×N) |
| Billing seats | **Safe**: the month's report row is claimed with an insert-or-update before Stripe is called, plus Stripe idempotency keys |
| Dunning and plan changes (hourly) | **Safe**: each tenant's billing row is claimed with `FOR UPDATE SKIP LOCKED`, so one replica takes a step, calls Stripe and audits it; the other skips the tenant until its next run |
| Stripe webhooks | **Safe**: each event id is claimed in `billing_events` |
| Audit forwarding | **Safe**: the tenant's forwarding row is locked with `SKIP LOCKED` per batch; the cursor moves in the same transaction |
| Notifications (TEMPA-279) | **Safe**: events and pending mails are claimed with `FOR UPDATE SKIP LOCKED`, digests and alerts written under a per-tenant advisory lock, and each mail is unique per kind, subject, period and person ([Notifications](#notifications-migration-0060-tempa-279)) |
| Telemetry deletions | **Safe**: run by an operator, not a loop; a ClickHouse delete is idempotent |
| MCP server at `/mcp` | **Safe, no affinity**: streamable HTTP in stateless mode with JSON answers (`stateless_http=True`): no `Mcp-Session-Id`, no server-side session, every call authenticated on its own. MCP OAuth clients, grants and refresh tokens are in Postgres |
| Sign-in flows | **Safe, no affinity**: Google, GitHub and Entra sign-ins keep their state, nonce and PKCE verifier in a signed cookie (`TEMPA_TOKEN_SECRET`, the same on every replica); the device flow (including its `slow_down` interval), e-mail links and codes (with their wrong-code counts) and signups are in Postgres; user access and refresh tokens are signed, not stored. Refreshes that reach two replicas at once are serialised by a row lock, and the second gets the grace answer (`TEMPA_REFRESH_GRACE_SECONDS`, 20; docs/auth.md "Refresh grace window") |
| Rate limits (TEMPA-056) | **Approximate**: the token buckets are per process, so every limit is up to N times as loose with N replicas. Limits counted in Postgres are exact: the e-mail sign-in's wrong codes, the signup allowance and cap |
| Login code reuse (tempa-web's one-time code) | **Approximate**: spent codes are remembered per replica, so within its 60 seconds a code could be redeemed once per replica; redeeming also needs the PKCE verifier only tempa-web's server holds |
| Caches: tenant status for ingest (30 s), limit overrides (60 s), public status (15 s) | **Approximate**: an operator's change applies at once on the replica that served it and within the TTL on the others |
| Caches keyed by content: compiled policies per config version, validated drafts per bundle, login providers, Graph and GitHub tokens | **Safe**: each replica fills its own; a token is fetched once per replica |
| Operator console: sync results and 429 counters | **Per replica**: the page names the replica that answered ([Operator console](#operator-console-tempa-057)); what was published is in Postgres |
| Background tasks after a response (webhook ingest, sign-in mail) | **Safe**: they run on the replica that took the request; one killed mid-way is covered by the catch-up loop, or the person asks for another mail |
| tempa-web | **Safe, no affinity**: the session and its tokens are HMAC-signed cookies (`TEMPA_WEB_SESSION_SECRET`, the same on every replica), the sign-in's state and PKCE verifier are httpOnly cookies; no server actions and no in-memory state. During the seconds of a rollout a browser may get a page from the new version and ask the old one for its scripts; a reload fixes that |

### What the manifests set

For `deployment-api.yaml` and `deployment-web.yaml`, in staging and production (staging may keep one replica
of each):

- `replicas: 2` (or more).
- A rolling update that never goes below the replica count while the new pod migrates and warms up:

  ```yaml
  strategy:
    type: RollingUpdate
    rollingUpdate: { maxSurge: 1, maxUnavailable: 0 }
  ```

- Spread over nodes, so one node going away leaves a replica serving:

  ```yaml
  topologySpreadConstraints:
    - maxSkew: 1
      topologyKey: kubernetes.io/hostname
      whenUnsatisfiable: ScheduleAnyway
      labelSelector: { matchLabels: { app: tempa-api } }   # tempa-web: app: tempa-web
  ```

- A PodDisruptionBudget per Deployment, so a node drain evicts one replica at a time:

  ```yaml
  apiVersion: policy/v1
  kind: PodDisruptionBudget
  metadata: { name: tempa-api }   # and tempa-web
  spec:
    minAvailable: 1
    selector: { matchLabels: { app: tempa-api } }
  ```

- No session affinity on the Service or the Traefik ingress (not for `/mcp` either).
- Resources stay per pod. The database sees one connection pool per replica (SQLAlchemy's default: 5, plus
  up to 10 overflow), plus the initContainer's one connection during a rollout; check the instance's
  connection limit before going past three replicas.

## Database roles (TEMPA-172)

tempa-api must not be able to change the schema (threat model T-DB-9): a SQL injection or a compromised pod
connected as the owner could switch off row-level security or drop the audit triggers. So there are two
roles:

| Role | Who uses it | May |
|------|-------------|-----|
| the owner (today's `<vault>/psql` user) | the `migrate` initContainer, manual maintenance, `pg_dump` | everything on the schema |
| `tempa_app` (`<vault>/psql-app`) | the tempa-api container | `SELECT, INSERT, UPDATE, DELETE` on every table, `SELECT, INSERT` on `audit_log`, `SELECT` on `alembic_version`, the sequences; nothing else (not the audit purge, TEMPA-227: that is the [owner's job](#audit-purge-job-tempa-227)) |

Migration 0044 creates `tempa_grant_app_role(role)`, which grants exactly that, idempotently, and refuses a
role that is missing, a superuser, `BYPASSRLS` or (a member of) the owner. It creates no role and no password.
Every `alembic upgrade` with `TEMPA_DB_APP_ROLE` set calls it again (`migrations/env.py`).

CONNECT on the database is not part of the schema, and some managed services revoke it for a user without
privileges (Scaleway RDB's `none` privilege, for example), which leaves
tempa-api failing with `permission denied for database "tempa"` / `User does not have CONNECT privilege`. So
the same step also runs `GRANT CONNECT ON DATABASE <current database> TO <role>` (`tempa_api/db/app_role.py`),
in a savepoint. It works when the migrating role may grant it: the database owner, or a role holding
`CONNECT WITH GRANT OPTION`. When it may not, the upgrade still succeeds and the initContainer logs a warning:

```text
WARNI [tempa_api.db.app_role] Role tempa_app may not connect to database tempa: nothing was granted. The
migrations run as tempa, which does not hold CONNECT WITH GRANT OPTION; the database owner is <owner>. As the
owner: GRANT CONNECT ON DATABASE tempa TO tempa_app (docs/operations.md, Database roles).
```

"nothing was granted" means the migrating role holds CONNECT without the grant option (Postgres then grants
nothing, with only a notice); "the grant failed (SQLSTATE 42501 ...)" means it holds no right on the database
at all. Either way the fix is step 2 below, as the owner the warning names.

**Human steps, staging first, then production** (nothing here is done by the release itself):

1. **Infrastructure PR** (your infrastructure repo): a second database user on the tempa Postgres instance,
   `tempa_app`, not an administrator, with a generated password and no privileges of its own on the `tempa`
   database (the migration gives the grants; a provider's ready-made read-write privilege may add more than
   tempa-api needs). On Scaleway RDB, for example: a `scaleway_rdb_user` with `is_admin = false` and a
   `scaleway_rdb_privilege` with `permission = "none"`. Write its credentials to a new vault `<vault>/psql-app` with the same shape
   as `psql` (`{host, port, username, password, database}`). Read the plan: it must create the user and the
   vault only, and touch neither the instance, the database nor the owner user.
2. **Check `CONNECT`** (only the fallback, once step 3 has run): the migrations grant it themselves when the
   migrating role may (above). Look for the `tempa_api.db.app_role` warning in the `migrate` initContainer's log; without it,
   there is nothing to do. With it, as the database owner it names, `GRANT CONNECT ON DATABASE tempa TO
   tempa_app;` (with a second person, after a `pg_dump -Fc`), and check with
   `SELECT has_database_privilege('tempa_app', 'tempa', 'CONNECT');`.
3. **GitOps PR, step one** (staging): in `deployment-api.yaml`, on the `migrate` initContainer only, add
   `- { name: TEMPA_DB_APP_ROLE, value: tempa_app }`. Merge, let
   the pod roll. The initContainer's log ends with the upgrade; `tempa_app` now has its grants, tempa-api still
   connects as the owner (`GET /v1/operator/health`: `"db_role": "owner"`).
4. **GitOps PR, step two** (staging): an `ExternalSecret` `tempa-db-app` like `tempa-db` but from
   `path:<vault>/psql-app`, and the `api` container's `TEMPA_DATABASE_URL` from `tempa-db-app` instead of
   `tempa-db` (the initContainer keeps `tempa-db`). Merge, then check the operator console's health (`GET /v1/operator/health`)
   shows `"rls": "enforced"` and `"db_role": "app"`, sign in to tempa-web, open the tree, the audit log and the
   operator console, run `tempa sync`, and read the pod logs for `permission denied`.
5. **Production**: the same two PRs once staging has run clean for a day.

**Rollback**: point the `api` container back at `tempa-db` (the owner); nothing in the schema changes. A
future job that needs the schema (a manual migration, `pg_dump`) uses the owner's URL, never the app's.

## Audit purge job (TEMPA-227)

Deleting a tenant leaves its audit log and its `tenants` row (status `deleting`). The purge job erases them:

```sh
python -m tempa_api.audit purge [--min-age-hours 24] [--home <tenant>]   # TEMPA_DATABASE_URL = the owner's
```

It calls `purge_deleted_tenants(min_age)` (migration 0053), which for every tenant `deleting` for at least the
minimum age erases its audit log through `purge_tenant_audit_log` and deletes its `tenants` row, and records a
`tenant.audit_purge` entry (tenant id, row count) in the home tenant. A tenant whose other rows are still there
(a delete that did not finish, or a live tenant marked `deleting` by mistake) is skipped with nothing erased:
the job prints it and exits 1; finish the delete (`DELETE /v1/operator/tenants/<id>`) or reactivate the
tenant. Only the schema owner may run the function; tempa-api's role (`tempa_app`) has no `EXECUTE` on it and
no `DELETE` on `audit_log`, and the trigger refuses a delete outside `purge_tenant_audit_log` even for the owner.
`tenants.status_changed_at` is stamped by a trigger, so the minimum age cannot be shortened by tempa-api.

It runs as a daily CronJob with the owner's credentials (`tempa-db`, like the `migrate` initContainer), never
with `tempa-db-app`: [deploy-hardening.md](operations/deploy-hardening.md#audit-purge-cronjob). Until it is
deployed, run the command by hand from a tempa-api pod with the owner's URL after a tenant was deleted (a second
person, after `pg_dump -Fc`).

## Row-level security (TEMPA-051)

Every table holding tenant data has `ENABLE` and `FORCE ROW LEVEL SECURITY` and one policy,
`tenant_isolation`. `FORCE` matters while tempa-api connects as the table owner, which bypasses RLS without
it. Superusers and roles with `BYPASSRLS` bypass it regardless; `GET /v1/operator/health` (operators; `/readyz` only with `TEMPA_READYZ_DETAILS`, TEMPA-232) answers `"rls": "enforced"` when
the policies apply to tempa-api's role and `"bypassed"` when they do not, and `"db_role": "app"` or `"owner"`
(TEMPA-172): an owner could `ALTER TABLE ... DISABLE ROW LEVEL SECURITY`. Check both after a role change at your
database provider. The local docker compose stack and the test suite connect as a separate app role, like a
production installation once [Database roles](#database-roles-tempa-172) is done.

How the tenant and system contexts work, and how to debug empty results, is in
[auth.md](auth.md#row-level-security-the-database-keeps-tenants-apart). For a manual query as the owner:

```sql
BEGIN;
SELECT set_config('tempa.tenant_id', 'acme', true);       -- one tenant, as a request sees it
-- or: SELECT set_config('tempa.system', 'on', true);     -- every tenant (trusted maintenance only)
SELECT count(*) FROM devices;
COMMIT;
```

**Migration 0005** (the first release with RLS) re-chains the audit log per tenant and enables the policies.
With a single tenant in the log no audit row changes. It refuses to run on a broken chain
(investigate with `python -m tempa_api.audit verify` first). Rolling the image back to a release before 0005
keeps working: the old code does not set a tenant, so **downgrade first** (`alembic downgrade 0004`, as the
owner, from the new image), which drops the policies and re-chains the log into one global chain, then roll
the image back. Rolling back the image without the downgrade leaves every tenant table empty for the old
release.

## Accounts and identities: migration 0007

Migration 0007 (TEMPA-060, [auth.md](auth.md#accounts-identities-and-memberships)) adds the global `accounts`
and `identities` tables with their row-level security policies and `users.account_id`, and backfills them:
one account per person and an identity per existing user, `entra` / `<directory>/<oid>` for Entra users. The
directory comes from `TEMPA_ENTRA_TENANT_ID` for the home tenant (`TEMPA_TENANT_ID`) and from
`entra_tenant_ids` in the other tenants' settings, so run it with the same environment as tempa-api (the
`migrate` initContainer has it). A user whose tenant has no or several directories gets an account without an
identity; its next sign-in adds the identity. Backfilled e-mails are not verified (they never link).

It is expand-only: the previous release keeps working while the new pod migrates (it still finds users by
`users.subject`, which stays and is still written; users it creates have no account until their next sign-in
through the new release). Rolling the image back needs no downgrade. `alembic downgrade` to the previous
revision drops both tables and the column; the accounts are rebuilt from the users on the next upgrade, but
identities added by sign-ins since (and their last login times) are lost. A later release makes
`users.account_id` required and drops `users.subject`.

## Tenant settings: migration 0008

Migration 0008 (TEMPA-052, [config.md](config.md#tenant-settings)) adds `tenants.platform_settings` and moves
the Entra directory claims (`entra_tenant_ids`) there from `tenants.settings`, which from now on holds only
what the config repo owns. Nothing else is written: the home tenant keeps running on its environment variables
(`TEMPA_CONFIG_*`, `TEMPA_MCP_URLS`, `TEMPA_BOOTSTRAP_ADMINS`), so **no deploy change is needed** in
any environment. Check after the rollout with `GET /v1/tenant/settings` as a platform owner: every `sources` value
is `environment` or `default`.

- **During the rollout and after an image rollback** the previous release looks for directory claims in
  `tenants.settings` and finds none, so sign-ins from a directory another tenant claims get 403 until the new
  pod serves. The home tenant's own directory (`TEMPA_ENTRA_TENANT_ID`) is unaffected, so an installation
  whose tenants claim no other directories sees no difference. To roll the image back with claims in place, `alembic downgrade 0007` first: it moves
  them back and drops the column (other platform keys are lost; the home tenant falls back to its environment).
- **Moving the home tenant off its environment** (TEMPA-058): `PATCH /v1/tenant/settings` with the same values,
  check `sources` says `tenant`, then remove the variables from `deployment-api.yaml`. Clearing a key
  (`null`) falls back to the variable again, as long as it is set.
- **A second tenant** has a config source with credentials of its own (TEMPA-079): any Git URL with its
  deploy key or token, or a GitHub repo with its own `git_token`. The installation's `TEMPA_GITHUB_TOKEN` and
  `TEMPA_GITHUB_WEBHOOK_SECRET` are only ever used for the home tenant; a `github` source without the
  tenant's own token is refused (422) and, stored with SQL, skipped (warning *"tenant … has a config source but
  no Git credentials of its own; not synced"*). Its Entra directories are assigned by the operator when creating it
  ([Tenant lifecycle](#tenant-lifecycle-tempa-055)) and changed later in the operator console
  ([Operator console](#operator-console-tempa-057)).

## Rate limits (TEMPA-056)

One noisy tenant, device or script must not slow Tempa down for everyone else. tempa-api limits its busy
endpoints with token buckets (`api/tempa_api/ratelimit.py`): each bucket holds one minute's worth of requests
and refills continuously, so a burst up to the limit passes and a steady stream above it does not. A request
that does not fit is answered **429 Too Many Requests with `Retry-After`** (seconds) and does no work.

| Limit | Endpoint | Per | Default (per minute) | Environment variable |
|-------|----------|-----|----------------------|----------------------|
| `decide` | `POST /v1/decide` | tenant | 12000 | `TEMPA_LIMIT_DECIDE_PER_MINUTE` |
| `decide_device` | `POST /v1/decide` | device | 600 | `TEMPA_LIMIT_DECIDE_DEVICE_PER_MINUTE` |
| `profile` | `GET /v1/profile` | tenant | 3000 | `TEMPA_LIMIT_PROFILE_PER_MINUTE` |
| `profile_device` | `GET /v1/profile` | device | 60 | `TEMPA_LIMIT_PROFILE_DEVICE_PER_MINUTE` |
| `heartbeat` | `POST /v1/heartbeat` | tenant | 3000 | `TEMPA_LIMIT_HEARTBEAT_PER_MINUTE` |
| `mcp` | tool calls on the Tempa MCP server `/mcp` | tenant | 600 | `TEMPA_LIMIT_MCP_PER_MINUTE` |
| `mcp_session` | `POST /v1/mcp/session` | tenant | 1200 | `TEMPA_LIMIT_MCP_SESSION_PER_MINUTE` |
| `config_upload` | `POST /v1/config/uploads` (a config package, TEMPA-082; counted after the role check) | tenant | 10 | `TEMPA_LIMIT_CONFIG_UPLOAD_PER_MINUTE` |
| `config_webhook` | `POST /v1/config/source/webhook/{tenant}` (push webhooks, TEMPA-081; verified deliveries only, TEMPA-231) | tenant | 60 | `TEMPA_LIMIT_CONFIG_WEBHOOK_PER_MINUTE` |
| `webhook_ip` | every webhook (`/v1/config/webhook`, `/v1/config/source/webhook/{tenant}`, `/v1/config/github-app/webhook`), verified or not, before any lookup (TEMPA-231) | client address | 300 | `TEMPA_LIMIT_WEBHOOK_IP_PER_MINUTE` |
| `ingest` | `POST /v1/otlp/v1/{logs,metrics}` (records, not requests) | tenant | 20000 | `TEMPA_TELEMETRY_INGEST_PER_MINUTE` ([telemetry.md](telemetry.md#ingest-quota)) |
| `device_code_ip` | `POST /v1/device/code` | client address | 60 | `TEMPA_LIMIT_DEVICE_CODE_IP_PER_MINUTE` |
| `device_token_ip` | `POST /v1/device/token` (polling and refresh) | client address | 600 | `TEMPA_LIMIT_DEVICE_TOKEN_IP_PER_MINUTE` |
| `device_page_ip` | `/device`, its form and `/device/callback` | client address | 120 | `TEMPA_LIMIT_DEVICE_PAGE_IP_PER_MINUTE` |
| `signin_ip` | Google and GitHub sign-in in the browser: `/v1/auth/{provider}/start` and `/callback`, `/v1/auth/choose` (TEMPA-062; not `/v1/auth/providers` and `/v1/auth/token`, which tempa-web's server calls for all its users); the e-mail sign-in's address form (`GET /v1/auth/email/start`) | client address | 120 | `TEMPA_LIMIT_SIGNIN_IP_PER_MINUTE` |
| `email_request_ip` | e-mail sign-in: asking for a link (`POST /v1/auth/email/start`, TEMPA-063) | client address | 10 | `TEMPA_LIMIT_EMAIL_REQUEST_IP_PER_MINUTE` |
| `email_request_address` | the same, per e-mail address asked for (whoever asks) | e-mail address | 3 | `TEMPA_LIMIT_EMAIL_REQUEST_ADDRESS_PER_MINUTE` |
| `email_code_ip` | e-mail sign-in: a code (`POST /v1/auth/email/code`) or a link (`GET /v1/auth/email/callback`) | client address | 30 | `TEMPA_LIMIT_EMAIL_CODE_IP_PER_MINUTE` |
| `email_code_address` | e-mail sign-in: a code, per e-mail address | e-mail address | 10 | `TEMPA_LIMIT_EMAIL_CODE_ADDRESS_PER_MINUTE` |
| `oauth_register_ip` | MCP OAuth: dynamic client registration (`POST /v1/oauth/register`, TEMPA-092) | client address | 10 | `TEMPA_LIMIT_OAUTH_REGISTER_IP_PER_MINUTE` |
| `oauth_token_ip` | MCP OAuth: `POST /v1/oauth/token` and `/v1/oauth/revoke` | client address | 120 | `TEMPA_LIMIT_OAUTH_TOKEN_IP_PER_MINUTE` |
| `signup_ip` | self-serve signup: the organisation form (`POST /v1/auth/signup`, TEMPA-105) | client address | 3 | `TEMPA_LIMIT_SIGNUP_IP_PER_MINUTE` |
| `signup_check_ip` | self-serve signup: tenant id checks (`GET /v1/signup/check`) | client address | 60 | `TEMPA_LIMIT_SIGNUP_CHECK_IP_PER_MINUTE` |
| `funnel_ip` | funnel analytics: page views counted (`POST /v1/funnel/visits`, TEMPA-108; tempa-web's server is one caller) | client address | 600 | `TEMPA_LIMIT_FUNNEL_IP_PER_MINUTE` |
| `contact_ip` | contact and demo requests (`POST /v1/contact`, TEMPA-109; tempa-web forwards the visitor's X-Forwarded-For) | client address | 3 | `TEMPA_LIMIT_CONTACT_IP_PER_MINUTE` |
| `github_app_bind_ip` | `POST /v1/config/github-app/bind` (TEMPA-228: each one exchanges an OAuth code and lists installations on GitHub) | client address | 10 | `TEMPA_LIMIT_GITHUB_APP_BIND_IP_PER_MINUTE` |

The MCP OAuth authorization page (`GET /v1/oauth/authorize`), its Microsoft sign-in (`/v1/auth/entra/start` and
`/callback`) and the consent (`POST /v1/auth/mcp/consent`) count against `signin_ip`.

`0` turns a limit off. A request to decide or profile must fit both its tenant's and its device's bucket, so
one device (a runaway agent loop) runs out long before its tenant does; a refused request takes nothing from
either. An MCP tool call counts once, on the REST call the tool makes for the caller (channel `mcp`);
tempa-web's own calls do not count.

**Tenant overrides.** The operator overrides the tenant and device limits of one tenant by name in its
platform settings (`limits` in `tenants.platform_settings`, TEMPA-052, [config.md](config.md#tenant-settings)),
for example for a large tenant:

```json
{"limits": {"decide_per_minute": 60000, "decide_device_per_minute": 1200, "ingest_per_minute": 100000}}
```

`limits` is an operator key like `entra_tenant_ids`: a tenant's platform owner sees it in
`GET /v1/tenant/settings` but `PATCH` refuses it (422), so no tenant raises its own limits. The operator sets
it in the operator console (the tenant's page, "Operator settings": one field per limit, empty keeps the
default) or with `PATCH /v1/operator/tenants/acme/settings {"limits": {...}}`
([Operator console](#operator-console-tempa-057)); an unknown limit name or a negative number is refused (422).

A malformed `limits` stored earlier counts as unset (the defaults). tempa-api reads the overrides at most once
a minute per tenant, so a change applies within a minute (on the replica that served the change, at once). `ingest_per_minute` travels in the telemetry token instead and
applies after the next token refresh (TEMPA-054's `telemetry.ingest_per_minute` in `tenants.settings` is still
read, but a config publish replaces that column since TEMPA-052, so use `limits`). The per-address limits have
no override.

**Client addresses.** The device flow is called before anyone is signed in, so its limits are per client
address: the `X-Forwarded-For` hop **`TEMPA_TRUSTED_PROXY_HOPS`** (default `1`, Traefik) from the right, never
the first hop, which the client writes itself. Without that
many hops (no proxy, as locally) it is the peer address. IPv6 addresses count per `/64`. The buckets are keyed
by a SHA-256 of the address (TEMPA-105), so the process holds no client addresses. This assumes Traefik
sees the real client address: if the cloud load balancer in front of it does not pass it on (proxy
protocol), every client shares the load balancer's address and these limits cap the endpoints as a whole,
which the defaults are sized to survive. Check it once in the api's logs before tightening them. A token poll
over its limit answers 429 with RFC 8628's `slow_down`, so every CLI version keeps polling, slower; the pages
answer a short HTML page.

**What developers notice.** Nothing blocks a session: over the decide limit the hook uses the cached
profile's offline rules and skips decide for `Retry-After`; over the profile limit the CLI keeps its cache
([hooks.md](hooks.md#rate-limits)); telemetry batches over the ingest quota are dropped.

**Logs.** A hit logs one line per bucket at most once a minute, on the `tempa_api.ratelimit` logger at
WARNING, with the limit, its scope and the tenant only (never the device, the person or the address), and the
number of requests refused since the previous line:

```
rate limit hit: limit=decide_device scope=device tenant=acme per_minute=600 retry_after=3 refused=41
```

The same fields are on the record as `rate_limit` for a structured log handler. tempa-api has no metrics
endpoint yet; the in-process totals since the replica started are in the operator console: per tenant in the
tenants table (429s) and per limit on the health page.

**Known limitation: one bucket set per replica.** The buckets live in each tempa-api process, so with several
replicas every limit is effectively multiplied by the number of replicas (at most: Traefik spreads requests
round robin, so a client usually meets every replica's bucket; see
[Running several replicas](#running-several-replicas)). A shared store (Postgres or Redis counters) is a
follow-up for when an exact limit matters more than a factor of two. The e-mail sign-in's lockouts
do not depend on it: 5 wrong codes lock a request and 20 wrong codes a day lock an address's codes, counted in
the database ([auth.md](auth.md#e-mail-link-and-code-tempa-063)). The per-address buckets are keyed by a hash
of the address.

## Memberships and invites: migration 0009

Migration 0009 (TEMPA-064, [auth.md](auth.md#managing-roles-in-tempa)) makes `members.source` part of the
primary key (a role can come from the config repo and be granted in Tempa at once), limits it to `config`,
`manual` and `demo`, and adds the tenant-scoped `invitations` table under forced row-level security. No data
is rewritten and **no deploy change is needed**: mail stays off (`TEMPA_MAIL_TRANSPORT=none`), so admins get
the invite link to share. The links are built from tempa-api's `TEMPA_WEB_URL` (already set for discovery;
check it is tempa-web's public URL).

- **During the rollout and after an image rollback** the previous release still reads and writes `members`
  as before; it never sees `invitations`. It does replace only `config` rows at sign-in, so manual roles stay.
- **Downgrade** (`alembic downgrade 0008`) drops `invitations` and the manual rows that duplicate a config
  role (the role stays, from config); other manual roles stay.
- **Personal data:** invitations hold an e-mail address and who invited; accepted, revoked and expired rows
  stay for the audit trail until the tenant is deleted.

## Verified domains: migration 0012

Migration 0012 (TEMPA-065, [auth.md](auth.md#verified-domains-and-joining-by-e-mail-domain)) adds two
tenant-scoped tables under forced row-level security: `tenant_domains` (a claimed e-mail domain, its TXT
token, status, join policy and default node; a partial unique index lets one tenant hold a domain as verified)
and `join_requests` (who joined or asked to join through a domain). Nothing existing is rewritten; every
tenant starts without domains, so nothing changes until a platform owner adds one.

- **DNS from the cluster.** "Verify now" and the periodic recheck look up `_tempa-verification.<domain>` TXT
  records with the resolver in the pod's `/etc/resolv.conf` (CoreDNS), or with `TEMPA_DNS_NAMESERVERS`
  (a JSON list of IP addresses, for example `["1.1.1.1","9.9.9.9"]`) when the cluster DNS should not be
  used for public names. Each lookup gives up after `TEMPA_DNS_TIMEOUT_SECONDS` (5); a failed lookup never
  verifies and never lapses a domain at once. Check from a pod:
  `kubectl -n <namespace> exec deploy/tempa-api -- python -c "import dns.resolver; print(dns.resolver.resolve('_tempa-verification.<domain>', 'TXT').rrset)"`.
- **The recheck** runs in every tempa-api replica, every hour, for verified domains not checked for
  `TEMPA_DOMAIN_RECHECK_HOURS` (24; 0 turns it off, then domains are only checked with "Verify now"). A
  replica claims due domains with `FOR UPDATE SKIP LOCKED`, so each is checked once per period. A domain
  whose record is gone becomes `lapsed` and the API log says `domain <d> of tenant <t> lapsed: ...`
  (WARNING); the tenant's audit log records `domain.lapse`.
- **During the rollout and after an image rollback** the previous release never reads the new tables; sign-ins
  through it simply do not join by domain.
- **Downgrade** (`alembic downgrade 0011`) drops both tables: claims,
  verifications and pending join requests are lost; roles people already got through a domain stay.
- **Personal data:** `join_requests` hold a person's e-mail address and who decided; they stay as the record
  of a join until the tenant is deleted (export and delete include both tables).

## E-mail sign-in: migration 0013

Migration 0013 (TEMPA-063, [auth.md](auth.md#e-mail-link-and-code-tempa-063)) adds `email_logins`: one row per
requested e-mail sign-in (the link token's SHA-256, the code's HMAC, wrong tries, expiry, when it was used). A
global table without a tenant, under forced row-level security with the `system_only` policy like
`identities`. Nothing existing changes; the table stays empty while mail is off.

- **Downgrade** (`alembic downgrade 0012`) drops the table: links and codes in flight stop working, people ask
  again.
- **Personal data:** the address in clear only for requests a mail was sent for, otherwise an HMAC of it (with
  `TEMPA_TOKEN_SECRET`); rows are deleted a day after they expire (on the next request), and never exported.

## Microsoft sign-in for any organisation (TEMPA-061)

Off until switched on: `TEMPA_ENTRA_MULTI_TENANT` (tempa-api) and `TEMPA_WEB_ENTRA_MULTI_TENANT` (tempa-web),
both default `false`, and then exactly as before. Behaviour and security rules: [auth.md](auth.md#microsoft-for-any-organisation-tempa-061).
No migration, no new secret.

**1. The app registration (a human, in your infrastructure repo).** The one `tempa` registration per
environment serves tempa-web and tempa-api alike, so "tempa-api and tempa-web" is one change per environment.
On the registration (with the Terraform `azuread` provider: `azuread_application`):

| Setting | Change |
|---------|--------|
| `sign_in_audience` | `AzureADMultipleOrgs` (was `AzureADMyOrg`) |
| `optional_claims` | add `id_token { name = "xms_edov" }`, `access_token { name = "email" }` and `access_token { name = "xms_edov" }`; the existing `email`, `preferred_username` and `groups` ID-token claims stay |

If the registration comes from a Terraform module shared with other apps, give the module inputs for both
(defaulting to `AzureADMyOrg` and no extra claims) so no other app changes, and set them for `tempa` only.

Unchanged: the redirect URIs (`/api/auth/callback`, `/device/callback`), the identifier URI
`api://<client-id>` and the scope `access_as_user` (an `api://` URI is allowed for multi-tenant apps),
`access_token_version = 2` (required for `AzureADMultipleOrgs`), the Graph permissions (`openid`, `profile`,
`email`, `offline_access`), `group_membership_claims = ["SecurityGroup"]` and `emit_as_roles`, and
`app_role_assignment_required = false`. `xms_edov` without the `email` claim in the same token means nothing to
Tempa, hence both on access tokens (tempa-web's API calls) and on ID tokens (the device page). In the Azure
portal the result reads: Authentication → Supported account types *"Accounts in any organizational directory
(Any Microsoft Entra ID tenant - Multitenant)"*; Token configuration → optional claims `email`, `xms_edov` on
ID and access tokens. Check the plan only touches the `azuread_application` of `tempa` (an in-place update).

**Groups across directories.** `groups` (and in ID tokens `roles`, `emit_as_roles`) carries the object ids of
the signing-in user's **own** directory's security groups. A customer directory's group ids map roles only in
the tenant that directory is assigned to, through that tenant's config; in any other tenant, and for a
directory assigned to nobody, they map nothing (auth.md). The 200-group overage applies per directory as
before. **Publisher verification** (an MPN id on the registration) is optional; without it customers' users
cannot consent themselves, so every customer directory needs admin consent (step 3).

**2. Switch it on (GitOps repo, staging first).** After the Terraform apply: `TEMPA_ENTRA_MULTI_TENANT=true` in
`deployment-api.yaml`, then `TEMPA_WEB_ENTRA_MULTI_TENANT=true` in `deployment-web.yaml` (the API first: a
tempa-web on the `organizations` authority in front of a single-directory API sends customers' tokens that the
API refuses). `TEMPA_ENTRA_TENANT_ID` stays your own directory: it is still the home tenant's and the
operators' directory. Check: a sign-in from your own directory still works (and is still an operator); a token of another
directory gets 403 *"… not part of a Tempa organisation yet"* instead of 401.

**3. Onboard a customer directory.** Create the tenant (or use an existing one), assign its directory id in the
operator console (tenant detail, *Operator settings*) if its people should map by groups, and send the
customer's global admin the **admin consent link** from the tenant detail (*Admin consent*):
`https://login.microsoftonline.com/<directory id>/adminconsent?client_id=<client id>&redirect_uri=<TEMPA_WEB_URL>/api/auth/callback`.
Without assigning the directory, its people still enter through an invite, or through a verified domain with
joining on when the `xms_edov` rule makes their e-mail verified.

**Rollback**: set both variables back to `false` (tempa-web first): only your own directory signs in again;
customer users keep their memberships for when it is on again. The Terraform change can stay; Tempa pins the
directory itself.

## Google and GitHub sign-in (TEMPA-062)

Off until configured: without the vault values the login pages show Microsoft only and the routes answer 404
([auth.md](auth.md#google-and-github-tempa-062)). No migration. Each environment gets its **own** Google client
and GitHub OAuth app (staging and production never share a secret). The redirect URI is tempa-api's, on the
public host (Traefik already routes `/v1/` to tempa-api):

| | staging | production |
|---|---|---|
| Google redirect URI | `https://tempa.staging.example.com/v1/auth/google/callback` | `https://tempa.example.com/v1/auth/google/callback` |
| GitHub callback URL | `https://tempa.staging.example.com/v1/auth/github/callback` | `https://tempa.example.com/v1/auth/github/callback` |

**Google** (Google Cloud console, a project of your organisation per environment, for example
`tempa-staging`):

1. *APIs & Services → OAuth consent screen* (Google Auth Platform → Branding/Audience): user type
   **External** (anyone with a Google account can try to sign in; Tempa decides who gets in), app name
   "Tempa", support e-mail, the home page `https://tempa[.staging].example.com`, authorised domain
   `example.com`. Scopes (Data access): `openid`, `.../auth/userinfo.email`, `.../auth/userinfo.profile`
   only; these are non-sensitive, so no verification review is needed. Publish the app ("In production"),
   or while testing add the test users.
2. *Credentials → Create credentials → OAuth client ID*: type **Web application**, name `tempa-api`,
   authorised redirect URI exactly the one in the table (no JavaScript origins needed).
3. Put the client id and secret in the vault `google-login` (`{client-id, client-secret}`).

**GitHub** (your organisation → Settings → Developer settings → **OAuth Apps** → New OAuth App; an OAuth
app, not a GitHub App):

1. Application name `Tempa (staging)` / `Tempa`, homepage `https://tempa[.staging].example.com`, **Authorization
   callback URL** exactly the one in the table. Leave "Enable Device Flow" off.
2. Generate a client secret. Tempa asks for the scopes `read:user user:email` at sign-in (no repository
   access) and uses PKCE.
3. Put the client id and secret in the vault `github-login` (`{client-id, client-secret}`).

**Deploy** (GitOps repo, `deployment-api.yaml` per environment): an `ExternalSecret` for each vault, mapped to
`TEMPA_GOOGLE_CLIENT_ID`/`TEMPA_GOOGLE_CLIENT_SECRET` and `TEMPA_GITHUB_CLIENT_ID`/`TEMPA_GITHUB_CLIENT_SECRET`
on tempa-api, marked optional like `github`. Set both keys of a provider or neither: tempa-api refuses to
start with half a configuration (*"set both TEMPA_GOOGLE_CLIENT_ID and TEMPA_GOOGLE_CLIENT_SECRET, or
neither"*), and a provider also needs `TEMPA_TOKEN_SECRET` (always set). tempa-web needs nothing new in the
clusters (`TEMPA_WEB_API_PUBLIC_URL` defaults to `TEMPA_WEB_URL`). Check: `curl https://<host>/v1/auth/providers`
lists the provider, and the login page shows its button.

**Local development** uses its own Google client or GitHub app (never staging's or production's) with the redirect URI
`http://127.0.0.1:8000/v1/auth/<provider>/callback`, tempa-api with `TEMPA_PUBLIC_URL=http://127.0.0.1:8000`
and `TEMPA_WEB_URL=http://127.0.0.1:3100`, and tempa-web with `TEMPA_WEB_API_PUBLIC_URL=http://127.0.0.1:8000`.

**Who gets in.** A Google or GitHub sign-in enters a tenant only through an invite, an existing membership or a
verified domain that lets people join ([auth.md](auth.md#google-and-github-tempa-062)); it never creates a
tenant. A new customer without Entra therefore starts with the operator creating the tenant with its first
platform owner's invite ([Create](#create)); the owner opens the invite link and signs in with Google or
GitHub.

**Rotating a client secret**: create a new secret at the provider, put it in the vault, let the
ExternalSecret refresh and restart tempa-api, then delete the old secret at the provider. Sign-ins in
progress during the restart fail and are simply started again; existing sessions keep working (their tokens
are Tempa's, signed with `TEMPA_TOKEN_SECRET`). Rotating `TEMPA_TOKEN_SECRET` signs everyone using Google or
GitHub out of tempa-web (and every CLI out, as before).

## Your own OIDC provider (TEMPA-336)

For an installation without Entra: Keycloak, Authentik, Okta, Zitadel or any other OpenID Connect provider
signs people in to tempa-web and the device page ([auth.md](auth.md#your-own-oidc-provider-tempa-336)). Off
until configured; no migration.

1. At the provider, create a **confidential** client (Keycloak: *Clients → Create client*, OpenID Connect,
   *Client authentication* on, *Standard flow* only) with the redirect URI
   `<TEMPA_PUBLIC_URL>/v1/auth/oidc/callback` exactly, PKCE S256 allowed (Keycloak: *Advanced → Proof Key for
   Code Exchange Code Challenge Method* `S256`), and the scopes `openid email profile`.
2. For roles from groups, release a groups claim in the ID token (Keycloak: a *Group Membership* mapper,
   token claim name `groups`, *Full group path* off, *Add to ID token* on; Okta: a `groups` claim on the
   authorization server and the `groups` scope in `TEMPA_OIDC_SCOPES`) and bind the group names in the home
   tenant's config (`groups: [{id: developers, role: developer}]`, [config.md](config.md)).
3. Put the client secret in the vault and set on tempa-api:

| Variable | Default | What |
|----------|---------|------|
| `TEMPA_OIDC_ISSUER` | none | the issuer, exactly as the provider's ID tokens name it (Keycloak: `https://<host>/realms/<realm>`); https, http only for `localhost` |
| `TEMPA_OIDC_CLIENT_ID` | none | the client's id |
| `TEMPA_OIDC_CLIENT_SECRET` | none | the client's secret, from the vault (`oidc-login`) |
| `TEMPA_OIDC_SCOPES` | `openid email profile` | scopes, separated by spaces; must include `openid` |
| `TEMPA_OIDC_DISPLAY_NAME` | `Single sign-on` | the button: "Sign in with *display name*" |
| `TEMPA_OIDC_EMAIL_CLAIM` | `email` | the claim with the e-mail address; only `email` (with `email_verified`) counts as verified |
| `TEMPA_OIDC_NAME_CLAIM` | `name` | the claim with the display name |
| `TEMPA_OIDC_GROUPS_CLAIM` | none | the claim with the groups (Keycloak: `groups`); set, the provider is the home tenant's directory and its groups give roles there |

and on tempa-web `TEMPA_WEB_OIDC_ISSUER` (the same issuer), so its Content-Security-Policy lets the sign-in
form continue to the provider. tempa-api refuses to start with half a configuration (*"OIDC sign-in needs all
of its settings: … missing"*), a plain http issuer on another host than `localhost`, scopes without `openid`,
or without `TEMPA_TOKEN_SECRET`. Check: `curl <TEMPA_PUBLIC_URL>/v1/auth/providers` lists
`{"id": "oidc", "name": "<display name>"}` and the login page shows the button. A discovery or token error
shows on the sign-in page as *"The sign-in with … failed: …"* and in the API log (`oidc sign-in failed`).

**Who gets in.** Without a groups claim, as with Google and GitHub: an invite, a membership or a verified
domain. With it, also everyone whose groups get a role from the home tenant's live config; nobody else (an
account in the provider alone is not enough, so self-registration at the provider gives no access). The
first platform owner of a fresh installation comes from a group bound to `platform_owner`, or from
`tempa-admin bootstrap-owner` once that exists (TEMPA-335). Operators still sign in with Microsoft only.

**Rotating the client secret**: as for Google and GitHub above. The provider's signing keys rotate by
themselves: tempa-api fetches its key set again when a token names a key it does not know.

## Outgoing mail (Microsoft Graph, TEMPA-196)

**The recommended way to send Tempa's mail with Microsoft 365** (sign-in links and codes, invites): Microsoft
Graph, app-only (client credentials), the `Mail.Send` application permission, as one real mailbox, and an
Exchange Application Access Policy that limits the app to that mailbox, so a leaked secret cannot send as anyone
else in your directory. No SMTP relay, SMTP AUTH or mail provider is needed. With Graph configured, invites are
mailed and the login pages offer **E-mail me a sign-in link** ([auth.md](auth.md#e-mail-link-and-code-tempa-063)),
exactly as with SMTP. Until it is configured (`TEMPA_MAIL_TRANSPORT=none`), no mail is sent, invites return
their link to the admin and the e-mail sign-in is not offered.

The examples use these names; put in your own:

| | staging | production |
|---|---|---|
| App registration | `tempa-mail` (staging) | `tempa-mail` (production) |
| Vault | `<vault>/tempa-mail/sso` in the staging secret store | `<vault>/tempa-mail/sso` in the production secret store |
| Sender mailbox (shared mailbox) | `tempa-staging@example.com` | `tempa@example.com` |
| Policy scope (mail-enabled security group) | `tempa-staging-mail-senders@example.com` | `tempa-mail-senders@example.com` |

**A separate registration.** `tempa-mail` is not the login registration `tempa` (`<vault>/sso`): that
one's secret sits in tempa-web as well and must never be able to send mail. `tempa-mail` has no redirect URIs,
no exposed API and one permission: Microsoft Graph's **`Mail.Send` application role**
(`b633e1c5-b582-4048-a93e-9f11b44c7e96`), no delegated permissions. Terraform in your infrastructure repo
creates it per environment with its client secret and writes `<vault>/tempa-mail/sso` (`azure-tenant-id`,
`azure-client-id`, `azure-client-secret`).

**Settings** (tempa-api only; tempa-web sends no mail):

| Variable | Value |
|----------|-------|
| `TEMPA_MAIL_TRANSPORT` | `graph` |
| `TEMPA_MAIL_FROM` | the sender mailbox: `tempa-staging@example.com` (staging), `tempa@example.com` (production). Required with `graph` (the built-in default is not a mailbox of yours and is refused). `Tempa <tempa@example.com>` is accepted, but the display name is ignored: recipients see the mailbox's own display name, so name the shared mailbox "Tempa" |
| `TEMPA_GRAPH_TENANT_ID` | `<vault>/tempa-mail/sso` → `azure-tenant-id`: your directory id, a GUID |
| `TEMPA_GRAPH_CLIENT_ID` | `<vault>/tempa-mail/sso` → `azure-client-id`: `tempa-mail`'s client id, a GUID |
| `TEMPA_GRAPH_CLIENT_SECRET` | `<vault>/tempa-mail/sso` → `azure-client-secret`; never logged |
| `TEMPA_GRAPH_TIMEOUT_SECONDS` | connect and read timeout of each request to Entra and Graph, default `10` (up to 60) |
| `TEMPA_EMAIL_LOGIN` | default `true`; `false` keeps Graph for invites only |

**tempa-api refuses to start** with `TEMPA_MAIL_TRANSPORT=graph` and any of `TEMPA_GRAPH_TENANT_ID`,
`TEMPA_GRAPH_CLIENT_ID`, `TEMPA_GRAPH_CLIENT_SECRET` or `TEMPA_MAIL_FROM` missing (*"TEMPA_MAIL_TRANSPORT=graph
needs …"*), with a tenant or client id that is not a GUID, with a `TEMPA_MAIL_FROM` that is not a plain mailbox
address, or with the e-mail sign-in on and no `TEMPA_TOKEN_SECRET`. It never falls back to the console or to no
mail: a service that is missing its secret does not look healthy. Each mail fetches or reuses a token (kept in
memory per pod until five minutes before it expires; a 401 from Graph drops it) and posts one `sendMail`
(`saveToSentItems: false`, so the shared mailbox keeps no copies of sign-in codes). A failure logs the step,
Graph's status and its error code only (`Graph sendMail refused (403 ErrorAccessDenied)`, `Graph token refused
(401 invalid_client AADSTS7000215)`), never the secret, the token, the recipient or the content. Sign-in mails go
out in the background after the answer; a failed one is only in the log (`tempa_api.routes.email_signin` at
WARNING) and the person asks again; a failed invite mail returns the link to the admin.

### What a human must do, per environment (staging first)

1. **Terraform** (a PR on your infrastructure repo, applied after the merge): the `tempa-mail` application
   with the Graph `Mail.Send` application role and the vault `<vault>/tempa-mail/sso`.
2. **The sender mailbox.** Exchange admin center → *Recipients → Mailboxes → Add a shared mailbox*: display
   name `Tempa`, address `tempa-staging@example.com` (staging) or `tempa@example.com` (production). A shared
   mailbox needs no licence. It must exist before the policy step. Nobody needs to read it; replies to sign-in
   mails land there.
3. **Admin consent** for `Mail.Send`: Entra admin center → *App registrations* → `tempa-mail` → *API
   permissions* → *Grant admin consent for* your organisation (or `az ad app permission admin-consent --id
   <client-id>`). Without it the token has no `Mail.Send` role and Graph answers `403 ErrorAccessDenied`.
4. **Restrict the app to its mailbox.** `Mail.Send` as an application permission is tenant-wide: without a
   policy the secret could send as anyone in your organisation. The policy scope must be a security principal (scoping at
   the shared mailbox fails with *"The identity of the policy scope is not a security principal"*), so scope at
   a mail-enabled security group whose only member is the mailbox. `<client-id>` is `<vault>/tempa-mail/sso` →
   `azure-client-id` of that environment.

   ```powershell
   Connect-ExchangeOnline

   # --- staging ---
   New-DistributionGroup -Name "Tempa Staging Mail Senders" -Alias tempa-staging-mail-senders `
     -Type Security -PrimarySmtpAddress tempa-staging-mail-senders@example.com `
     -Members tempa-staging@example.com
   # wait a minute or two for the group to replicate
   New-ApplicationAccessPolicy -AppId <staging-client-id> `
     -PolicyScopeGroupId tempa-staging-mail-senders@example.com `
     -AccessRight RestrictAccess `
     -Description "Tempa staging: send as tempa-staging"

   # --- production ---
   New-DistributionGroup -Name "Tempa Mail Senders" -Alias tempa-mail-senders `
     -Type Security -PrimarySmtpAddress tempa-mail-senders@example.com `
     -Members tempa@example.com
   New-ApplicationAccessPolicy -AppId <production-client-id> `
     -PolicyScopeGroupId tempa-mail-senders@example.com `
     -AccessRight RestrictAccess `
     -Description "Tempa production: send as tempa"
   ```

   Verify against the **mailbox** (the group's member), not the group:

   ```powershell
   Test-ApplicationAccessPolicy -AppId <staging-client-id> -Identity tempa-staging@example.com   # AccessCheckResult: Granted
   Test-ApplicationAccessPolicy -AppId <staging-client-id> -Identity someone.else@example.com    # AccessCheckResult: Denied
   ```

   `TEMPA_MAIL_FROM` stays the mailbox's address; the group is only the policy's scope. Policy changes can take
   a while to reach Graph (Microsoft says sometimes more than an hour); until then a send may still be refused
   or allowed. Keep the
   group's membership to the one mailbox: every member is a mailbox the app can send as.
5. **The deploy** (your GitOps repo, both environments):
   - `external-secret.yaml`: an `ExternalSecret` `tempa-mail` on your `ClusterSecretStore` with
     `tenantId`, `clientId`, `clientSecret` from `path:<vault>/tempa-mail/sso` (properties `azure-tenant-id`,
     `azure-client-id`, `azure-client-secret`), shaped like `tempa-sso`.
   - `deployment-api.yaml`, tempa-api's container: `TEMPA_MAIL_TRANSPORT=graph`, `TEMPA_MAIL_FROM` (the
     environment's mailbox), and `TEMPA_GRAPH_TENANT_ID`, `TEMPA_GRAPH_CLIENT_ID`, `TEMPA_GRAPH_CLIENT_SECRET`
     from `secretKeyRef` `tempa-mail` (`tenantId`, `clientId`, `clientSecret`). **Not optional**: with `graph`
     the pod should not start without them. Nothing on tempa-web.
   - Network: tempa's NetworkPolicies limit ingress only, and egress is open, so nothing to change today. Once
     the egress allow-list ([deploy-hardening.md](operations/deploy-hardening.md#egress-allow-list)) is applied,
     its "public internet on 443" rule already covers `login.microsoftonline.com` and `graph.microsoft.com`; an
     FQDN-based policy would need exactly those two hosts on 443.
6. **Check** (staging, then production after promotion): tempa-api starts (a missing or wrong setting stops it
   with the message above); `curl https://tempa.staging.example.com/v1/auth/providers` lists `email`; sign in on
   `https://tempa.staging.example.com/login` with *E-mail me a sign-in link* and an address that can reach a
   tenant (a member, or one with a pending invite): the mail arrives from `tempa-staging@example.com`, its link and code
   sign in, and an invite from tempa-web arrives too. The pod log shows no `Graph … refused` line. A `403
   ErrorAccessDenied` means no admin consent or a policy that does not include the mailbox; `401
   invalid_client` a wrong or expired secret.

**Rotating the secret**: Terraform (or the Entra admin center) adds a new client secret to `tempa-mail` and
writes it to `<vault>/tempa-mail/sso`; let the ExternalSecret refresh and restart tempa-api, then delete the old
secret in Entra. A pod with a cached token keeps sending until that token expires (an hour at most). Links
already sent keep working (they are in the database). Secrets of app registrations expire: track the end date.

**Local development** never uses staging's or production's registration: use `TEMPA_MAIL_TRANSPORT=console` with
`TEMPA_EMAIL_LOGIN_DEV=true` (the link and code in tempa-api's log), or the SMTP setup with a local catcher
below.

## Outgoing mail (SMTP, TEMPA-063)

For installations without Microsoft 365, or that prefer a relay to
[Microsoft Graph](#outgoing-mail-microsoft-graph-tempa-196). Off until configured: with
`TEMPA_MAIL_TRANSPORT=none` no mail is sent, invites return their link to the admin, and the e-mail sign-in is
not offered ([auth.md](auth.md#e-mail-link-and-code-tempa-063)). With SMTP configured, invites are mailed
(TEMPA-064) and the login pages offer **E-mail me a sign-in link**. Migration 0013 adds the `email_logins`
table ([Migrations](#migrations)); it is harmless while mail is off.

| Variable | Value |
|----------|-------|
| `TEMPA_MAIL_TRANSPORT` | `smtp` (`none`: off; `console`: development only, the mail goes to the API log) |
| `TEMPA_MAIL_FROM` | the sender, for example `Tempa <no-reply@tempa.example.com>`; must be an address the relay may send as |
| `TEMPA_SMTP_HOST`, `TEMPA_SMTP_PORT` | the relay, port `587` (STARTTLS) or `465` (implicit TLS) |
| `TEMPA_SMTP_SECURITY` | `starttls` (default: a server that does not offer STARTTLS is refused, never a fallback to clear text), `tls`, or `none` (a local relay without a password only) |
| `TEMPA_SMTP_USERNAME`, `TEMPA_SMTP_PASSWORD` | from the vault `smtp`; both or neither (a relay that trusts the cluster's address needs neither) |
| `TEMPA_SMTP_TIMEOUT_SECONDS` | connect and read timeout, default `10` |
| `TEMPA_EMAIL_LOGIN` | default `true`; `false` keeps SMTP for invites only |
| `TEMPA_EMAIL_LOGIN_DEV` | development only: offer the e-mail sign-in with `TEMPA_MAIL_TRANSPORT=console` (the link and code are in the API log). tempa-api refuses to start with it on a production host (`TEMPA_PRODUCTION_HOSTS`, like the demo mode) |

tempa-api refuses to start with half a configuration: `smtp` without a host, a username without a password
(or the other way round), a password with `TEMPA_SMTP_SECURITY=none`, or the e-mail sign-in without
`TEMPA_TOKEN_SECRET`. The password is never logged; a failed mail logs the relay, the port and the error type
(and the SMTP code) only, never the address or the content. Sign-in mails go out in the background after the
answer; a failed one is only in the log (`tempa_api.routes.email_signin` at WARNING), and the person asks
again. The log counts sign-in requests without addresses (`sent`, `unreachable`).

**What a human must decide and set up:**

1. **The relay.** Either Microsoft 365 (`smtp.office365.com:587`, STARTTLS) with a licensed or shared mailbox
   such as `no-reply@example.com`: SMTP AUTH must be enabled for that mailbox (Exchange admin center → the
   mailbox → Mail apps → *Authenticated SMTP*; it is off tenant-wide by default and Microsoft is retiring basic
   authentication for SMTP AUTH, so check the current deadline, and the account needs a password without MFA,
   or an app password, which is a weaker setup). Or **a transactional provider** (for example Scaleway
   Transactional Email or another EU-hosted service when the data should stay in the EU, or Postmark, Mailgun,
   SendGrid): an SMTP user and key per environment, better deliverability and no mailbox licence. Use one
   project or account per environment.
2. **The sender domain.** `tempa.example.com` (or `example.com`) needs the provider's SPF include, DKIM keys
   and a DMARC policy in DNS, or sign-in mails land in spam or are rejected. Decide the sender address and
   display name (`TEMPA_MAIL_FROM`).
3. **The vault and the deploy.** Fill the vault `smtp` (`{host, port, username, password}`) per environment
   (staging and production never share credentials), add an `ExternalSecret` for it in the GitOps repo (optional, like
   `google-login`), set `TEMPA_MAIL_TRANSPORT=smtp` and `TEMPA_MAIL_FROM` in `deployment-api.yaml`, and let
   the egress to the relay's port through if a network policy limits it.
4. **Check** in staging: `curl https://tempa.staging.example.com/v1/auth/providers` lists `email`; ask for a link with
   your own address and read the headers of the mail (SPF, DKIM and DMARC `pass`).

**Local development** without a relay: `TEMPA_MAIL_TRANSPORT=console`, `TEMPA_EMAIL_LOGIN_DEV=true`; the
link and the code are in tempa-api's log. Or a local catcher such as Mailpit: `TEMPA_MAIL_TRANSPORT=smtp`,
`TEMPA_SMTP_HOST=127.0.0.1`, `TEMPA_SMTP_PORT=1025`, `TEMPA_SMTP_SECURITY=none`.

**Rotating the password**: create a new SMTP key or password at the provider, put it in the vault, let the
ExternalSecret refresh and restart tempa-api, then revoke the old one. Links already sent keep working (they
are in the database).

## Self-serve signup: migration 0036 (TEMPA-105)

Off until switched on: with `TEMPA_SIGNUP_ENABLED` unset (`false`) nothing changes for anyone. Migration 0036
adds the global `signups` table (`system_only`, like `email_logins`) and `accounts.signup_limit`; both are
additive, so an image rollback needs no downgrade. `alembic downgrade 0036` drops them (allowances are lost,
the tenants stay). Behaviour and the abuse controls: [auth.md](auth.md#self-serve-signup-tempa-105).

**Opening signup** (a product decision; staging first, in `deployment-api.yaml` in the GitOps repo):

1. At least one login that can sign up works on the environment: Google or GitHub
   ([below](#google-and-github-sign-in-tempa-062)), e-mail (SMTP), or Microsoft for any organisation.
2. Check `TEMPA_DEFAULT_TENANT_PACKS` names packs the installation published (`tempa-baseline`), so new
   organisations start with the baseline.
3. Set `TEMPA_SIGNUP_ENABLED=true`; tune `TEMPA_SIGNUP_DAILY_LIMIT` (50 a day) and
   `TEMPA_SIGNUP_BLOCKED_IDS` / `TEMPA_SIGNUP_BLOCKED_DOMAINS` (JSON lists) if needed.
4. Check: `curl https://<host>/v1/signup` answers `"enabled": true` with the logins, and `/signup` in tempa-web
   shows the buttons. Sign up once with a test address and delete that tenant afterwards.

**Someone needs a second organisation:** `PUT /v1/operator/signup/allowance {"email": "<their primary
address>", "tenants": 2}` as an operator (audited `signup.allowance_change`). **Closing it again**: set
`TEMPA_SIGNUP_ENABLED=false`; organisations created so far stay.

## Funnel analytics (TEMPA-108)

How many visitors become organisations that use Tempa, counted per day (UTC) without tracking anyone. Code:
`services/funnel.py`, `routes/funnel.py`, tempa-web's `lib/funnel.ts` and middleware; migration `0040`.

| Step | How it is counted |
|------|-------------------|
| `visit_pricing`, `visit_signup` | tempa-web's server, when it serves `/pricing` or `/signup` to a browser (not a prefetch, not an obvious robot or probe), posts `{"page": …}` to `POST /v1/funnel/visits` after the answer |
| `visit_home` | the same, for the public home page (TEMPA-101): `/home`, and `/` for a visitor without a sign-in (the middleware serves the home page there, when a module brings one). A signed-in person's `/` (the admin overview) does not count |
| `signup_started` | tempa-api, when a verified login reaches the "Create your organisation" form |
| `signup_completed` | derived: organisations created through signup per day (`signups`) |
| `cli_installed` | derived: tenants whose first device enrolled that day |
| `first_decision` | derived: tenants whose first `POST /v1/decide` was that day (`decide_tally`) |

**Privacy.** No script runs in the visitor's browser and no cookie or local storage is set, so there is no
consent banner. tempa-web looks at the user agent only to skip robots and sends tempa-api nothing but the
page; tempa-api keeps a day, a step and a number (`funnel_daily`, global, `system_only`). No address, user
agent, referrer, tenant, account or session is stored with a count. The derived steps come from data Tempa
keeps anyway; a deleted tenant's devices and tallies, and so its part of those counts, go with it.

**Abuse.** `POST /v1/funnel/visits` counts only for tempa-web's server (TEMPA-234): it sends
`TEMPA_WEB_FUNNEL_TOKEN` as a bearer token, which tempa-api compares with `TEMPA_FUNNEL_TOKEN` (401 without or
with another token; 503, nothing counted, while `TEMPA_FUNNEL_TOKEN` is unset; tempa-web sends nothing without
its token). Both deployments read the same value: for example a secret `tempa-funnel-token` (key `token`)
generated in the cluster, no vault needed. It accepts only the three page names (422 otherwise) and is limited by `funnel_ip`
(600 a minute, `TEMPA_LIMIT_FUNNEL_IP_PER_MINUTE`).

**Reading it.** Operators: the console's **Funnel** page (`/operator/funnel`), `GET /v1/operator/funnel?from&to`
(four weeks by default, at most 92 days; per day, per ISO week and totals), or the MCP tool `get_funnel`.

**Stuck tenants** (TEMPA-282). The same page lists, per tenant step, the tenants that reached it in the period
and not the next one: **Signed up, no CLI yet** (a signup in the period, no device ever) and **CLI installed, no
decision yet** (a first device in the period, no decide call ever), longest stuck first, with the day they
reached the step, their age in days, their status and whom to contact (the tenant's first platform owner, else
the account that signed it up), each linking to the tenant's operator page. The tenants that reached a step are
exactly the funnel's total for it (`reached`). `GET /v1/operator/funnel/stuck?from&to` (operators only, at most
200 tenants per step, `stuck_total` counts them all) or the MCP tool `get_funnel_stuck`. Visits and signups
started are counters without a tenant, so they have no list. The answer holds the owners' addresses, which is
why it is a separate call from the counts; it reads across tenants in the reviewed system context
`operator: stuck tenants`.
Migration 0040 is additive; `alembic downgrade 0039` drops the table and the counts so far.

## Contact requests into Bridge (TEMPA-109)

Contact and demo requests from the public site go to Devleaps' back office (Bridge) on Tempa Cloud only; that
link moves to the cloud module (TEMPA-325). An installation without it has no contact form: `POST /v1/contact`
answers 503, and `TEMPA_WEB_CONTACT_URL` ([web.md](web.md)) says where a visitor can reach someone instead.

## Single-tenant and dedicated installations (TEMPA-322, TEMPA-059)

Tempa serves one tenant, its home tenant `TEMPA_TENANT_ID`, unless a module provides the multi-tenant
lifecycle: `TEMPA_MODE` unset is `multi` with the `cloud` module (the shared installations, which set nothing)
and `single` without it; `TEMPA_MODE=multi` without the module refuses to start. An Enterprise customer can
get an installation of its own from the same images with `TEMPA_MODE=single` (the deprecated
`TEMPA_DEDICATED_TENANT=<id>` still works): every request resolves to that tenant, and signup, tenant creation
and partner tenants are off. The values and the setup are in [operations/dedicated.md](operations/dedicated.md).

## The licence for enterprise modules (TEMPA-323)

An enterprise module runs only with a valid licence from Devleaps: `TEMPA_LICENCE_FILE` (a path, for example a
mounted secret) or `TEMPA_LICENCE` (the contents), checked offline at the start and every
`TEMPA_LICENCE_CHECK_HOURS` (24). Without one the module is not loaded; after expiry and its grace it is
read-only. The core never needs a licence, and neither does the `cloud` module. Check a file with
`python -m tempa_api.licence verify <file>`. Everything else is in [licence.md](licence.md).

## Tenant lifecycle (TEMPA-055)

The installation's operators create, suspend, reactivate, export and delete tenants through `/v1/operator`
([auth.md](auth.md#installation-operators-tempa-055)), in day-to-day use from the operator console in tempa-web
([Operator console](#operator-console-tempa-057)). The API calls below do the same, with an Entra access token
for tempa-api of an operator signed in to the installation's own directory (scripts, or when tempa-web is down):

```sh
API=https://tempa.staging.example.com        # production: https://tempa.example.com
H="Authorization: Bearer $TOKEN"              # an operator's Entra access token for tempa-api
curl -s -H "$H" $API/v1/operator/tenants      # every tenant, its status and Entra directories
```

**Setup** (per environment, in the GitOps repo `deployment-api.yaml`):

| Variable | Value |
|----------|-------|
| `TEMPA_OPERATORS` | JSON list of operator e-mail addresses, for example `["ops@example.com"]`. Unset: nobody is an operator, `/v1/operator` answers 403 to all |
| `TEMPA_DEFAULT_TENANT_PACKS` | JSON list of library packs a new tenant starts with, published as its first config (TEMPA-120, [library.md](library.md#the-free-tiers-baseline-tempa-120)). Default `["tempa-baseline"]`; `[]` turns it off. A pack the installation has not published is left out (the create answer's `initial_setup.skipped`) |
| `TEMPA_CLICKHOUSE_WRITER_USER`, `TEMPA_CLICKHOUSE_WRITER_PASSWORD` | Optional. A ClickHouse user that may delete from the `otel_*` tables (`ALTER TABLE … DELETE`, and the lightweight `DELETE FROM` of the retention purge, TEMPA-285), to delete a deleted tenant's telemetry right away and telemetry older than a tenant's retention. Best a user of its own with only that grant (`GRANT ALTER DELETE ON tempa.otel_* TO tempa_deleter`), not the collector's administrator `tempa_writer`. Unset: deletions stay pending (below), and the retention purge only logs the tenants that keep rows beyond their retention |
| `TEMPA_TELEMETRY_RETENTION_PURGE_HOURS` | Hours between runs of the retention purge (TEMPA-285, [telemetry.md](telemetry.md#retention)), default 24; 0 turns it off. It needs the reader (`TEMPA_CLICKHOUSE_URL`, `_USER`, `_PASSWORD`) and the writer above |
| `TEMPA_DECISION_TRAIL_PURGE_HOURS` | Hours between runs of the decision trail purge (#678, [telemetry.md](telemetry.md#decision-trail-678)), default 24; 0 turns it off. Postgres only, audited per tenant |
| `TEMPA_DECISION_TRAIL_MAX_UPLOAD_BYTES` | The most transcript one decision trail upload carries, uncompressed (#678), default 8 MiB, from 4 MiB to 64 MiB; larger is 413 |

Migration 0011 adds `tenants.status` (every existing tenant becomes `active`), `telemetry_deletions` and the
audit log purge function; nothing changes for running tenants. Image rollback is safe (the previous release
ignores the new columns), but a suspended tenant works again on the previous release: reactivate or keep the
new image. `alembic downgrade` to the previous revision drops the statuses and pending deletions.

### Create

```sh
curl -s -H "$H" -H 'content-type: application/json' $API/v1/operator/tenants -d '{
  "id": "acme", "name": "Acme",
  "entra_tenant_ids": ["<Acme Entra directory id>"],
  "platform_owner": "it-lead@acme.example"
}'
```

- `id`: lower-case letters, digits and hyphens, starting and ending with a letter or digit, at most 63
  characters; not `admin`, `api`, `operator`, `system`, `tempa` or `www`. It must be new (409 otherwise),
  including against a deleted tenant whose telemetry deletion is still pending.
- `entra_tenant_ids` (optional): directories whose sign-ins belong to the tenant; none may belong to another
  tenant or be the installation's own (409). Logins from other directories need Microsoft sign-in for any
  organisation ([below](#microsoft-sign-in-for-any-organisation-tempa-061)) and the directory's admin consent.
- `platform_owner` (optional): that address gets a pending invite (TEMPA-064) as `platform_owner` of the new
  tenant's node, from the operator. With mail off (`TEMPA_MAIL_TRANSPORT=none`, today) the answer's
  `platform_owner_invite.accept_url` is the single-use link: send it to the person yourself, it is shown only
  here. They sign in to the tenant (through a directory it claims) and open the link; the role is then a manual
  membership that no config publish removes. The invite expires after `TEMPA_INVITATION_TTL_DAYS` (7); a new
  one is a normal invite by a platform owner, or (with nobody in the tenant yet) the tenant's
  `bootstrap_admins` setting.
- The tenant starts `active` with its tenant node (the config's root node, which a later publish keeps) and no
  config: its config source needs its own Git credentials (TEMPA-053/079). Audited as `tenant.create` in the
  new tenant and the home tenant, and the invite as `member.invite` in the new tenant.

### Suspend and reactivate

```sh
curl -s -H "$H" -H 'content-type: application/json' $API/v1/operator/tenants/acme/suspend -d '{"reason": "unpaid"}'
curl -s -H "$H" -X POST $API/v1/operator/tenants/acme/reactivate
```

A suspended tenant keeps everything, but every request of it gets 403 and its telemetry is refused
([auth.md](auth.md#suspended-tenants)); developers keep working on their cached profiles' offline rules. The
`reason` is for operators: it stays on the tenant row (`GET /v1/operator/tenants/acme`) and in the home
tenant's audit log, never in the tenant's. Ingest on other replicas follows within 30 seconds. The home tenant
cannot be suspended (400). Repeating a suspend or reactivate changes and records nothing.

### Export

```sh
curl -s -H "$H" -X POST $API/v1/operator/tenants/acme/export -o acme-export.json
```

One JSON document with all of the tenant's Postgres data, streamed (a large tenant never sits in memory):
the tenant, nodes, repos, users with e-mail addresses and their accounts, roles, invitations, devices, the
config store (bundle manifests, and every blob with its content as base64 of the stored zlib bytes: small by
construction, and for a tenant without Git the only copy of its config), config versions (without the loaded
snapshot, which the store's files reproduce), assets, assignments, profiles, the kill list, device
authorizations and the audit log. `omitted` in the file lists what is left out and why:
refresh tokens, invite tokens, sign-in codes and secrets are never exported, not even hashed (per-tenant
secrets, TEMPA-053, as metadata only). **Telemetry is not exported**: the tenant sees it as aggregated KPIs through the API. A tenant's
`platform_owner` downloads the same file with `GET /v1/tenant/export` (not while suspended: then the operator
exports it). Audited as `tenant.export`.

To move the tenant to another installation, the secrets' values travel in a second, passphrase-sealed file
(`POST $API/v1/operator/tenants/acme/export/secrets`), and the other installation imports both
(`POST /v1/operator/tenants/import`, TEMPA-337): [Moving a tenant between
installations](operations/dedicated.md#moving-a-tenant-between-installations).

### Delete

```sh
curl -s -H "$H" -X POST $API/v1/operator/tenants/acme/suspend                # first
curl -s -H "$H" -X POST $API/v1/operator/tenants/acme/export -o acme-export.json   # hand it over
curl -s -H "$H" -X DELETE "$API/v1/operator/tenants/acme?confirm=acme"
```

Only a suspended tenant (409 otherwise), with `confirm` equal to the tenant id (400 otherwise); the home tenant
never (400). The delete marks the tenant `deleting` and commits (everything of it is refused from then on),
then deletes in one transaction, children first: device authorizations, kill list, profiles, assignments,
assets, config versions, config bundles and blobs, refresh tokens, devices, invitations, roles, users, repos,
nodes. Accounts and identities that no other tenant's user
uses any more are deleted; people who are also in another tenant keep their account. The answer lists the rows
per table and `"audit_log": "pending"`; the home tenant's `tenant.delete` entry keeps the tenant id, the
operator and those counts. If the delete fails halfway, the tenant stays `deleting` and the same call finishes
it.

The tenant's **audit log and its `tenants` row** stay, with status `deleting`, until the
[audit purge job](#audit-purge-job-tempa-227) erases them (at least 24 hours later): tempa-api's own database
role cannot erase an audit log. Until then the operator console lists the tenant as `deleting` and its id is
taken.

**Telemetry**: with a writer configured, tempa-api runs `ALTER TABLE <otel table> DELETE WHERE
ResourceAttributes['tempa.tenant'] = '<id>'` on all six `otel_*` tables (ClickHouse mutations, which finish in
the background) and answers `"telemetry": "deleted"`. Without a writer, or when ClickHouse fails, the answer is
`"telemetry": "pending"` and a row in `telemetry_deletions` remembers it:

```sh
curl -s -H "$H" "$API/v1/operator/telemetry-deletions?pending=true"   # what is still to delete, and why
curl -s -H "$H" -X POST $API/v1/operator/telemetry-deletions/run      # retry them (needs the writer)
```

Without a writer at all, run the six statements by hand as a user that may (for example `tempa_writer` with
`clickhouse-client` in the StatefulSet's pod), then retry once a writer is set, or leave the rows: a pending
deletion only blocks re-using the tenant id. Retention removes the rows anyway after the tenant's retention
period (at most 396 days for aggregates).

## Operators prove MFA (TEMPA-173)

On the production hosts every operator action needs a Microsoft sign-in that proved multi-factor
authentication ([auth.md](auth.md#operators-prove-mfa-tempa-173)); elsewhere it is off unless
`TEMPA_OPERATOR_MFA=true`. An operator without proof sees the reason in the operator console and gets 403 on
`/v1/operator/...` and the MCP operator tools.

Before production gets the release:

1. **Check that your directory puts `mfa` in `amr`.** On staging set `TEMPA_OPERATOR_MFA=true` (GitOps repo,
   tempa-api), sign in to tempa-web as an operator and open the operator console. If it says "Sign in again with
   your second factor" although you used one, the directory's Conditional Access does not require MFA for the
   tempa app registrations (or the sign-in reused an older session without it): add a Conditional Access policy
   "Require MFA" for the tempa-web and tempa-api registrations, or an authentication context with that policy
   listed in `TEMPA_ENTRA_MFA_AUTH_CONTEXTS`. Until then production operators would be locked out of the console.
2. **To switch it off in an emergency** (an operator locked out with tenants to suspend): set
   `TEMPA_OPERATOR_MFA=false` on tempa-api, fix the directory, and remove it again.
3. **Optional step-up**: create a Conditional Access authentication context (Entra admin center, Protection,
   Conditional Access, Authentication contexts; for example `c9` "Tempa operator step-up") with a policy that
   requires MFA with sign-in frequency "every time", then set `TEMPA_OPERATOR_STEP_UP_AUTH_CONTEXT=c9`.
   Deleting or exporting a tenant then answers 403 until the operator signs in again at `/login?step_up=c9`.

## Operator console (TEMPA-057)

tempa-web's **Operator console** (`/operator`, in the navigation for operators only: `GET /v1/me` says
`"operator": true`) runs the installation without SQL or curl. Nothing new to configure: operators are
`TEMPA_OPERATORS` as for the [tenant lifecycle](#tenant-lifecycle-tempa-055), signed in to tempa-web through the
installation's own Entra directory (a dev token sign-in is a device token and never an operator), and working in the home
tenant: after switching to another tenant in the header (TEMPA-066) the console is gone until you switch back.
The same actions are MCP tools for operators ([mcp-server.md](mcp-server.md#operator-tools)) and
`/v1/operator/...` calls.

**Tenants** (`/operator`, `GET /v1/operator/tenants`): the tenants with their status (badge; the suspension
note on hover), plan, partner, who pays, whether the tenant's own platform owner joined, was invited or let the
invite expire (a state, never who), users, devices with a heartbeat in the last 30 days, nodes, the live config
version and its age, a warning when the newest version is invalid, and the rate limit refusals (429s) of this
replica since it started (TEMPA-253). tempa-api searches (id or name), filters (status, kind, a partner's
clients, and with billing who pays), sorts and pages the list, 25 rows a page with its count, so it works past
a few hundred tenants: `GET /v1/operator/tenants?q=&status=&kind=&partner=&billed_to=&sort=&order=&limit=&offset=`
answers `total` and `next_offset` (null on the last page); `limit` is 1-200, default 50. Actions per tenant,
each behind a dialog:

| Action | What it asks | API |
|--------|--------------|-----|
| **New tenant** | id, name, Entra directories, first platform owner (optional), the plan (default the catalogue's default), a partner whose client it is (optional) and, with billing configured and a partner chosen, who pays (the tenant itself or its partner, wholesale). The tenant's page opens next, after the invite link when no mail was sent (it is shown once). An unknown plan is 400, `billed_to: partner` without a partner 400, a partner that is not one 409. Audited in the tenant, its partner and the home tenant | `POST /v1/operator/tenants` |
| **Suspend** | a reason, for operators only | `POST …/{id}/suspend` |
| **Reactivate** | a confirmation | `POST …/{id}/reactivate` |
| **Export** | a confirmation that names what the file holds (people's addresses and roles, devices, config, audit log; no secrets, tokens or telemetry), then downloads the JSON file (through tempa-web's `/api/operator/tenants/{id}/export`, streamed); a partner's export of a client asks the same | `POST …/{id}/export` |
| **Delete** | only for a suspended tenant (never the home tenant): type the tenant id | `DELETE …/{id}?confirm=<id>` |

Below the table, the **pending telemetry deletions** with their attempts and last error, and **Retry all**
(`POST /v1/operator/telemetry-deletions/run`, needs the ClickHouse writer).

**Search** (the box on every operator page, `/operator/search?q=`, `GET /v1/operator/search?q=`, MCP
`operator_search`; TEMPA-282): one search across every tenant for tenants (part of the id or name), people (part
of the e-mail address, one result per tenant they belong to) and devices (part of the name, or the start of the
id), case-insensitive, 2 to 200 characters (400 otherwise), at most 20 results per kind (`truncated` says there
were more). Each result names its tenant and links to its page here. The query runs in the reviewed system
context `operator: search` (the operator works in the home tenant, the rows are in every tenant), with the
query's `%` and `_` taken literally. Every search is recorded as `operator.search` in the home tenant's audit
log with the query and the counts per kind; not in the tenants found (the support view, which shows their data,
is recorded there).

**A tenant** (`/operator/tenants/<id>`, `GET /v1/operator/tenants/{id}`): the same facts, the config sync on
this replica (last run and last error), the lifecycle actions, and:

- **Operator settings** (`PATCH /v1/operator/tenants/{id}/settings`): the tenant's Entra directories (one id
  per line; a directory another tenant claims, or the installation's own for another tenant, is refused with
  409, as at create) and one field per rate limit (`decide`, `decide_device`, `profile`, `profile_device`,
  `heartbeat`, `mcp`, `mcp_session`, `ingest`, `config_upload`; empty keeps the `TEMPA_LIMIT_*` default shown,
  `0` turns the
  limit off). Saving replaces both keys whole; clearing every field (or every directory) removes the key. The
  tenant's own keys (`config_source`, `mcp_urls`, ...) are never touched. Audited as
  `tenant.operator_settings_change` in the tenant and the home tenant. New directories route sign-ins at once;
  limits apply at once on this replica and within a minute on others.
- **Support view** (`GET …/{id}/support`, loaded only when you press "Open the support view"): the tenant's
  tree (with each node's effective profile, `GET …/{id}/support/nodes/{node}/effective`), its newest config
  versions with their errors, a fleet summary (counts and CLI versions, no people) and its 50 newest audit
  entries. Read-only and without impersonation: the reads run in a session bound to the tenant, so row-level
  security scopes them as for the tenant's own requests ([auth.md](auth.md#installation-operators-tempa-055)).
  Every opening is recorded as `tenant.support_view` in the tenant's audit log (its auditors see it) and the
  home tenant's.
- **Plan**: the plan that applies ("(default)" when nobody set one); `GET …/{id}/plan` adds the entitlements
  and usage, `PUT …/{id}/plan` changes it ([plans.md](plans.md), TEMPA-071).

**Health** (`/operator/health`, `GET /v1/operator/health`, refreshes every minute): the API version and
replica; the database's migration revision against this release's head; whether row-level security is
enforced (as `/readyz`); whether ClickHouse answers `/ping` on `TEMPA_CLICKHOUSE_URL`; the config sync loop
per tenant with a config source (last run, outcome, last error); the mail transport; the secret store's key
(not available until TEMPA-053); telemetry ingest configured, the deletion writer and pending deletions; and
the rate limit refusals per limit.

**Per replica.** The config sync results and the rate limit counters live in each tempa-api process (like
the buckets themselves): with several replicas, each page shows the answering replica's, named in the page. The
counts, config versions, settings and deletions come from Postgres and are the same everywhere.

**Usage** (`/operator/usage`, `GET /v1/operator/usage`, TEMPA-072): per tenant for a period (default this
month) the month's distinct active developers so far, the peak per day, telemetry events and decide calls, from
the metering ([metering.md](metering.md)).

**Costs** (`/operator/costs`, `GET /v1/operator/costs`, TEMPA-076): per tenant for a period its estimated
infrastructure cost (base, developers, telemetry, decide) from the metering and the unit prices
`TEMPA_COST_TENANT_MONTH_EUR`, `TEMPA_COST_ACTIVE_DEVELOPER_MONTH_EUR`, `TEMPA_COST_MILLION_TELEMETRY_EVENTS_EUR`
and `TEMPA_COST_MILLION_DECIDE_CALLS_EUR` (defaults 5.00, 0.50, 2.00 and 1.00 EUR; no secrets: set them as plain
environment variables in the deployment, the same in staging and production unless there is a reason), next to its revenue
and margin, which stay empty until billing (TEMPA-073). How to calibrate the prices:
[metering.md](metering.md#cost-per-tenant-tempa-076).

## Partner tenants (TEMPA-168)

Migration `0022` (on `0021`) adds `tenants.kind` (every tenant `standard`), `tenants.partner_id`,
`tenants.suspended_by` (tenants suspended at migration time count as suspended by an operator), the
`partner` role source and the `partner_admin` role, and the `directory_requests` table (forced row-level
security, `tenant_isolation`). Nothing else to configure. The model and the rules are in
[auth.md](auth.md#partner-tenants-tempa-168).

**Make a tenant a partner** (an operator, signed in to tempa-web through the installation's own directory;
staging first). The examples use the partner `acme`:

1. **Operator console → the tenant `acme` → Partner → Make a partner** (or
   `PATCH /v1/operator/tenants/acme/partner {"kind": "partner"}`, or the MCP tool
   `set_tenant_partner(tenant="acme", kind="partner")`). Audited as `tenant.partner_change`.
2. **People → node `acme` → grant `partner_admin`** to the partner's people who manage clients (they must
   have signed in once; otherwise invite them with that role). The partner's platform owners can manage
   clients without it.
3. A partner admin opens **Clients** (`/partner`, in the navigation once the tenant is a partner) → **New
   client**: id, name, the client's first platform owner (gets an invite; share the link when no mail is
   sent) and, optionally, the client's Entra directory (a request).
4. **Operator console → Directory requests → Approve** the client's directory (the request shows the client
   and the partner). From then on the client's Microsoft sign-ins land in the client; its invited platform
   owner opens the link and owns the tenant. Without a directory, people join the client by invite (Google,
   GitHub, e-mail or Microsoft for any organisation).
5. The partner admin opens the client → **Your people in this client** → gives consultants roles (e-mail,
   role, node). Each consultant switches into the client in tempa-web's tenant switcher or with
   `tempa login --tenant <client>`. The partner admin uses **Open in client** on the client's row or page
   (TEMPA-252): it gives them a role there first if they hold none, then lands on the client's Overview under
   a "Working in <client> as partner" band with **Back to <partner>**.

**Existing tenants as clients.** To put a tenant that already exists under a partner: the tenant's page →
**Partner → Make it a client of** (`PATCH …/{id}/partner {"partner_id": "acme"}`). The home tenant is
never a client; a partner is never a client.

**A client leaves.** Only operators detach a client: **Partner → Detach** (`{"partner_id": null}`). The
partner stops seeing it and every role the partner gave its people there ends (audited in both tenants). A
partner stops being one (**Stop being a partner**) only once it has no clients, and a partner with clients
cannot be deleted.

**Suspensions.** A partner suspends and reactivates its clients itself (`suspended_by: partner`); an
operator's suspension (also over a partner's own) is lifted only by an operator. Suspending the partner stops
its client management, not its clients: they keep working, with the partner's people's roles in them.

## Client branding: migration 0063 (#676)

Migration `0063` (on `0062`) adds `tenant_branding`: one row per branded tenant (forced row-level security,
`tenant_isolation`; in the tenant export, delete and restore). Nothing to configure. A tenant without a row
looks exactly as Tempa always did.

**Who.** Only the partner that manages a client brands it: its `partner_admin`s (and platform owners), in a
browser or through MCP, never with a device login. The client's own platform owners read it but cannot change
it (403). It is not tied to a plan, and there is no custom domain: everyone stays on the Tempa domain.

**Brand a client** (a partner admin):

1. **Clients → the client → Branding.** Enter the display name (at most 80 characters), the accent colour and,
   optionally, a second accent (hex, `#rrggbb`), and pick the logos: one for a light background (light mode,
   print, the DPIA starter), one for a dark background (the console's default, the sign-in page) and a
   favicon. PNG or WebP only, 256 KiB each; SVG is refused because Tempa has no SVG sanitiser. One logo is
   enough: it stands in for the other.
2. **Check the preview.** It shows the console's chrome in the dark and the light mode with the colours Tempa
   derives. When a colour fails contrast (4.5:1 for text, 3:1 for borders and controls) Tempa moves it towards
   white or black for that mode and says so under the preview; the saved colour stays as entered, the derived
   one is what people see. See [design-system](design-system/README.md#derived-themes-for-branded-clients).
3. **Save.** The client's people see it on their next page: the logo and name in the console's side menu, its
   colours, its favicon, and "Powered by Tempa · Devleaps" at the foot of the side menu, in place of the theme
   picker (the Dark / Light / System switch stays). **Remove branding** goes
   back to the Tempa look.

The same through the API (`PUT|DELETE /v1/partner/clients/{id}/branding`, `POST .../branding/preview`; the
images as base64, absent kept, `null` removed) and MCP (`preview_client_branding`, `set_client_branding`,
`remove_client_branding`). The client detail (`GET /v1/partner/clients/{id}`, `get_partner_client`) carries the
branding with `has_logo_light`, `has_logo_dark` and `has_favicon`, never the bytes; the partner's client export
holds the images as base64. Each change is audited `partner.client_branding` in the client and the partner
tenant.

**Where it shows.** The console shell; the sign-in page once the tenant is known (`/login?tenant=<id>`, as an
invite or `tempa login --tenant` sends it); the invite page; the choose-tenant page; the evidence report on
screen and in print or PDF; the DPIA starter (logo inline and name, with "Powered by" at its end); and the
invite and notification e-mails (plain text: the display name and "Powered by" at their end, no logo or
colours). "Powered by Tempa · Devleaps" is on each of these and there is no setting to hide it.

**Serving the images.** `GET /v1/branding/{tenant}` (the branding without bytes) and
`GET /v1/branding/{tenant}/assets/{logo-light|logo-dark|favicon}` are public, for the sign-in page before
anyone signs in; both answer 404 for a tenant without branding, whether it exists or not. tempa-web serves the
images from its own origin (`/api/branding/<tenant>/<asset>`) as PNG or WebP only, with `nosniff`, an ETag and
a five-minute public cache; the page's Content-Security-Policy stays as it is (`img-src 'self'`).

## Tenant secrets (TEMPA-053)

A tenant's Git token, SSH deploy key, webhook secret and MCP credentials live in `tenant_secrets` (migration
0014), envelope-encrypted by tempa-api: each value has its own random AES-256-GCM data key, and the data key is
wrapped (AES-256-GCM) by the installation's **key-encryption key** (KEK). Both are bound to the tenant and the
secret's name, so a row copied to another tenant or name does not decrypt. Postgres, its backups and the
tenant export never hold a value or a data key in the clear; the KEK lives only in the vault. Platform owners
manage their tenant's secrets through `/v1/tenant/secrets` ([auth.md](auth.md#tenant-secrets)); values are
write-only.

- **Switching it on** (per environment, different keys in staging and production): create the `secrets-kek` vault with
  `{"kek": "<openssl rand -base64 32>"}`, add an optional `ExternalSecret` key mapping it to
  `TEMPA_SECRETS_KEK` on tempa-api, roll the pod. `GET /v1/tenant/secrets` then answers
  `"store": {"enabled": true, "provider": "local", "kek_id": "local-…"}`. The `kek_id` is a hash prefix of
  the key, safe to show.
- **On a production host** (`TEMPA_PRODUCTION_HOSTS`: set it to your production host, for example
  `["tempa.example.com"]`) tempa-api does not start without a KEK (TEMPA-235): a silently disabled store looks
  healthy and is not. Give staging a KEK too, so it runs the way production does.
- **Without a KEK** (local development) the store is off: `PUT`, `POST …/generate` and `DELETE` answer 503, every read finds no
  secret (the home tenant falls back to `TEMPA_GITHUB_TOKEN`, `TEMPA_GITHUB_WEBHOOK_SECRET` and
  `TEMPA_MCP_CREDENTIALS`; other tenants have nothing, so only their public `git` sources sync and their
  webhooks are refused), and nothing is ever stored or used in plaintext.
  Removing the KEK after secrets were stored has the same effect, and losing it loses every stored secret:
  keep the vault's version history.
- **A secret that does not decrypt** (wrong KEK, changed row) is logged as an error naming the tenant, the
  secret and the KEK id, never its value, and counts as absent.
- **Rotation runbook**:
  1. Generate a new key; in the vault set `kek` to the new key and `kek-previous` to the old one; map
     `kek-previous` to `TEMPA_SECRETS_KEK_PREVIOUS`; roll tempa-api. Everything stays readable; new and replaced
     secrets use the new key.
  2. Re-wrap the rest, from a tempa-api pod (it has the database URL and both keys):
     `python -m tempa_api.secret_store rewrap`. It prints how many data keys moved and the count per KEK id
     (no names, no values); exit 1 means a data key matched neither key: investigate before going on.
     `python -m tempa_api.secret_store status` shows the counts at any time; the API marks each secret
     `needs_rewrap` until it is on the active key.
  3. When `status` shows only the active KEK id, remove `kek-previous` from the vault and the deployment and
     roll again.
- **Scaleway Key Manager** is the planned provider (`TEMPA_SECRETS_KEK_PROVIDER`, only `local` today): the
  wrap and unwrap become Key Manager encrypt and decrypt calls with a key the API's IAM application may use but
  not export; rows already record the KEK id they were wrapped with, so the move is a re-wrap like a rotation.
- **Rollback**: `alembic downgrade 0013` drops the table and every stored secret; the home tenant falls back to
  its environment variables. An image rollback without the downgrade leaves the table unused.

## Config store (TEMPA-078)

Every config version's tree is kept in Tempa's config store ([config.md](config.md#the-config-store-versions-from-any-source)):
`config_blobs` (each file once per tenant, zlib-compressed `bytea`, keyed by its sha256) and `config_bundles`
(one manifest per distinct tree). Both are tenant tables with the forced `tenant_isolation` policy, part of the
export and deleted with the tenant.

- **Migration 0017** adds both tables and `config_versions.source`, `source_ref`, `bundle_id`, `created_by`.
  Existing versions become `github` versions with `source_ref` = their sha and no bundle (their files answer 404
  until the next push stores one; profiles and rollback keep working from the snapshot). `git_sha` becomes
  nullable. Expand-only: the previous release keeps inserting `git_sha` only during the rollout, and a trigger
  fills `source_ref` from it (a later release drops the trigger). Image rollback needs no downgrade.
  `alembic downgrade` to the previous revision drops the store; a version from another source keeps its row,
  with its ref as `git_sha`.
- **Size**: a file at most 2 MiB, a bundle at most 32 MiB and 5000 files (`MAX_*` in
  `services/config_store.py`). Identical files across versions are stored once, so a config repo's whole history
  costs about its distinct file contents. Object storage is the next step if that ever matters.
- **Garbage collection** (operator, audited as `config.gc` in the tenant and the home tenant): bundles no config
  version references and older than `grace_hours` (default 24), then blobs no bundle references. Versions are
  never deleted, so today this only reclaims stored trees nobody published (previews, TEMPA-082/084). The answer
  has the counts and the store's size afterwards.

  ```sh
  curl -s -H "$H" -X POST "$API/v1/operator/tenants/acme/config-store/gc?grace_hours=24"
  ```

- **Integrity**: a file read checks its blob against its sha256 and fails (500, logged) on a changed row.

## MCP OAuth (TEMPA-092)

tempa-api is the authorisation server of its MCP endpoint, so MCP clients connect with the URL and a sign-in
([mcp-server.md](mcp-server.md#connecting), [auth.md](auth.md#mcp-oauth-tempa-092)).

- **Migration 0019** (on 0018) adds `mcp_clients` (registered clients, global and system-only), `mcp_grants`
  and `mcp_refresh_tokens` (tenant tables with `tenant_isolation`, part of the export without hashes, deleted
  with the tenant). Expand-only: an image rollback needs no downgrade. `alembic downgrade 0018` drops the three
  tables: every OAuth connection ends and clients register and sign in again; pasted bearer tokens keep
  working.
- **Entra redirect URI**: Microsoft sign-in for an MCP connection returns to `https://<host>/v1/auth/entra/callback`.
  Add it to the app registration's web redirect URIs (beside `/api/auth/callback` and `/device/callback`; the
  `azure-sso` redirect list in the infrastructure repo (Terraform), one PR per environment). Until then Entra refuses the
  sign-in with `AADSTS50011` and people use Google, GitHub or e-mail; nothing else changes. No new secret: it
  is the same confidential client as the device page.
- **Ingress**: nothing to add. Every endpoint is under the paths already routed to tempa-api: `/.well-known/`
  (metadata), `/v1/oauth/…` (register, authorize, token, revoke), `/v1/auth/…` (sign-in, consent) and `/mcp`.
- **Settings**: `TEMPA_MCP_ACCESS_TOKEN_TTL_SECONDS` (3600), `TEMPA_MCP_SESSION_DAYS` (30: how long a connection
  with `offline_access` lasts before the person signs in again), `TEMPA_MCP_MAX_CLIENTS` (10000 registrations;
  registrations never used are removed after a day), and the two rate limits above. Tokens are signed with
  `TEMPA_TOKEN_SECRET`: rotating it ends every MCP connection, like every user and device token.
- **Who registered**: `GET /v1/operator/mcp-clients` (operators; the MCP tool `list_mcp_clients`) lists every
  registered client, its redirect URIs, last use and active connections. Each registration is audited as
  `mcp.client_register` in the home tenant.
- **Ending a connection**: a client revokes its own (`POST /v1/oauth/revoke`). An operator ends one in the database, in a
  transaction bound to the tenant ([Row-level security](#row-level-security-tempa-051)): the grant's `status`
  to `revoked` and its `mcp_refresh_tokens` deleted; its access token stops at its next use. A screen for people to see and disconnect
  their connections is a follow-up.

## Git config sources (TEMPA-079)

A tenant's config can come from any Git URL ([config.md](config.md#git-sources-any-git-url-tempa-079)), read by
tempa-api with the system git.

- **Image**: the tempa-api runtime image installs `git`, `openssh-client` and `ca-certificates`
  (`api/Dockerfile`). git runs in a scratch folder under `/tmp` (the pod needs a writable `/tmp`, as the GitHub
  ingest already does) with its `HOME` there too; nothing is written elsewhere.
- **Egress**: tempa-api connects to the tenants' Git hosts on 443 and 22 (or the URL's port), and needs DNS.
  It refuses any host that resolves to a private, loopback, link-local (metadata), shared or reserved address,
  so a tenant cannot point it at the cluster or the cloud's metadata service; a network policy restricting
  egress is defence in depth, not required for that. No HTTP(S) proxy is used.
- **Webhooks**: tenants point their Git host's push webhook at `https://<host>/v1/config/source/webhook/<tenant>`
  (TEMPA-081; the older `/v1/config/webhook/git/<tenant>` still works). Traefik must route both to tempa-api, like
  `/v1/config/webhook`; check the IngressRoute in the GitOps repo if it lists paths. Each delivery only
  triggers a sync of that tenant.
- **The catch-up loop always runs now** (it used to need `TEMPA_GITHUB_TOKEN`): every tenant's source is polled
  on its `sync_interval_seconds` (git: `git ls-remote`, cheap; a fetch only for a new head), at most one sync per
  tenant at a time across replicas. `TEMPA_CONFIG_SYNC_LOOP=false` turns it off in a process (the test suite
  does); the webhooks and "sync now" still work. The operator's health view shows each tenant's kind and last
  run (`config_sync`), and the tenant's platform owner sees the same in `GET /v1/config/source`.
- **Host keys**: the first SSH connection pins the server's key in the tenant's `git_known_hosts` (audited
  `config.source_change`). A changed key fails that tenant's sync until its platform owner resets it; it is
  never accepted silently.
- **Migration 0020** adds `git` to the allowed `config_versions.source` values (a check constraint only;
  expand-only, image rollback needs no downgrade). `alembic downgrade 0019` turns `git` versions into `import`
  versions, keeping their rows, bundles and snapshots (a live one stays live).

## Config webhooks and the sync history: migration 0029 (TEMPA-081)

- **Migration 0029** (on 0028) adds `config_sync_runs` (a tenant table, forced row-level security, in the tenant
  export and delete). Additive; `alembic downgrade 0028` drops it (the history only; versions are untouched).
  After an image rollback the older tempa-api ignores the table, and the older webhook path still works.
- Rows are kept at most 200 per tenant (older ones go when a new run starts); a catch-up poll that finds nothing
  new writes nothing, so the table stays small.
- `TEMPA_LIMIT_CONFIG_WEBHOOK_PER_MINUTE` (60) limits push webhooks per tenant (a tenant's
  `limits.config_webhook_per_minute` overrides it); counted for verified deliveries only (TEMPA-231).
- `TEMPA_LIMIT_WEBHOOK_IP_PER_MINUTE` (300) limits every webhook per client address, before any work.
- A failure to write the history is logged (`could not record the config sync of tenant ...`) and never fails
  the sync.

## Config tokens for CI: migration 0030 (TEMPA-083)

- **Migration 0030** (on 0029) adds `config_tokens` (a tenant table, forced row-level security, in the tenant
  export without `token_hash`, and in the delete; a restore leaves them out: make new tokens). Additive; `alembic downgrade 0029` drops it, and every config
  token stops working at once (a CI job then exits 3).
- Nothing to configure: a platform owner makes tokens per pipeline ([cli.md](cli.md#config-in-ci-tempa-083)).
  A token is a bearer credential (`tct_<tenant>.<secret>`); only its SHA-256 is stored. A leaked one: revoke it
  (`tempa config token revoke <id>` or `POST /v1/tenant/config-tokens/{id}/revoke`), then make a new one.
- What a token does is audited as `config-token:<name>` (`config.upload`, `config.publish`).

## Usage metering: migration 0031 (TEMPA-072)

- **Migration 0031** (on 0030) adds `usage_daily` (the metered days, counts only) and `decide_tally` (decide
  calls per day and pseudonym). Both are tenant tables with forced row-level security and in the tenant delete;
  `usage_daily` is in the export and the restore, the tally is not. Additive; `alembic downgrade 0030` drops
  both (the metered history only). After an image rollback the older tempa-api ignores the tables.
- **Nothing to configure.** The job runs in every replica every `TEMPA_USAGE_METERING_MINUTES` (60; 0 turns it
  off) for yesterday and today; it is idempotent, so replicas may overlap. It reads ClickHouse with the KPI
  reader (`TEMPA_CLICKHOUSE_*`); without ClickHouse only decide calls are metered.
- **After the deploy**, backfill what telemetry still holds (the events retention, 90 days by default), for
  example `POST /v1/operator/usage/run?from=2026-08-01&to=2026-11-02` or MCP `run_usage_metering`; decide calls
  before the deploy were never counted.
- Each decide call adds one upsert on `decide_tally`; a failure there is logged (`could not count a decide call
  of tenant …`) and never fails the decision.
- What is counted, how to read it and how billing reads it: [metering.md](metering.md). The operator console's
  **Usage** page (`/operator/usage`) shows every tenant for a period.

## Audit export and forwarding: migration 0045 (TEMPA-133)

- **Migration 0045** (on 0044) adds `audit_forwarding` (one destination per tenant and how far delivery got; a
  tenant table with forced row-level security, in the export, the restore and the delete) and the secret kinds
  `audit_webhook_secret` and `audit_otlp_credential` to `tenant_secrets`' check. Additive; `alembic downgrade
  0044` drops the table and those secrets. After an image rollback the older tempa-api ignores the table.
- **Nothing to configure for the export.** Platform owners download it from the Audit log page or
  `GET /v1/tenant/audit/export`, and check it with `tempa audit verify` ([audit.md](audit.md#export-tempa-133)).
- **Forwarding is off for every tenant** until its platform owner sets a destination. The job runs in every
  replica every `TEMPA_AUDIT_FORWARD_SECONDS` (60; 0 turns it off for the installation); replicas may overlap
  (the tenant's row is locked while a batch is out). It needs the secret store (`TEMPA_SECRETS_KEK`): without
  it the destination's secret cannot be read and every delivery fails with that error.
- **Egress**: destinations are https on port 443, which the tempa-api egress policy already allows to public
  addresses ([deploy-hardening.md](operations/deploy-hardening.md#egress-allow-list)); nothing to open.
- A failing destination shows in `GET /v1/tenant/audit/forwarding` (`failures`, `last_error`) and in tempa-api's
  log (`audit forwarding of tenant … failed: …`, never a secret).

## Notifications: migration 0060 (TEMPA-279)

Tempa mails approvers, draft authors, people who manage members, team leads and node admins when something
needs them, through the installation's mail transport ([Outgoing mail](#outgoing-mail-smtp-tempa-063)). Each
person chooses which mails they get under **Me > Notifications** in tempa-web (`GET` and
`PUT /v1/me/notifications`); the defaults follow their roles.

| Mail | Who gets it | Default |
|------|-------------|---------|
| A draft awaits your approval | `config.approve` on the node the draft's changes lie under (or above), not its authors and not who approved already; once the draft stayed unchanged for `TEMPA_NOTIFICATION_QUIET_MINUTES` (10), and again for each new revision that needs approval | on |
| Your draft was approved, published or discarded | the draft's other authors (not who did it) | on |
| A join request waits | `member.write` on the node the person asks to join; the mail names the domain, not the person | on |
| An exception request awaits you | `config.approve` on the requester's node, not the requester; while the request is open. The mail names the node, tool and policies, never the requester, the reason or the command | on |
| Your exception request was decided | the requester, when an approver made a draft from it or declined it (a withdrawn request mails nobody) | on |
| Weekly team digest | `kpi.read`: per team in their part of the tree, enrolment, stale devices, active use and denials last week against the week before (the last two need the telemetry store) | platform owners, node admins, team leads |
| Fleet alerts | `device.read`: once a day at most, when their part of the tree has at least `TEMPA_NOTIFICATION_ALERT_STALE_DEVICES` (5) stale devices, `TEMPA_NOTIFICATION_ALERT_BEHIND_DEVICES` (5) devices on an older config, or `TEMPA_NOTIFICATION_ALERT_DENIALS` (100) denials in 24 hours | off: each person turns it on (while a threshold stays passed it mails every day; the weekly digest has the same counts) |

Digests and alerts carry counts per team only, never a developer's name or address. Mails link to tempa-web
(`TEMPA_WEB_URL`) and never carry a token. A Slack or Teams
channel per tenant is not part of this (decided in refinement).

- **Migration 0060** (on 0058) adds three tenant tables with forced row-level security, in the export, the
  restore and the delete: `notification_events` (the outbox: a change writes its event in its own transaction,
  unique per tenant, kind, subject and period), `notification_deliveries` (one mail for one person, unique per
  tenant, kind, subject, period and person) and `notification_settings` (each person's choices). Additive;
  `alembic downgrade 0058` drops them. After an image rollback the older tempa-api ignores them.
- **The job** runs in every replica every `TEMPA_NOTIFICATION_SECONDS` (60; 0 turns it off for the
  installation), one tenant at a time in a session bound to it. Events and pending mails are claimed with
  `FOR UPDATE SKIP LOCKED`, so a second replica takes other rows; digests and alerts are written by one replica
  per tenant at a time (a transaction-level advisory lock), checked at most every 15 minutes per replica. The
  unique keys make a retried run, a second replica or an event handled twice write and send nothing twice. A
  mail is marked sent in the transaction that sent it; only a replica killed between the transport's answer and
  that commit can send one mail again.
- **The digest day** is each person's (Monday unless they chose another), in Europe/Amsterdam, from
  `TEMPA_NOTIFICATION_DIGEST_HOUR` (8). The alert's day is an Amsterdam day too.
- **Without a mail transport** (`TEMPA_MAIL_TRANSPORT=none`) nothing is sent: due events are marked handled
  without mails, no digest or alert is written, and the settings page says that mail is not configured. With
  `console` the mails go to the API log (development).
- **Failures**: a refused mail is retried after 1, 4, 16 and 64 minutes and then marked `failed`; tempa-api
  logs `notification <id> (<kind>) failed: <the transport's error>` (never a credential). Sent and failed
  mails and handled events are deleted after `TEMPA_NOTIFICATION_RETENTION_DAYS` (30).

## Status page and incidents: migration 0032 (TEMPA-131)

- **Migration 0032** (on 0031) adds `incidents` (global, row-level security forced with the `system_only`
  policy, like `telemetry_deletions`; not tenant data, so not in any export or delete). Additive;
  `alembic downgrade 0031` drops it (the audit log keeps who posted what).
- **Public**: tempa-web `/status` needs no session; tempa-api `GET /v1/status` is unauthenticated and cached
  for 15 seconds per replica, so a crowd of readers costs one database read per interval. `/readyz` now lists
  its `components` (`{"database": "ok"}`), which the API's status follows.
- **Operators** post incidents in `/operator/incidents` (or MCP); every change is audited in the home tenant.
  Customer e-mails are drafted by tempa-api and sent by a person: nothing to configure, no SMTP needed.
- The process (severities, roles, templates, who gets the e-mail): [operations/incidents.md](operations/incidents.md).

## Plans: migration 0033 (TEMPA-071)

- **Migration 0033** (on 0032) adds `tenants.plan` (nullable: every existing tenant is on the catalogue's
  default plan). Additive and idempotent; `alembic downgrade 0032` drops the column (every tenant back on the
  default; the audit log keeps who set which plan). After an image rollback the older tempa-api ignores it.
- **The catalogue** ships in the image (`modules/cloud/tempa_cloud/plans/catalogue.yaml`, `status: proposal` until
  TEMPA-070). `TEMPA_PLAN_CATALOGUE` points at another file (mounted from a ConfigMap); an invalid catalogue
  stops tempa-api at startup with the file and the problem in the log, so a bad file never goes live.
- **After the deploy**, put the home tenant (and any tenant on another agreement) on its plan, for example
  `PUT /v1/operator/tenants/acme/plan {"plan": "partner"}`. Nothing is refused because of a plan: being
  over shows in the API and the Plan card only.
- What the plans include and who changes them: [plans.md](plans.md).
- **Soft limits** (TEMPA-075): `TEMPA_PLAN_ENFORCEMENT` is `soft` by default (notices for platform owners
  only). `hard` also refuses new invites while a tenant is over its developer limit; leave it off until the
  tiers are decided and billing exists. No setting ever stops a developer's session
  ([plans.md](plans.md#soft-limits-tempa-075)).

## Billing through Stripe: migration 0034 (TEMPA-073)

- **Migration 0034** (on 0033) adds `billing_accounts` (a tenant's Stripe customer and subscription, Stripe ids
  only) and `billing_seat_reports` (the seats reported per tenant and month). Both are tenant tables with forced
  row-level security, in the tenant export and delete. Additive and idempotent; `alembic downgrade 0033` drops
  both (Stripe keeps its customers and subscriptions; the audit log keeps what billing changed). After an image
  rollback the older tempa-api ignores them.
- **Off until these steps are done** (per environment; staging uses Stripe's test mode, production live mode;
  tempa-api refuses a live key on a host that is not in `TEMPA_PRODUCTION_HOSTS`):
  1. **Stripe account**: your company's business details, payout account, and the branding on invoices and Checkout.
  2. **Products and prices** (Product catalogue): one product per sold plan, with recurring per-unit prices in
     EUR, excluding tax (`tax_behavior: exclusive`), and on each price the **lookup key** the catalogue names
     (the cloud module's operations docs list them). Other values: change the catalogue first.
  3. **Customer portal** (Settings → Billing → Customer portal): save a configuration (payment methods,
     invoice history, cancellation at the period end; plan switching between the catalogue's prices is
     TEMPA-074). Without a saved configuration the portal answers 502.
  4. **Stripe Tax** (optional, recommended): origin address, the EU OSS registration, then
     `TEMPA_STRIPE_TAX=true`. Off: prices are charged without tax.
  5. **Invoices and receipts**: Settings → Customer e-mails: let Stripe e-mail invoices and receipts. Tempa
     sends nothing itself.
  6. **Webhook endpoint** (TEMPA-077): `https://<host>/v1/billing/webhook`, API version
     `TEMPA_STRIPE_API_VERSION` (`2025-03-31.basil`); its signing secret (`whsec_...`) is the second key below.
  7. **Keys in the vault** (your secret store, through an `ExternalSecret`): `TEMPA_STRIPE_SECRET_KEY` (a
     restricted key with write access to Customers, Checkout Sessions, Customer portal, Subscriptions and read
     access to Prices and Invoices is enough) and `TEMPA_STRIPE_WEBHOOK_SECRET`. Both or neither: one alone
     stops tempa-api at startup, as does a catalogue that sells no plan through Stripe.
- **Plain settings** (no secret): `TEMPA_STRIPE_TAX` (false), `TEMPA_STRIPE_API_VERSION`,
  `TEMPA_BILLING_SEAT_REPORT_HOURS` (6; 0 turns the seat job off).
- **Seats** are reported from the 2nd of each month for the month before; check `billing.seats` in a tenant's
  audit log, or run `POST /v1/operator/billing/seats/run?month=YYYY-MM` (MCP `run_seat_report`) after an outage.
- **Deleting a tenant** leaves its Stripe customer alone: cancel the subscription in Stripe first.
- How it works: the cloud module's billing documentation.

### Webhooks and dunning: migration 0037 (TEMPA-077)

- **Migration 0037** (on 0036, the signups migration) adds `billing_events` (global, `system_only`: Stripe
  event ids and outcomes), `billing_notices` and `billing_invoices` (tenant tables, forced RLS, in the export and delete), the dunning
  columns on `billing_accounts`, and `billing` as a value of `tenants.suspended_by`. Additive and idempotent;
  `alembic downgrade 0036` drops them and turns a billing suspension into an operator's (nobody is
  reactivated by a downgrade).
- **Webhook endpoint in Stripe** (Developers → Webhooks → Add endpoint): `https://<host>/v1/billing/webhook`,
  API version `2025-03-31.basil`, events `customer.subscription.created`, `customer.subscription.updated`,
  `customer.subscription.deleted`, `invoice.paid`, `invoice.payment_failed`. Its signing secret is
  `TEMPA_STRIPE_WEBHOOK_SECRET` in the vault. Check deliveries in Stripe's dashboard; tempa-api answers 400 to a
  bad signature, `duplicate` to a redelivery, 409 while an event is being processed and 502 when it could not
  read Stripe (Stripe retries).
- **Settings** (plain): `TEMPA_STRIPE_WEBHOOK_TOLERANCE_SECONDS` (300), `TEMPA_BILLING_SUSPEND_AFTER_GRACE`
  (false: notices only; true: suspend after the plan's `payment_grace_days`). Decide the second per environment
  before turning it on in production.
- **Dunning e-mails** are drafts: the operator console's tenant billing (`GET /v1/operator/tenants/{id}/billing`,
  MCP `get_tenant_billing`) lists them with their recipients; send them yourself. A billing suspension is lifted
  by the next paid invoice, or by an operator's reactivate.

### Plan changes: migration 0039 (TEMPA-074)

- **Migration 0039** (on 0037) adds `trial_end`, `trial_used`, `pending_plan`, `pending_interval`, `pending_at`
  and `plan_until` to `billing_accounts` (nullable, `trial_used` false). Additive and idempotent; `alembic
  downgrade 0037` drops them (a waiting downgrade is forgotten; Stripe's subscription stays as it is).
- **In Stripe**: the customer portal may also let customers switch plans; turn plan switching **off** there so
  plan changes go through Tempa (downgrades at the period end, the over-limit notices), or keep its options to
  the catalogue's prices. Trials need nothing in Stripe: Checkout asks for the card and Stripe charges at the
  trial's end.
- **The job** (hourly, every replica; each tenant's billing row is claimed with `FOR UPDATE SKIP LOCKED`, so
  one replica calls Stripe and audits it) applies due downgrades and grace ends; a failure is logged
  (`billing: the plan change of tenant … failed`) and retried the next hour.

### Partner billing: migration 0041 (TEMPA-170)

- **Migration 0041** (on 0040, the funnel analytics migration) adds `tenants.billed_to` (`client` for every
  tenant, checked) and `billing_seat_reports.breakdown` (a partner's seats per tenant). Additive and
  idempotent; `alembic downgrade 0040` drops both (every client pays for itself again).
- **In Stripe**: a product and price for the Partner plan with the lookup key `tempa_partner_month` (per
  developer, monthly, the wholesale price). Different wholesale prices per partner need their own prices and
  catalogue keys (a decision for TEMPA-070).
- Partners choose per client in tempa-web (Clients → a client → Billing) or with MCP `set_client_billing`.

## The GitHub App (TEMPA-080)

No migration (a tenant's installation is a key in its platform settings). The app stays off until these steps
are done; tempa-api never has made-up credentials.

1. **Register the app** on GitHub, once per environment, under your organisation (Settings → Developer
   settings → GitHub Apps → New GitHub App):
   - Name: for example `Acme Tempa` (production) and `Acme Tempa staging` (staging); app names are unique
     on GitHub. The slug GitHub makes from it is `TEMPA_GITHUB_APP_SLUG`.
   - Homepage URL: `https://tempa.example.com` (staging: `https://tempa.staging.example.com`).
   - Callback URL: `https://<web host>/api/config/github-app/setup`, and tick **Request user authorization
     (OAuth) during installation** (TEMPA-228): GitHub then sends the installing person back there with an
     OAuth code, which proves the installation is theirs before Tempa binds it. (This replaces the Setup URL;
     **Redirect on update** on.) Leave **Expire user authorization tokens** on; no device flow.
   - Webhook: active, URL `https://<api host>/v1/config/github-app/webhook`, secret: `openssl rand -base64 48`.
   - Repository permissions: **Contents: read-only**, **Commit statuses: read and write**, **Pull requests:
     read-only**, Metadata: read-only (always). Nothing else, no organisation or account permissions. For
     pull requests from Tempa (TEMPA-089) and exports to a branch (TEMPA-090) raise **Contents** and **Pull
     requests** to **read and write**; installations then accept the new permissions on GitHub.
   - Events: **Push**, **Pull request** (installation events come without subscribing).
   - Where can it be installed: **Any account**.
2. **Generate a private key** on the app's page (a `.pem` download) and note the **App ID**, the **Client ID**,
   and generate a **client secret**.
3. **Vault** (your secret store, per environment): a secret `tempa-github-app` with `app-id`, `slug`,
   `private-key` (the PEM, newlines kept), `webhook-secret`, `client-id` and `client-secret`; delete the
   downloaded `.pem`.
4. **ExternalSecret** in the GitOps repo (PR, staging first): map them to `TEMPA_GITHUB_APP_ID`,
   `TEMPA_GITHUB_APP_SLUG`, `TEMPA_GITHUB_APP_PRIVATE_KEY`, `TEMPA_GITHUB_APP_WEBHOOK_SECRET`,
   `TEMPA_GITHUB_APP_CLIENT_ID` and `TEMPA_GITHUB_APP_CLIENT_SECRET` in tempa-api's environment. tempa-api
   refuses to start with half of the first four, or one of the last two without the other. Without the client
   id and secret the app keeps working for bound tenants, and binding a new installation answers 503.
5. **Ingress**: the IngressRoute must route `/v1/config/github-app/webhook` to tempa-api (like
   `/v1/config/webhook`) and `/api/config/github-app/setup` to tempa-web.
6. **Check on staging**: Config → Config source shows **Install the GitHub App**; install it on a test repo, see the
   binding, point a test tenant's source at it (`credentials: github_app`), push, open a pull request and see the
   `tempa/config` status. Then promote to production.

Rotating: generate a new private key on GitHub, update the vault, let the pods restart, then delete the old key
on GitHub. The webhook secret: change it on GitHub and in the vault together.

## Library pack subscriptions: migration 0026 (TEMPA-118)

- **Migration 0026** (on 0024) adds `library_subscriptions` (a tenant table, forced row-level security, in the
  tenant export and delete) and `config_drafts.description`. Additive; `alembic downgrade 0024` drops both (the
  subscribed packs stay in the tenants' configs under `packs/`; only the records of who subscribed go).
- **Update proposals** run in every replica every `TEMPA_LIBRARY_PROPOSAL_HOURS` (6; 0 turns the periodic run
  off) and after an operator publishes a new pack version. A subscription's row is locked while it is looked
  at, so replicas make one proposal. The log says `library update proposals: {...}` when it made or failed one
  (INFO), and `update proposal for <pack> of tenant <t> refused: ...` (WARNING) when its draft could not be
  made (for example the tenant has 50 open drafts).
- **After an image rollback** the older tempa-api ignores `packs/`: the live version keeps working (profiles
  come from its stored snapshot, which has the pack's assets), but a new version whose settings name pack
  assets fails its validator until the image is back.

## A partner's standards as packs for its clients (TEMPA-169)

No migration: a partner's packs use the library tables of 0023 (publisher = the partner tenant), its content
settings are a key (`partner_content`) in its platform settings. See [library.md](library.md#partner-packs-tempa-169).

**Publish a partner's content to its clients** (staging first; the partner `acme` from
[Partner tenants](#partner-tenants-tempa-168); a partner admin of `acme` does all of it, no operator token):

1. **Make the packs.** Take the partner's own standards, skills and guardrails from its config repo into pack
   folders (the [pack format](library.md#the-pack-format)) with `publisher: acme` in each `pack.yaml`. Nothing
   that belongs to one client (its name, its Entra ids) goes in: check locally with
   `uv run python -m tempa_config validate-pack <dir> --forbid <client names>`.
2. **Set the forbidden words once** (the client names, so no pack ever carries one into another client):
   MCP `set_default_client_packs(packs=[], forbid=["globex", "initech"])`, or
   `PUT /v1/partner/library/settings`.
3. **Publish**, logged in with the CLI as the partner admin (`tempa login --endpoint
   https://tempa.staging.example.com --tenant acme`):
   `tempa library publish --partner ./packs/acme-python --endpoint https://tempa.staging.example.com`. New packs
   are `partner_clients`: every client of the partner sees them in its library, labelled "from Acme"; other
   tenants do not. `--visibility private` keeps a pack to the partner while it is being tried out. Or MCP
   `publish_partner_pack` (base64, 10 MiB).
4. **Default packs for new clients**: `set_default_client_packs(packs=[{"pack": "acme-python"},
   {"pack": "acme-guardrails", "adopt_defaults": true}], auto_publish_initial=false)`. A client created from
   then on gets one draft "Initial setup from Acme: ..." with its first config and those packs; its platform
   owner (or a consultant with a role there) reviews and publishes it. With `auto_publish_initial: true` that
   initial setup is published at once; nothing later ever is.
5. **Existing clients** subscribe themselves (Config → Library packs, or `subscribe_pack`), or a consultant with
   a role in the client does it there.
6. **New versions**: publish again with a higher version; every client that subscribes gets a draft "Update
   <pack> to <version>" (right away, and the 6-hourly job catches up). **Clients → Packs for your clients**
   (`/partner`) shows per client the pinned version and whether a proposal waits; `list_client_pack_status`
   in MCP. A broken version: `yank_partner_pack` (clients pinned to it see a warning).

**What the partner never gets:** a client's own config, its nodes or drafts. The overview is versions and
statuses only; a client's data reaches the partner only through the audited client export.

## Content-Security-Policy (TEMPA-175)

tempa-web and tempa-api send a Content-Security-Policy ([web.md](web.md#content-security-policy-tempa-175)).
Both start in report-only mode: nothing is blocked except framing, plugins and `<base>`. Once staging has
been used on every page type with no `csp violation:` lines in tempa-web's logs and nothing in the browser
console, set `TEMPA_WEB_CSP_MODE=enforce` on tempa-web and `TEMPA_CSP_MODE=enforce` on tempa-api in the
deployment, staging first, then production. To go back, remove both variables (or set `report-only`); no restart of anything else is
needed.

## First-run checklist: migration 0046 (TEMPA-106)

Migration 0046 adds `tenants.onboarding_dismissed_at` and `tenants.onboarding_dismissed_by`: whether (and by
whom) a tenant's platform owner hid the first-run checklist ([onboarding.md](onboarding.md#for-platform-owners-the-first-run-checklist)).
Additive and idempotent; no setting, nothing to fill in. The checklist's progress is derived on every read
from devices, config versions and the decide tally, so nothing else is stored. Rollback: the previous image
ignores the columns; `alembic downgrade 0045` drops them (every checklist shows again).

## Rollback

| What | How |
|------|-----|
| A bad config | `POST /v1/config/rollback {"sha": "<earlier published sha>"}` (or `{"version": "<version id>"}`, for a version of any source) as `platform_owner` (or tempa-web). Takes effect at each developer's next sync; the next merge publishes on top of it. Revert the commit in the config repo too, or the next push republishes it. |
| A withdrawn asset | the kill list (`/v1/kill-list`), which drops an asset from every profile at once |
| A bad release | a PR in the GitOps repo setting both image tags (for example the `newTag` values in `kustomization.yaml`) back to the previous tag. On staging, stop the image updater from rolling forward again (hold or close its next PR, or pause its automatic merge). Image rollback does not undo migrations; to roll back to a release before migration 0005, downgrade to 0004 first (see [Row-level security](#row-level-security-tempa-051)). |
| A bad migration | fix forward with a new migration. Restore from the managed database's backup (production, daily) only for data loss, and accept that everything since the backup is lost. |

## Backups, restore and disaster recovery

What is backed up, the proposed RPO and RTO, the whole-installation restore, the per-tenant restore
(`python -m tempa_api.restore tenant` from an export) and the restore drill are in
[operations/backup-restore.md](operations/backup-restore.md) (TEMPA-130).

## Key rotation

| Secret | Rotation | Consequence |
|--------|----------|-------------|
| `signing-key` | New key with a **new** `key-id` in the vault; add the old `{key_id, public_key}` to `TEMPA_SIGNING_PUBLIC_KEYS` in `deployment-api.yaml`; keep it there until every profile signed with it has expired (`profile_ttl`, default 7 days); then remove it. | Without the overlap, the CLI rejects cached profiles that still carry the old signature until it syncs again. |
| `token-secret` | Replace the value and roll tempa-api. | Every CLI access token (1 hour) becomes invalid at once; clients refresh with their refresh token (stored hashed in Postgres, unaffected). |
| `telemetry.token-secret` | Replace and roll. | Telemetry tokens (1 hour) fail with 401 until the CLI fetches a new one (`tempa otel-headers` fetches when needed); a short gap in telemetry. |
| `telemetry.collector-token` | Replace; the ExternalSecret updates the api and collector Secrets together; roll both. | Ingest answers 503 between the two rollouts; OTLP exporters retry. |
| `telemetry.pseudonym-secret` | **Only on a leak.** | Every developer gets a new pseudonym: per-user history in ClickHouse breaks at the rotation and old rows can no longer be linked to a person, even for a lawful request. |
| `sso` client secret | Through Terraform (`azuread_application_password`), never by hand. | Rewrites `<vault>/sso`; ESO refreshes within the hour; roll both pods. |
| `github.token` | New fine-grained token, replace, roll. Set a calendar reminder for its expiry. | Config publishing stops while it is expired. |
| `web-session-secret` | Replace and roll tempa-web. | Everyone is signed out of tempa-web. |
| `secrets-kek` | New key as `kek`, the old one as `kek-previous`, roll, `python -m tempa_api.secret_store rewrap`, then remove `kek-previous` and roll ([runbook](#tenant-secrets-tempa-053)). | None while both keys are set. Dropping the old key before the re-wrap makes the secrets it wraps unreadable (absent) until it is back. |

ExternalSecrets refresh hourly (`refreshInterval: 1h`) and env vars are read at start, so after a change
either wait for the refresh or trigger it, then restart the deployment (`kubectl rollout restart`, or Argo
CD's Restart action).

## Audit log verification

Each tenant has its own hash chain (TEMPA-051): a row's `prev_hash` is the hash of the tenant's previous row,
and the first row of a tenant starts from the genesis hash. `python -m tempa_api.audit verify` runs in the
system context, recomputes every tenant's chain and exits non-zero at the first row that was edited, removed
or re-ordered, naming its tenant. The CronJob to deploy, with its NetworkPolicy and the alerting options, is in
[deploy-hardening.md](operations/deploy-hardening.md#audit-verify-cronjob) (TEMPA-174); not deployed yet. In
short (same image and DB secret as tempa-api, daily):

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: tempa-audit-verify
spec:
  schedule: "17 3 * * *"
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      backoffLimit: 0
      template:
        metadata:
          labels:
            app: tempa-audit-verify
        spec:
          restartPolicy: Never
          automountServiceAccountToken: false
          securityContext: { runAsNonRoot: true, runAsUser: 10001, runAsGroup: 10001, seccompProfile: { type: RuntimeDefault } }
          containers:
            - name: verify
              image: ghcr.io/devleaps/tempa-api:pr-1   # kustomize sets the tag
              command: ["python", "-m", "tempa_api.audit", "verify"]
              securityContext: { allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: { drop: [ALL] } }
              env:
                - name: TEMPA_DATABASE_URL
                  valueFrom: { secretKeyRef: { name: tempa-db, key: databaseUrl } }
          imagePullSecrets:
            - name: ghcr-credentials
```

A failed run should alert (for example through Argo CD notifications or a Slack webhook); a broken
chain is an incident: preserve the database, compare against the latest backup, and find out who had owner
access.

## Data protection and residency

- **Where data lives**: record in the DPIA the provider and region of Postgres, the clusters, ClickHouse (in
  the cluster or a managed service), the secret store and the identity provider (your Entra tenant, or your
  OIDC provider). Keep them in one jurisdiction when residency matters (for example all in an EU region, so
  nothing leaves the EU except what Entra itself processes).
- **Personal data in Postgres**: accounts (primary e-mail, name) and their identities (provider, the
  provider's subject such as the Entra directory and object id, e-mail, last login), both global across
  tenants and reachable only by sign-in (auth.md, "Accounts, identities and memberships"); e-mail sign-in
  requests (an address, for a day after the link expires, [migration 0013](#e-mail-sign-in-migration-0013));
  users per tenant
  (Entra object id, e-mail, name), their roles, devices (name, OS, CLI
  and harness versions, last seen), and the audit log (actor e-mail per change). The audit log is append-only
  by design, so a GDPR erasure request of one person cannot remove rows from it; record that as the legal
  basis (accountability, legitimate interest) in the DPIA. A tenant that leaves gets everything with the
  export and is then deleted whole, its audit log and its telemetry included
  ([Tenant lifecycle](#tenant-lifecycle-tempa-055)).
- **Telemetry in ClickHouse**: pseudonymised per tenant with `TEMPA_TELEMETRY_PSEUDONYM_SECRET`
  (`user.email`, `host.name` and similar never arrive in clear); prompt and tool content are dropped unless a
  node opts in (`log_prompts`, `log_tool_details`), both in tempa-api and again in the collector. Rows expire
  after the tenant's retention: its own setting, else `retention_days` in `tenant.yaml`, else 90 days for
  events and 396 for aggregates (`TEMPA_TELEMETRY_RETENTION_*_DAYS`), never longer than the plan's
  `telemetry_retention_days`; the retention purge deletes older rows written before a change
  ([telemetry.md](telemetry.md#retention)). Tenants share the tables; ClickHouse row policies let the KPI reader see
  only the tenant tempa-api binds per query. See [telemetry.md](telemetry.md#tenant-isolation-in-clickhouse).
- **Re-identification** for a lawful request: compute the pseudonym of a known address with the secret
  (`api/tempa_api/telemetry/pseudonym.py`); only people with access to the production `telemetry` vault can.
  Keep ClickHouse query access and vault access with different people.
- **KPIs** never go below team level (see [kpis.md](kpis.md)).
- **Backups**: production Postgres keeps daily backups (at least 7 days); ClickHouse backups follow your own
  volume snapshots or the managed service's settings.
  Retention TTLs do not reach into backups; note the backup window in the DPIA.
