# Tempa Helm chart

Installs Tempa on Kubernetes: tempa-api, tempa-web, the database migrations, and optionally an OpenTelemetry
Collector and a ClickHouse server. Story: TEMPA-332. Devleaps runs its own installation from the same chart.

| Part                                                   | Runs as                                                                                | Default                                     |
| ------------------------------------------------------ | -------------------------------------------------------------------------------------- | ------------------------------------------- |
| tempa-api                                              | Deployment `<release>-api`, port 8000                                                  | 2 replicas, `/readyz` and `/healthz` probes |
| migrations                                             | init container `migrate` in every tempa-api pod (`tempa-admin migrate`), or a hook Job | init container                              |
| tempa-web                                              | Deployment `<release>-web`, port 3100                                                  | 2 replicas                                  |
| telemetry store                                        | Postgres (tempa-api's own database), ClickHouse, or none                               | Postgres                                    |
| OpenTelemetry Collector                                | Deployment `<release>-otel-collector`, internal only                                   | off (needed for ClickHouse and `none`)      |
| ClickHouse                                             | StatefulSet `<release>-clickhouse`                                                     | off                                         |
| Postgres                                               | StatefulSet `<release>-postgresql`, **for evaluation only**                            | off: bring a managed Postgres 16+           |
| audit jobs                                             | CronJobs `<release>-audit-verify` and `<release>-audit-purge`, daily                   | on                                          |
| routing                                                | three Ingresses, or one Traefik IngressRoute                                           | Ingress                                     |
| NetworkPolicies, PodDisruptionBudgets, topology spread |                                                                                        | on                                          |

Every container runs as a non-root user with a read-only root filesystem, no privilege escalation and every
capability dropped, with an `emptyDir` where it writes; no service account token is mounted.

## Install

The chart is published with every Tempa release as an OCI artifact; its version is the release without the `v`.

```sh
helm install tempa oci://ghcr.io/devleaps/charts/tempa --version 0.47.0 \
  --namespace tempa --create-namespace -f my-values.yaml
```

From a checkout: `helm install tempa deploy/helm/tempa -n tempa -f my-values.yaml`.

The least `my-values.yaml` sets:

```yaml
host: tempa.example.com
tenant:
  id: acme
secrets:
  api: { existingSecret: tempa-api }
  migrate: { existingSecret: tempa-migrate }
  web: { existingSecret: tempa-web }
ingress:
  className: nginx
  annotations:
    cert-manager.io/cluster-issuer: letsencrypt
```

`helm install` prints the first steps (`templates/NOTES.txt`): check the installation with `tempa-admin doctor`
and `helm test tempa`, invite the first platform owner with `tempa-admin bootstrap-owner you@example.com`, and
log developers in with `tempa login --endpoint https://tempa.example.com --default`.

`values.yaml` documents every value; `values.schema.json` refuses an unknown or malformed one, and the templates
refuse combinations that cannot work (for example ClickHouse as the store without a ClickHouse).

## Editions

Every release has images per edition, with the same tags ([releases.md](../../../docs/releases.md#images)):
`tempa-community-*` (no modules), `tempa-enterprise-*` (the enterprise modules, active with a licence) and
`tempa-cloud-*`. The chart's default stays `ghcr.io/devleaps/tempa-api` and `tempa-web`. To run Enterprise, set
both repositories (the tag stays the chart's appVersion) and add the [licence](#enterprise-licence):

```yaml
api:
  image:
    repository: ghcr.io/devleaps/tempa-enterprise-api
web:
  image:
    repository: ghcr.io/devleaps/tempa-enterprise-web
```

tempa-api and tempa-web always come from the same edition and release. `/.well-known/tempa.json` reports the
edition that runs; without a licence the Enterprise images run as Community.

## Secrets

Each container reads its Secret with `envFrom`: the keys are the environment variable names. That is the format
`tempa-admin init-secrets` writes, so a new installation can start from it:

```sh
docker run --rm ghcr.io/devleaps/tempa-api:v0.47.0 tempa-admin init-secrets --format env > tempa.env
# add TEMPA_DATABASE_URL (the app role) and your login and mail credentials, then:
kubectl -n tempa create secret generic tempa-api --from-env-file=tempa.env
kubectl -n tempa create secret generic tempa-web --from-literal=TEMPA_WEB_SESSION_SECRET="$(grep ^TEMPA_WEB_SESSION_SECRET= tempa.env | cut -d= -f2-)"
kubectl -n tempa create secret generic tempa-migrate --from-literal=TEMPA_DATABASE_URL='postgresql+psycopg://tempa_owner:...@db.example.com:5432/tempa?sslmode=verify-full'
rm tempa.env
```

| Secret            | Keys                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `secrets.api`     | `TEMPA_DATABASE_URL` (the app role, `postgresql+psycopg://...`), `TEMPA_TOKEN_SECRET`, `TEMPA_SIGNING_KEY_ID`, `TEMPA_SIGNING_PRIVATE_KEY`, `TEMPA_TELEMETRY_TOKEN_SECRET`, `TEMPA_TELEMETRY_PSEUDONYM_SECRET`, `TEMPA_OTEL_COLLECTOR_TOKEN`, `TEMPA_SECRETS_KEK`; the logins you use (`TEMPA_ENTRA_CLIENT_SECRET`, `TEMPA_OIDC_CLIENT_SECRET`, `TEMPA_GOOGLE_CLIENT_SECRET`, `TEMPA_GITHUB_CLIENT_SECRET`); mail (`TEMPA_SMTP_PASSWORD` or `TEMPA_GRAPH_CLIENT_SECRET`); `TEMPA_GITHUB_TOKEN` for a config repository |
| `secrets.migrate` | `TEMPA_DATABASE_URL` as the schema owner. Loaded after the api Secret, so it wins in the migrations                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `secrets.web`     | `TEMPA_WEB_SESSION_SECRET`; `TEMPA_WEB_ENTRA_CLIENT_SECRET` for a Microsoft sign-in                                                                                                                                                                                                                                                                                                                                                                                                                                    |

Three ways to provide them:

- **Your own Secrets** (`secrets.<name>.existingSecret`), made by hand, Sealed Secrets, SOPS or a CSI driver.
- **External Secrets** (`externalSecrets.enabled`): the chart writes an `ExternalSecret` per Secret; `data`,
  `dataFrom` and `template` are passed through as written, so any store and any key layout works.
- **From values** (`secrets.create` with `secrets.<name>.values`): only for a test. The values end up in the Helm
  release.

Two database logins, as in [operations.md](../../../docs/operations.md#database-roles-tempa-172): the migrations
run as the schema owner and grant `migrate.appRole` (`tempa_app`) rows only, and tempa-api connects as that role,
so it can neither change the schema nor switch off row-level security. Create the role in your Postgres first
(`CREATE ROLE tempa_app LOGIN PASSWORD '...'`). With one login only, leave `secrets.migrate` empty and set
`migrate.appRole: ""`.

ClickHouse passwords (`clickhouse.auth.existingSecret`, keys `writer`, `reader`, `deleter`, and `admin` for the
bundled server) are generated by the chart when you do not set one. Helm keeps them across upgrades; `helm template`
and GitOps tools cannot read the cluster, so set an existing Secret there.

### Enterprise licence

Enterprise modules run only with a licence from Devleaps ([licence.md](../../../docs/licence.md)); Community needs
none. Put the licence file in a Secret of its own and name it in `licence.existingSecret`:

```sh
kubectl -n tempa create secret generic tempa-licence --from-file=licence=example.licence
```

```yaml
licence:
  existingSecret: tempa-licence
  key: licence # the key that holds the file (default)
```

The chart mounts it read-only in tempa-api at `/etc/tempa/licence/licence` and sets `TEMPA_LICENCE_FILE` to that
path. tempa-api reads it again every day, and Kubernetes updates a mounted Secret in place, so a renewed licence
(`kubectl create secret ... --dry-run=client -o yaml | kubectl apply -f -`) applies without a restart. Do not set
`TEMPA_LICENCE` or `TEMPA_LICENCE_FILE` in `api.env` as well: the chart refuses it, as tempa-api would. Check the
mounted licence with `kubectl exec deploy/tempa-api -- python -m tempa_api.licence verify /etc/tempa/licence/licence`;
the overview in tempa-web shows its state to platform owners.

## Settings

Plain settings go in `api.env` (`TEMPA_*`) and `web.env` (`TEMPA_WEB_*`). The chart sets the ones it can derive:
the public URLs, `TEMPA_PRODUCTION_HOSTS`, the tenant (`TEMPA_MODE` and `TEMPA_TENANT_ID`), the
telemetry store and its connections, and tempa-web's `TEMPA_API_URL`. For example a Microsoft Entra sign-in and
mail through SMTP:

```yaml
api:
  env:
    TEMPA_ENTRA_TENANT_ID: 00000000-0000-0000-0000-000000000000
    TEMPA_ENTRA_CLIENT_ID: 11111111-1111-1111-1111-111111111111
    TEMPA_ENTRA_AUDIENCES: '["api://11111111-1111-1111-1111-111111111111", "11111111-1111-1111-1111-111111111111"]'
    TEMPA_MAIL_TRANSPORT: smtp
    TEMPA_SMTP_HOST: smtp.example.com
    TEMPA_MAIL_FROM: Tempa <tempa@example.com>
web:
  env:
    TEMPA_WEB_ENTRA_TENANT_ID: 00000000-0000-0000-0000-000000000000
    TEMPA_WEB_ENTRA_CLIENT_ID: 11111111-1111-1111-1111-111111111111
    TEMPA_WEB_ENTRA_SCOPES: openid profile email offline_access api://11111111-1111-1111-1111-111111111111/access_as_user
```

`api.extraEnv`, `api.extraVolumes` and `api.extraVolumeMounts` take Kubernetes' own syntax, for example a CA
certificate for `sslmode=verify-full` mounted from a Secret (the migrations get the same mounts).

## Telemetry

| `telemetry.store`    | Tempa's screens read                           | Collector                                                                             | Also set                                                                                     |
| -------------------- | ---------------------------------------------- | ------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| `postgres` (default) | tempa-api's own Postgres                       | optional: `collector.enabled` with `collector.config` also sends it elsewhere         | nothing                                                                                      |
| `clickhouse`         | ClickHouse                                     | required; the chart's pipeline (`files/otel-collector-config.yaml`) writes ClickHouse | `clickhouse.bundled.enabled`, or `clickhouse.external` with `clickhouse.auth.existingSecret` |
| `none`               | nothing (the screens say where telemetry goes) | required, with your exporters in `collector.config`                                   | `collector.config`                                                                           |

`collector.config` is the collector's whole configuration. Keep the OTLP receiver behind
`bearertokenauth` with `token: ${env:TEMPA_COLLECTOR_TOKEN}`: the chart gives the collector that token from
tempa-api's Secret, so only tempa-api can send. Exporter credentials come from `collector.envFromSecrets`.

The bundled ClickHouse applies `files/clickhouse-views.sql` (retention, views, the reader's grant, the tenant row
policies) in a post-install and post-upgrade hook Job once the collector has created its tables. On an external
ClickHouse apply `deploy/clickhouse/views.sql` yourself as its administrator ([telemetry.md](../../../docs/telemetry.md)).
`files/` holds copies of `deploy/otel-collector/config.yaml` and `deploy/clickhouse/views.sql`; CI checks they
match.

## Routing

One host serves both: tempa-api gets `/v1/`, `/.well-known/` (except `/.well-known/security.txt`), `/device`,
`/mcp`, `/healthz` and `/readyz`; tempa-web everything else. The chart writes three Ingresses (tempa-api's paths,
tempa-web's catch-all, security.txt), so each can carry its own annotations: on Traefik give tempa-api's a router
priority (`ingress.apiAnnotations`, `traefik.ingress.kubernetes.io/router.priority: "1000"`) and security.txt a
higher one, or use `traefikIngressRoute.enabled`, which sets them. Tempa sends HSTS itself.

Rate limits key on the client address from `X-Forwarded-For` (`TEMPA_TRUSTED_PROXY_HOPS`, default 1): make sure
your ingress controller sees the real client address ([deploy-hardening.md](../../../docs/operations/deploy-hardening.md#client-addresses-behind-the-load-balancer)).

## Network policies

On by default, ingress only: tempa-web and tempa-api from `networkPolicy.ingressFrom` (empty: from anywhere;
set it to your ingress controller), tempa-api also from tempa-web, the collector from tempa-api, ClickHouse and
the bundled Postgres from their clients. `networkPolicy.egress.enabled` adds allow-lists: DNS, the release's own
workloads, `networkPolicy.egress.databaseCidr`, and the public internet on 443, 22, 587 and 465 only, never a
private, shared or link-local address.

## Upgrades

`helm upgrade` with the next chart version: tempa-api and tempa-web move together, the migrations run before the
new pods serve, and the old ones keep serving until the new ones are ready. Run
`kubectl exec deploy/tempa-api -- tempa-admin upgrade-check` before and after. Never run an older image against a
newer database. CI upgrades from the previous release's chart to every change's chart in kind
([releases.md](../../../docs/releases.md#the-upgrade-test)).

## Uninstall

`helm uninstall tempa` keeps the volumes (PersistentVolumeClaims of the StatefulSets) and the generated
ClickHouse and Postgres password Secrets, so a reinstall finds its data. Delete them by hand to remove everything.

## Development

```sh
helm lint deploy/helm/tempa -f deploy/helm/ci/minimal.yaml
helm template tempa deploy/helm/tempa -f deploy/helm/ci/clickhouse.yaml | kubeconform -strict -summary -
```

CI (`helm` job) lints and renders every file in `deploy/helm/ci/`, validates the output with kubeconform, and
installs the chart in kind with the images of the pull request, the bundled Postgres and `helm test`.
