# Tempa on one machine

Docker Compose and two scripts for a small installation on one Linux machine (TEMPA-334): tempa-api, tempa-web, the
migrations, Postgres, and Caddy for TLS, with ClickHouse and the OpenTelemetry Collector as an option. For
Kubernetes use the Helm chart (`deploy/helm/tempa`), for Azure the Terraform module.

## What you need

- A Linux machine with 2 CPUs, 4 GB of memory and 20 GB of disk (8 GB of memory with ClickHouse), for example
  Ubuntu 24.04.
- Docker Engine with the Compose plugin (`docker compose version` answers), bash 4 or later, git.
- A DNS name pointing to the machine, with ports 80 and 443 reachable from the internet, for the Let's Encrypt
  certificate. A test machine without one uses `TEMPA_TLS=internal` (Caddy's own CA, which browsers warn about).
- A login: Microsoft Entra (an app registration), your own OpenID Connect provider (Keycloak, Authentik, Okta), or
  the e-mail sign-in, which needs an SMTP relay.
- Optionally an SMTP relay for invites and notifications. Without one, an invite prints its link to pass on.

## Install

```sh
git clone https://github.com/Devleaps/tempa.git && cd tempa
git checkout v0.47.0          # the release to run
deploy/compose/production/install.sh
```

The script checks Docker, asks for the host name, your organisation's id, the first owner's e-mail address, mail
and the login, generates every secret with `tempa-admin init-secrets` (in the tempa-api image) and writes them to
`deploy/compose/production/.env` with mode 0600. It then starts Postgres, runs the migrations, starts the rest,
invites the first owner (`tempa-admin bootstrap-owner`) and prints the command developers log in with:

```sh
tempa login --endpoint https://tempa.example.com --default
```

Without questions (automation, CI): `install.sh --non-interactive` with the answers in the environment; the
script's header lists them. For example:

```sh
TEMPA_VERSION=v0.47.0 TEMPA_HOST=tempa.example.com TEMPA_TENANT_ID=acme TEMPA_OWNER_EMAIL=you@example.com \
TEMPA_SMTP_HOST=smtp.example.com TEMPA_SMTP_USERNAME=tempa TEMPA_SMTP_PASSWORD=... \
TEMPA_MAIL_FROM='Tempa <tempa@example.com>' TEMPA_LOGIN=email \
  deploy/compose/production/install.sh --non-interactive
```

Running it again is safe: it keeps `.env` as it is (secrets are never generated twice, which would make every
stored tenant secret unreadable), asks only for what is missing, and invites the first owner once. To change a
setting, edit `.env` and run `install.sh` (or `docker compose up -d`) again.

## Running it

Run `docker compose` from `deploy/compose/production/`:

| Task                        | Command                                                                                                         |
| --------------------------- | --------------------------------------------------------------------------------------------------------------- |
| State and logs              | `docker compose ps`, `docker compose logs -f api`                                                               |
| Check the installation      | `docker compose exec api tempa-admin doctor`                                                                    |
| Invite another owner        | `docker compose exec api tempa-admin bootstrap-owner someone@example.com`                                       |
| Upgrade                     | `./upgrade.sh v0.48.0`: sets the release in `.env`, pulls, migrates, restarts, runs `tempa-admin upgrade-check` |
| Back up Postgres            | `docker compose exec -T postgres pg_dump -U postgres -Fc tempa > tempa-$(date +%F).dump`                        |
| Restore into a new database | [backup-restore.md](../../../docs/operations/backup-restore.md)                                                 |

Back up `.env` with the database dumps, somewhere else: without its `TEMPA_SECRETS_KEK` the tenant secrets in a
backup cannot be read.

## Editions

Every release has images per edition, with the same tags ([releases.md](../../../docs/releases.md#images)):
`tempa-community-*` (no modules), `tempa-enterprise-*` (the enterprise modules, active with a licence) and
`tempa-cloud-*`. `compose.yaml` keeps running `tempa-api` and `tempa-web`. To run Enterprise, name its images in a
`compose.override.yaml` next to `compose.yaml` (the same file as for the licence below; `api` and `migrate` share
the api image), then `docker compose up -d`:

```yaml
services:
  api:
    image: ${TEMPA_IMAGE_REGISTRY:-ghcr.io/devleaps}/tempa-enterprise-api:${TEMPA_VERSION}
  migrate:
    image: ${TEMPA_IMAGE_REGISTRY:-ghcr.io/devleaps}/tempa-enterprise-api:${TEMPA_VERSION}
  web:
    image: ${TEMPA_IMAGE_REGISTRY:-ghcr.io/devleaps}/tempa-enterprise-web:${TEMPA_VERSION}
```

`upgrade.sh` keeps working: it changes `TEMPA_VERSION` in `.env`, which the override reads. `install.sh` runs
`tempa-admin` from `tempa-api` for the secrets; that is the same in every edition.

## Enterprise licence

Enterprise modules run only with a licence from Devleaps ([licence.md](../../../docs/licence.md)); Community needs
none. Put the licence file in a folder `licence/` next to `compose.yaml`, readable only by tempa-api's user (uid
10001):

```sh
mkdir -p licence && cp example.licence licence/licence
sudo chown -R 10001:10001 licence && sudo chmod 0500 licence && sudo chmod 0400 licence/licence
```

and mount it with a `compose.override.yaml` in the same folder, which Docker Compose (and so `install.sh` and
`upgrade.sh`) reads next to `compose.yaml`:

```yaml
services:
  api:
    environment:
      TEMPA_LICENCE_FILE: /etc/tempa/licence/licence
    volumes:
      - ./licence:/etc/tempa/licence:ro
```

Then `docker compose up -d api`. tempa-api reads the file again every day, so a renewed licence copied over it
(`sudo cp renewed.licence licence/licence`) applies without a restart. Both `licence/` and `compose.override.yaml` are in `.gitignore`. Check a
licence before you install it with `docker compose run --rm -v "$PWD/licence:/etc/tempa/licence:ro" api python -m
tempa_api.licence verify /etc/tempa/licence/licence`.

## How it fits together

| Service                                           | Image                        | Notes                                                                                                                                                                                                            |
| ------------------------------------------------- | ---------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `caddy`                                           | `caddy`                      | ports 80 and 443; TLS; tempa-api gets `/v1/`, `/.well-known/` (except `security.txt`), `/device`, `/mcp`, `/healthz`, `/readyz`, tempa-web the rest. No access log: tempa-api logs requests with tokens redacted |
| `api`                                             | `ghcr.io/devleaps/tempa-api` | connects as `tempa_app` (rows only, row-level security applies)                                                                                                                                                  |
| `web`                                             | `ghcr.io/devleaps/tempa-web` | calls tempa-api inside the Compose network                                                                                                                                                                       |
| `migrate`                                         | the tempa-api image          | `tempa-admin migrate` as the owner `tempa_owner`; run by the scripts                                                                                                                                             |
| `postgres`                                        | `postgres:16-alpine`         | creates both logins and the database on its first start (`postgres-init.sh`)                                                                                                                                     |
| `otel-collector`, `clickhouse`, `clickhouse-init` | profile `clickhouse`         | only with `TEMPA_TELEMETRY_STORE=clickhouse`; `clickhouse-init` applies `deploy/clickhouse/views.sql`                                                                                                            |

tempa-api, tempa-web and the collector run with a read-only root filesystem, no capabilities and
`no-new-privileges`. Telemetry goes to tempa-api's own Postgres by default; with ClickHouse, the collector writes
it there (the files it uses live in `deploy/otel-collector/` and `deploy/clickhouse/`, so keep the checkout).
