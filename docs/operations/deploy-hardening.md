# Deploy hardening (TEMPA-174)

Story: TEMPA-174, threat model T-CH-6, T-PLT-3 and T-DB-10.
Each part gives one component only the access it needs, so a compromise of one part does not spread.

The image changes are done in this repository. Everything else lives in your GitOps repo (the Kubernetes
manifests of [operations.md](../operations.md)) and is a **human-reviewed deploy**: a merge to `main` there is
live within minutes. This page gives the exact changes:

- Paths are relative to an environment's folder in the GitOps repo. Do staging first.
- After staging is checked, copy each change to production. The files should differ only in the host
  (`tempa.example.com` instead of `tempa.staging.example.com`).
- The Helm chart (`deploy/helm/tempa`) already sets the pod security rules and has both audit CronJobs; this
  page is for manifests of your own, and for what the chart leaves to the cluster.

| Part | Threat | Where | State in the core |
|------|--------|-------|-------------------|
| [Images](#images) | T-PLT-3 | `api/Dockerfile`, `web/Dockerfile` | done in TEMPA-174 |
| [Pod security](#pod-security) | T-PLT-3 | GitOps repo, every workload | checklist for every workload |
| [Image pinning by digest](#image-pinning-by-digest) | supply chain | GitOps repo, Dockerfiles | per installation: third-party images by digest; tempa images may stay on tags (below) |
| [HSTS](#hsts) | T-PLT-3 | `web/next.config.ts`, `api/tempa_api/security_headers.py` | done in TEMPA-230 |
| [security.txt route](#securitytxt-route) | T-PLT-3 | GitOps repo `ingress.yaml`, `deployment-web.yaml` | per installation, once you pick the contact |
| [Egress allow-list](#egress-allow-list) | T-PLT-3, T-GIT-1 | GitOps repo `network-policy.yaml` | per installation (TEMPA-234) |
| [ClickHouse users](#clickhouse-users) | T-CH-6 | GitOps repo, ClickHouse manifests | per installation (TEMPA-234: a different split than the original proposal, see the note) |
| [Postgres verify-full](#postgres-verify-full) | T-DB-14 | infrastructure repo (`psql-ca` vault), GitOps repo | per installation (TEMPA-234) |
| [Client addresses](#client-addresses-behind-the-load-balancer) | T-PLT-5 | the cluster's ingress controller (Traefik) | check per cluster; a cluster change, shared with other apps |
| [Funnel endpoint](#funnel-endpoint) | abuse | tempa-api, tempa-web, GitOps repo | done in TEMPA-234; the deployment sets the token |
| [Audit verify CronJob](#audit-verify-cronjob) | T-DB-10 | GitOps repo `cronjob-audit-verify.yaml` | per installation |
| [Audit purge CronJob](#audit-purge-cronjob) | T-DB-13 | GitOps repo `cronjob-audit-purge.yaml` | per installation (TEMPA-227) |

## Images

Both images run as uid and gid `10001`, with a numeric `USER`, so Kubernetes' `runAsNonRoot` can verify it
without a passwd lookup. `api/tests/test_dockerfiles.py` keeps these rules:

- **The application files belong to root and are read-only to the app.** A compromised process cannot rewrite
  its own code, even where the root filesystem is writable (compose, a laptop).
- **No package managers at run time.** tempa-api's image drops the system `pip` (the app has its own virtual
  environment); tempa-web's drops `npm`, `npx`, `corepack` and `yarn`.
- **No shell in tempa-web.** The image's last `RUN` removes `sh`, `bash` and `dash`:
  - The Next.js server never spawns a shell, and the `HEALTHCHECK` is exec-form `node`.
  - A `kubectl exec` into the pod finds no shell. Debug with an ephemeral container instead:
    `kubectl -n tempa debug -it deploy/tempa-web --image=busybox --target=web`.
- **tempa-api keeps `sh`**: git runs the `GIT_SSH_COMMAND` that the SSH config sources set
  (`services/git_client.py`) through a shell. Removing it would break SSH Git sources.
- **A read-only root filesystem works for both**:
  - tempa-api writes only to `/tmp` (config ingest, policy builds and Git checkouts use `tempfile`). Its
    bytecode is compiled at build time, and `PYTHONDONTWRITEBYTECODE=1` is set in the image.
  - tempa-web writes only to `/app/web/.next/cache`.
  - Mount an `emptyDir` at each. Give tempa-api's `/tmp` a `sizeLimit` of `256Mi` (TEMPA-221): git writes no file above 128 MiB (RLIMIT_FSIZE) and a GitHub
    archive is capped at 32 MiB, and the size limit bounds the sum of concurrent syncs.

## Pod security

Every tempa workload gets this baseline (non-root, no privilege escalation, all capabilities dropped,
read-only root filesystem, seccomp `RuntimeDefault`, no service account token, requests and limits); the Helm
chart sets it, and manifests of your own copy it for every workload (the CronJobs below, a future worker):

```yaml
spec:
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001
    runAsGroup: 10001
    seccompProfile: { type: RuntimeDefault }
  containers:
    - securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities: { drop: [ALL] }
      resources: { requests: { cpu: ..., memory: ... }, limits: { memory: ... } }
```

ClickHouse runs as its image's uid 101 and needs writable paths beyond its data volume (its preprocessed
configs), so its root filesystem is not read-only unless you give those paths an `emptyDir` (see
[ClickHouse users](#clickhouse-users)). Everything else above applies to it.

## Image pinning by digest

Tags can be moved; digests cannot. Pin every image by digest and let Renovate or Dependabot bump the
`tag@digest` pairs:

| Image | Where | Default |
|-------|-------|-------|
| `ghcr.io/devleaps/tempa-community-api`, `ghcr.io/devleaps/tempa-community-web` | GitOps repo `kustomization.yaml` `images:` | release tag (`vX.Y.Z`), for example set by argocd-image-updater |
| `clickhouse/clickhouse-server:26.8.28.14` | GitOps repo `clickhouse.yaml` (StatefulSet and views Job) | tag only |
| `otel/opentelemetry-collector-contrib:0.162.0` | GitOps repo `deployment-otel-collector.yaml` | tag only |
| `python:3.12-slim`, `ghcr.io/astral-sh/uv:0.8`, `node:22-bookworm-slim` | `api/Dockerfile`, `web/Dockerfile` | tag only |
| `openpolicyagent/opa:1.22.0-static` | `api/Dockerfile` | pinned by digest |

To get a digest (the index digest, which covers every platform):

```sh
docker buildx imagetools inspect clickhouse/clickhouse-server:26.8.28.14 --format '{{ .Manifest.Digest }}'
# or, without buildx:
skopeo inspect --format '{{ .Digest }}' docker://clickhouse/clickhouse-server:26.8.28.14
```

Then write `image: clickhouse/clickhouse-server:26.8.28.14@sha256:<digest>`, keeping the tag for readers, the
same for the collector and the views Job.

- **The two tempa images**: argocd-image-updater can write digests too (`update-strategy: digest`), but a
  promote flow that compares the staging and production tags then needs to compare digests instead. The tags
  are immutable releases pushed only by Tempa's release workflow, so keeping tags for these two is a reasonable
  choice until your promote flow compares digests. With an updater on `updateStrategy: semver` that writes
  `newTag`, a kustomize `digest:` would freeze its bumps, and `newTag: vX.Y.Z@sha256:…` would trip a promote
  check that refuses mixed tags (the api and web digests differ).
- **The Dockerfiles**: pin the same way (`FROM python:3.12-slim@sha256:<digest>`) in a PR that also turns
  Renovate on for them, so base-image security updates keep arriving.

## HSTS

**Done in the apps since TEMPA-230**: tempa-web and tempa-api both send
`Strict-Transport-Security: max-age=31536000; includeSubDomains` on every answer, so the Traefik Middleware
below is no longer needed. `includeSubDomains` on `tempa.example.com` covers only hosts below it
(`*.tempa.example.com`), never other `*.example.com` hosts. Check with
`curl -sI https://tempa.staging.example.com/ | grep -i strict-transport-security` and the same for `/readyz`.

The original plan, kept for reference: send `Strict-Transport-Security` on every answer from Traefik, for both
Ingresses, without `includeSubDomains`.

New file `middleware.yaml`, and add it to `kustomization.yaml` `resources:`:

```yaml
# HSTS for tempa (Tempa's docs/operations/deploy-hardening.md, TEMPA-174). One year, this host only:
# no includeSubDomains (not every example.com host is HTTPS-only), no preload.
apiVersion: traefik.io/v1alpha1
kind: Middleware
metadata:
  name: tempa-hsts
spec:
  headers:
    stsSeconds: 31536000
    stsIncludeSubdomains: false
    stsPreload: false
```

In `ingress.yaml`, on **both** Ingresses (`tempa-api` and `tempa`), add the annotation. The Middleware's
reference is `<namespace>-<name>@kubernetescrd`:

```yaml
    traefik.ingress.kubernetes.io/router.middlewares: tempa-tempa-hsts@kubernetescrd
```

Check: `curl -sI https://tempa.staging.example.com/ | grep -i strict-transport-security`, and the same for
`/readyz` (tempa-api's router). A browser remembers the header for `stsSeconds`, so start staging with
`stsSeconds: 300` if you want a cheap way back.

## security.txt route

The `tempa-api` Ingress sends every `/.well-known/` path to tempa-api (`/.well-known/tempa.json`, the OAuth
metadata), so `/.well-known/security.txt` never reaches tempa-web, which builds the file. Add a third, more
specific Ingress to `ingress.yaml`, with a higher priority:

```yaml
---
# RFC 9116 security.txt is tempa-web's (TEMPA-129); every other /.well-known/ path stays tempa-api's.
# Priority above tempa-api's 1000, so this exact path wins over its /.well-known/ prefix.
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: tempa-security-txt
  annotations:
    traefik.ingress.kubernetes.io/router.entrypoints: websecure
    traefik.ingress.kubernetes.io/router.tls: "true"
    traefik.ingress.kubernetes.io/router.priority: "2000"
    traefik.ingress.kubernetes.io/router.middlewares: tempa-tempa-hsts@kubernetescrd
spec:
  ingressClassName: traefik
  rules:
    - host: tempa.staging.example.com
      http:
        paths:
          - path: /.well-known/security.txt
            pathType: Exact
            backend:
              service: { name: tempa-web, port: { name: http } }
  tls:
    - hosts:
        - tempa.staging.example.com
      secretName: tempa-tls
```

Then add your installation's security contact (the team that handles reports about it) to tempa-web in
`deployment-web.yaml`. Without it the file answers 404 on purpose ([web.md](../web.md#settings)). Reports about
Tempa itself go to Devleaps (`security@devleaps.nl`, [SECURITY.md](../../SECURITY.md)):

```yaml
            # RFC 9116 contacts for /.well-known/security.txt (TEMPA-129): mailto:, https: or tel: URIs.
            - { name: TEMPA_WEB_SECURITY_CONTACT, value: "mailto:security@example.com" }
            - { name: TEMPA_WEB_SECURITY_POLICY_URL, value: "https://tempa.example.com/security" }
```

Check: `curl -s https://tempa.staging.example.com/.well-known/security.txt` returns `Contact:` and `Expires:`, and
`curl -s https://tempa.staging.example.com/.well-known/tempa.json` still comes from tempa-api.

## Egress allow-list

Today every tempa NetworkPolicy restricts ingress only; egress is open. A second line behind the SSRF pinning
(T-GIT-1) stops a compromised tempa-api from reaching the cluster's other services, the nodes or the cloud
metadata service:

- **In the cluster**, only the pods tempa-api uses.
- **On the internet**, only the ports it uses: 443 for Entra, Microsoft Graph (outgoing mail), Google,
  GitHub, Stripe and tenants' Git hosts over HTTPS; 22 for tenants' Git over SSH; 587 and 465 for an SMTP
  relay (not needed with Graph).
- **Never** a private, link-local or shared address, except the database.

Kubernetes NetworkPolicies cannot name DNS hosts, so the internet part is "these ports, any public address".
That is the decision for now. An egress proxy with a host allow-list (Squid, or Cilium FQDN policies) would
pin tenants' Git hosts too, but they are tenant-chosen and already SSRF-checked. Revisit if they ever need to
be limited further.

Fill in the database address from the managed Postgres endpoint (`<vault>/psql` `host` and `port`). If the instance
is on a private network, its address falls in the excluded `172.16.0.0/12`, which is why it has its own rule.

Append to `network-policy.yaml`:

```yaml
---
# Egress for tempa-api (TEMPA-174): DNS, its own in-cluster dependencies, Postgres, and the public internet on
# the ports it uses only. No private, link-local or shared ranges: no pivot into the cluster, the nodes or the
# metadata service (169.254.169.254). A second line behind tempa-api's SSRF checks (T-GIT-1).
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: tempa-api-egress
spec:
  podSelector:
    matchLabels:
      app: tempa-api
  policyTypes: [Egress]
  egress:
    # DNS (CoreDNS).
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
          podSelector:
            matchLabels:
              k8s-app: kube-dns
      ports:
        - { protocol: UDP, port: 53 }
        - { protocol: TCP, port: 53 }
    # The collector and ClickHouse in this namespace.
    - to:
        - podSelector:
            matchLabels:
              app: tempa-otel-collector
      ports:
        - { protocol: TCP, port: 4318 }
    - to:
        - podSelector:
            matchLabels:
              app: tempa-clickhouse
      ports:
        - { protocol: TCP, port: 8123 }
    # Postgres (managed): its endpoint only. Fill in from <vault>/psql.
    - to:
        - ipBlock: { cidr: <db-endpoint-ip>/32 }
      ports:
        - { protocol: TCP, port: <db-port> }
    # The public internet, on the ports tempa-api uses: HTTPS (Entra, Microsoft Graph, Google, GitHub, Stripe,
    # tenants' Git hosts), SSH (tenants' Git over SSH), SMTP submission.
    - to:
        - ipBlock:
            cidr: 0.0.0.0/0
            except:
              - 10.0.0.0/8
              - 172.16.0.0/12
              - 192.168.0.0/16
              - 100.64.0.0/10
              - 169.254.0.0/16
              - 127.0.0.0/8
      ports:
        - { protocol: TCP, port: 443 }
        - { protocol: TCP, port: 22 }
        - { protocol: TCP, port: 587 }
        - { protocol: TCP, port: 465 }
---
# Egress for tempa-web: DNS, tempa-api in this namespace, and HTTPS to the internet (Entra's token endpoint).
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: tempa-web-egress
spec:
  podSelector:
    matchLabels:
      app: tempa-web
  policyTypes: [Egress]
  egress:
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
          podSelector:
            matchLabels:
              k8s-app: kube-dns
      ports:
        - { protocol: UDP, port: 53 }
        - { protocol: TCP, port: 53 }
    - to:
        - podSelector:
            matchLabels:
              app: tempa-api
      ports:
        - { protocol: TCP, port: 8000 }
    - to:
        - ipBlock:
            cidr: 0.0.0.0/0
            except: [10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, 169.254.0.0/16, 127.0.0.0/8]
      ports:
        - { protocol: TCP, port: 443 }
---
# Egress for the collector and the ClickHouse clients (the views Job): DNS and ClickHouse's native port only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: tempa-clickhouse-writers-egress
spec:
  podSelector:
    matchExpressions:
      - { key: app, operator: In, values: [tempa-otel-collector, tempa-clickhouse-client] }
  policyTypes: [Egress]
  egress:
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
          podSelector:
            matchLabels:
              k8s-app: kube-dns
      ports:
        - { protocol: UDP, port: 53 }
        - { protocol: TCP, port: 53 }
    - to:
        - podSelector:
            matchLabels:
              app: tempa-clickhouse
      ports:
        - { protocol: TCP, port: 9000 }
```

Before merging, check two things against the cluster:

- The DNS labels: `kubectl -n kube-system get pods --show-labels`. Most managed clusters label CoreDNS
  `k8s-app=kube-dns`; adjust the selector where yours differs.
- Any in-cluster service tempa-api calls (such as a back office for contact requests) needs a rule here and
  in that service's own ingress policy.

After merging on staging, check:

- `/readyz` is ready (Postgres).
- **Sync now** on `/config` works (Git over HTTPS).
- A sign-in works (Entra), telemetry arrives in ClickHouse, and the contact form (where a module provides
  one) files a request.
- The metadata service is out of reach:
  `kubectl -n tempa exec deploy/tempa-api -- python -c "import urllib.request; urllib.request.urlopen('http://169.254.169.254', timeout=3)"`
  times out.

## ClickHouse users

**The recommended split (TEMPA-234)**, which keeps every existing password: a new administrator
`tempa_admin` (XML user, its own generated secret `tempa-clickhouse-admin`) for the postStart hook and the views
Job; `tempa_writer`, the collector's user, loses access management and keeps only `GRANT CREATE DATABASE, CREATE
TABLE, CREATE VIEW, INSERT, SELECT ON tempa.*` (its `create_schema` still works); the StatefulSet and the views Job
run with a read-only root filesystem and emptyDirs for `/var/log/clickhouse-server` and `/tmp`. Checked in a local
container with the same image and config: the writer is refused `CREATE USER`, `ALTER`, `DROP`, `TRUNCATE`,
`GRANT` and anything outside `tempa`. Add a separate `tempa_deleter` for tempa-api's tenant deletion and the
retention purge (below, and [operations.md](../operations.md#clickhouse-rollups) for its grant on the rollups):
without it, deletions stay pending because `TEMPA_CLICKHOUSE_WRITER_USER` is unset.

The original proposal, for reference: with the collector writing as `tempa_writer`, the ClickHouse
administrator, and tempa-api's tenant deletion (`TEMPA_CLICKHOUSE_WRITER_USER`) without a user of its own (T-CH-6):

| User | For | Grants |
|------|-----|--------|
| `tempa_writer` (stays) | the postStart hook and the views Job only | administrator, as today |
| `tempa_collector` (new) | the collector | `CREATE TABLE, INSERT, SELECT ON tempa.otel_*` (the exporter's `create_schema: true` creates its tables at start) |
| `tempa_deleter` (new) | tempa-api's tenant deletion (`TEMPA_CLICKHOUSE_WRITER_USER`) | `ALTER DELETE ON tempa.otel_*` |
| `tempa_reader` (stays) | tempa-api's KPI reads | `SELECT ON tempa.*`, bound by the row policies (`views.sql`) |

Changes:

1. `clickhouse.yaml`, the `Password` generator: `secretKeys: [writer, reader, collector, deleter]`. The
   ExternalSecret is `CreatedOnce`, so delete the `tempa-clickhouse-users` Secret once after the merge, to have
   all four generated. That rotates the writer and reader passwords too, so restart tempa-clickhouse, the
   collector and tempa-api afterwards.
2. `clickhouse.yaml`, the StatefulSet: add `CLICKHOUSE_COLLECTOR_PASSWORD` and `CLICKHOUSE_DELETER_PASSWORD`
   from that Secret, and append to the postStart command:

   ```bash
   ch --query "CREATE USER IF NOT EXISTS tempa_collector IDENTIFIED BY '$CLICKHOUSE_COLLECTOR_PASSWORD'" &&
   ch --query "ALTER USER tempa_collector IDENTIFIED BY '$CLICKHOUSE_COLLECTOR_PASSWORD'" &&
   ch --query "GRANT CREATE TABLE, INSERT, SELECT ON tempa.otel_* TO tempa_collector" &&
   ch --query "CREATE USER IF NOT EXISTS tempa_deleter IDENTIFIED BY '$CLICKHOUSE_DELETER_PASSWORD'" &&
   ch --query "ALTER USER tempa_deleter IDENTIFIED BY '$CLICKHOUSE_DELETER_PASSWORD'" &&
   ch --query "GRANT ALTER DELETE ON tempa.otel_* TO tempa_deleter"
   ```

   `tempa.otel_*` is a wildcard grant (ClickHouse 24.4 and later).
3. `deployment-otel-collector.yaml`: `CLICKHOUSE_USERNAME: tempa_collector`, and `CLICKHOUSE_PASSWORD` from
   key `collector`.
4. `deployment-api.yaml`, the `api` container:

   ```yaml
               - { name: TEMPA_CLICKHOUSE_WRITER_USER, value: tempa_deleter }
               - name: TEMPA_CLICKHOUSE_WRITER_PASSWORD
                 valueFrom: { secretKeyRef: { name: tempa-clickhouse-users, key: deleter, optional: true } }
   ```

Check on staging:

- The collector starts and still writes. If the exporter's `CREATE DATABASE IF NOT EXISTS` is refused, also
  grant `CREATE DATABASE ON tempa.* TO tempa_collector`, or set `create_schema: false` once the tables exist.
- Deleting a test tenant clears its telemetry (`GET /v1/operator/telemetry-deletions` is empty afterwards).
- `SHOW GRANTS FOR tempa_collector` shows nothing beyond the table above.

## Postgres verify-full

`sslmode=require` encrypts but accepts any server, so something answering on the database's address would
receive tempa's database password. The fix (TEMPA-234): write the instance's TLS certificate (or its CA) to a
vault `<vault>/psql-ca` from your infrastructure repo; in the GitOps repo read it into a Secret `tempa-db-ca`,
mount it at `/etc/tempa/db/ca.crt` in tempa-api (migrate and api) and the audit jobs, and end both database
URLs in `?sslmode=verify-full&sslrootcert=/etc/tempa/db/ca.crt`. libpq then refuses another CA and a
certificate that does not name the host (checked locally with psycopg against a Postgres with TLS).

**Human step before merging:** `verify-full` compares the URL's host (for example a private-network IP in
`<vault>/psql`) with the certificate. Check `openssl x509 -in ca.pem -noout -subject -ext subjectAltName`;
if the private IP is not there, use `sslmode=verify-ca` (the CA is still checked).

## Client addresses behind the load balancer

The per-address rate limits (TEMPA-056) key on the right-most `X-Forwarded-For` hop (`TEMPA_TRUSTED_PROXY_HOPS=1`,
`api/tempa_api/ratelimit.py` `client_address`), which Traefik writes from the TCP peer it sees. With Traefik on its
chart defaults (a `LoadBalancer` Service with `externalTrafficPolicy: Cluster` and no proxy protocol), the peer
is most likely the cloud load balancer or a node after kube-proxy's SNAT, not the client. Then every visitor shares a few buckets: one busy client can spend
the sign-in, device-code or signup budget for everyone. (`FORWARDED_ALLOW_IPS="*"` on tempa-api only changes
uvicorn's `request.client`, which the limits use only when the header is missing.)

The ingress controller is usually shared by every app on the cluster, so the fix is a cluster change, not a
Tempa change:

1. Confirm on staging: the tempa-api access log's client column (or a request to an echo endpoint) shows the
   same address for two different clients.
2. Then either enable proxy protocol v2 on the cloud load balancer (an annotation on Traefik's Service; on
   Scaleway, for example, `service.beta.kubernetes.io/scw-loadbalancer-proxy-protocol-v2: "true"`) together with
   Traefik `ports.websecure.proxyProtocol.trustedIPs` (and `ports.web`) set to the load balancer's range, or set
   `service.spec.externalTrafficPolicy: Local` on Traefik's Service (keeps the client address, but only nodes with
   a Traefik pod receive traffic: run it as a DaemonSet or with enough replicas). Proxy protocol must be switched on
   both sides at once, or every connection fails.
3. Check that two clients now get separate buckets (story TEMPA-234).

## Funnel endpoint

Only with the cloud module, which answers `POST /v1/funnel/visits`; without it there is nothing to set. The
endpoint counts only with tempa-web's service token (TEMPA-234): `TEMPA_FUNNEL_TOKEN` on tempa-api
and `TEMPA_WEB_FUNNEL_TOKEN` on tempa-web, from one Secret `tempa-funnel-token` generated in the cluster. Until
both are set no visit is counted ([operations.md](../operations.md)).

## Audit verify CronJob

`python -m tempa_api.audit verify` recomputes every tenant's hash chain and exits non-zero at the first row
that was edited, removed or re-ordered ([operations.md](../operations.md#audit-log-verification)). Run it
daily. New file `cronjob-audit-verify.yaml`, added to `kustomization.yaml` `resources:`. The image is the
tempa-api image, so kustomize's `images:` sets its tag with the others:

```yaml
# Daily audit log verification (TEMPA-174, threat model T-DB-10): exits 1 on a broken hash chain. Same image
# as tempa-api; connects as the app role once TEMPA-172 is live (until then: tempa-db).
apiVersion: batch/v1
kind: CronJob
metadata:
  name: tempa-audit-verify
spec:
  schedule: "17 3 * * *"
  timeZone: Europe/Amsterdam
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: 3
  failedJobsHistoryLimit: 5
  jobTemplate:
    spec:
      backoffLimit: 0
      activeDeadlineSeconds: 1800
      template:
        metadata:
          labels:
            app: tempa-audit-verify
        spec:
          restartPolicy: Never
          automountServiceAccountToken: false
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            seccompProfile: { type: RuntimeDefault }
          containers:
            - name: verify
              image: ghcr.io/devleaps/tempa-community-api:pr-1
              workingDir: /app
              command: ["python", "-m", "tempa_api.audit", "verify"]
              securityContext:
                allowPrivilegeEscalation: false
                readOnlyRootFilesystem: true
                capabilities: { drop: [ALL] }
              env:
                - { name: PYTHONDONTWRITEBYTECODE, value: "1" }
                - name: TEMPA_DATABASE_URL
                  valueFrom: { secretKeyRef: { name: tempa-db-app, key: databaseUrl } }
              resources:
                requests: { cpu: 50m, memory: 128Mi }
                limits: { cpu: 500m, memory: 256Mi }
          imagePullSecrets:
            - name: ghcr-credentials
```

Use `name: tempa-db` until the app role from TEMPA-172 is live. The Job needs only Postgres, so give it an
egress policy of its own (and no ingress), in `network-policy.yaml`:

```yaml
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: tempa-audit-verify
spec:
  podSelector:
    matchLabels:
      app: tempa-audit-verify
  policyTypes: [Ingress, Egress]
  egress:
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
          podSelector:
            matchLabels:
              k8s-app: kube-dns
      ports:
        - { protocol: UDP, port: 53 }
        - { protocol: TCP, port: 53 }
    - to:
        - ipBlock: { cidr: <db-endpoint-ip>/32 }
      ports:
        - { protocol: TCP, port: <db-port> }
```

**Alert on failure.** Without alerting in the cluster (no Alertmanager, no PrometheusRule), a failed run is
only a failed Job (`kubectl -n tempa get jobs`, the Argo CD UI). Options:

- A `PrometheusRule` on `kube_job_status_failed` where the cluster runs Prometheus and Alertmanager.
- Argo CD notifications on the `tempa` app's degraded health.
- Your cloud provider's monitoring (for example Scaleway Cockpit) alerting on the Job's failure.
- A last step that posts to a Slack webhook from the vault.

A broken chain is an incident ([incidents.md](incidents.md)): preserve the database, compare against the
latest backup, and find out who had owner access.

Check on staging: `kubectl -n tempa create job --from=cronjob/tempa-audit-verify tempa-audit-verify-now`; its log
ends with `intact: <n> rows`.

## Audit purge CronJob

`python -m tempa_api.audit purge` erases the audit log and `tenants` row of tenants that have been `deleting` for
24 hours ([operations.md](../operations.md#audit-purge-job-tempa-227), TEMPA-227, threat model T-DB-13). Only the
schema owner may run it, so unlike the verify Job it keeps the **owner's** secret `tempa-db` after the switch to
`tempa_app`. New file `cronjob-audit-purge.yaml`, added to `kustomization.yaml` `resources:`:

```yaml
# Daily audit purge of deleted tenants (TEMPA-227, threat model T-DB-13). Same image as tempa-api. Runs as the
# schema OWNER (tempa-db): tempa-api's app role may not erase an audit log. Exit 1: a deleting tenant still has
# rows (finish its delete); nothing of it was erased.
apiVersion: batch/v1
kind: CronJob
metadata:
  name: tempa-audit-purge
spec:
  schedule: "37 3 * * *"
  timeZone: Europe/Amsterdam
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: 3
  failedJobsHistoryLimit: 5
  jobTemplate:
    spec:
      backoffLimit: 0
      activeDeadlineSeconds: 1800
      template:
        metadata:
          labels:
            app: tempa-audit-purge
        spec:
          restartPolicy: Never
          automountServiceAccountToken: false
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            seccompProfile: { type: RuntimeDefault }
          containers:
            - name: purge
              image: ghcr.io/devleaps/tempa-community-api:pr-1
              workingDir: /app
              command: ["python", "-m", "tempa_api.audit", "purge"]
              securityContext:
                allowPrivilegeEscalation: false
                readOnlyRootFilesystem: true
                capabilities: { drop: [ALL] }
              env:
                - { name: PYTHONDONTWRITEBYTECODE, value: "1" }
                - { name: TEMPA_TENANT_ID, value: acme }   # your home tenant, as on tempa-api
                - name: TEMPA_DATABASE_URL
                  valueFrom: { secretKeyRef: { name: tempa-db, key: databaseUrl } }
              resources:
                requests: { cpu: 50m, memory: 128Mi }
                limits: { cpu: 500m, memory: 256Mi }
          imagePullSecrets:
            - name: ghcr-credentials
```

Give it the same egress policy as the verify Job (DNS and the database endpoint only; `app: tempa-audit-purge`).

Check on staging: `kubectl -n tempa create job --from=cronjob/tempa-audit-purge tempa-audit-purge-now`; its log ends
with `audit purge: <n> tenant(s) purged, 0 left`.
