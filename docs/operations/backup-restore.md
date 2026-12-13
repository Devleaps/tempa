# Backups, restore and disaster recovery

Story: TEMPA-130 (epic TEMPA-E13). What is backed up where, the recovery targets we recommend, how to restore the
whole installation or one tenant, and the drill that proves the per-tenant path. The rest of operations is in
[operations.md](../operations.md); the threat model in [security/threat-model.md](../security/threat-model.md).
The stores are those of the reference setup there (a managed Postgres, ClickHouse in the cluster, a cloud secret
manager); translate them to your own.

> Every step on a cluster, a cloud resource or a vault is a person's work, through the console, Terraform or
> GitOps pull requests. Production data operations take a `pg_dump -Fc` first and a second person.

## What holds what

| Store | Holds | Backed up by | Recommended | Notes |
|-------|-------|--------------|-------------|-------|
| Postgres (a managed instance) | everything of every tenant: config store, people, roles, devices, audit log, tenant secrets (encrypted) | the provider's automated backups, or `tempa-admin backup` | production: daily, kept at least 7 days; staging: optional | The only store a tenant cannot rebuild |
| Postgres point-in-time recovery | the same, to a moment | the provider, where the offer includes it | check whether your instance type has it | Without it, the RPO is the backup interval |
| ClickHouse (in-cluster StatefulSet on a retained volume, or a managed service) | telemetry, pseudonymised, with retention TTLs | volume snapshots, `BACKUP DATABASE`, or the managed service | a nightly backup (below) | Derived data: losing it loses KPI history, not the service |
| The secret manager (the installation's vault) | installation secrets: DB URL, token secret, signing key, telemetry secrets, `secrets-kek` | the secret manager's version history | keep versions | Keep old versions: see the KEK below |
| Tenants' Git repositories | config of tenants with a Git source | the tenants' own Git hosting | outside Tempa | A Git tenant can re-sync; a managed (UI) tenant cannot |
| Laptops (`~/.tempa`) | the last signed profile per repo, refresh token | not backed up | | The CLI keeps working on its cached profile (`profile_ttl`, default 7 days) while Tempa is down |

**The key-encryption key.** `tenant_secrets` rows are encrypted with data keys wrapped by `TEMPA_SECRETS_KEK`
([operations.md](../operations.md#tenant-secrets-tempa-053)). A Postgres backup is only useful for those rows
together with the KEK that wrapped them **at the time of the backup**. Never delete an old KEK version from the
vault while a backup that needs it is still kept (as long as your backup retention); after a rotation the
previous key goes in `kek-previous` for the re-wrap, and its vault version stays. The same holds for
`TEMPA_TELEMETRY_PSEUDONYM_SECRET` and ClickHouse backups: without the matching secret old pseudonyms cannot be
linked to a person even for a lawful request.

## Recommended recovery targets

Starting points, for each installation to agree and then to verify in drills. RPO: how much data may be lost;
RTO: how long until it works again.

| Scenario | RPO | RTO | How | Tested by |
|----------|-----|-----|-----|-----------|
| Whole installation, Postgres lost or corrupted | 24 h with daily backups; **1 h** with PITR or hourly backups | 4 h | restore the backup to a new instance, repoint the `psql` vault | your own drill on a scratch instance |
| One tenant deleted by mistake, export taken before | the export's time | **1 h** | `python -m tempa_api.restore tenant` from the export | the drill (below), in CI |
| One tenant damaged or deleted, no export | 24 h (last daily backup) | **4 h** | backup to a scratch database, export the tenant there, restore it | export and restore in the drill; the scratch restore is your own |
| ClickHouse lost | 24 h with a nightly backup | 1 working day | restore the backup; until then KPIs answer errors, nothing else stops | your own drill |
| A vault secret lost or overwritten | 0 (versioned) | 1 h | restore the previous version in the secret manager, roll the pods | the secret manager's versioning |
| The KEK lost | 0 if the vault version exists; else every tenant secret is lost | 1 h | restore the vault version; otherwise platform owners re-enter their secrets | keep versions |

During an outage developers keep working: the CLI uses its cached signed profile and the profile's offline rules
until `profile_ttl` runs out (7 days by default); telemetry batches are retried, then dropped.

A self-hosted installation without managed backups takes them with `tempa-admin backup` (a `pg_dump -Fc` and
a manifest) and restores one into a new database with `tempa-admin restore` ([operations.md](../operations.md#tempa-admin-tempa-335));
the API image has no pg_dump, so there the commands print what to run on a host that has it.

## Restoring the whole installation (human, cluster work)

1. Stop the bleeding: scale nothing down by hand; if the database is being damaged, suspend the config sync by
   setting `TEMPA_CONFIG_SYNC_LOOP=false` in the deployment (a GitOps PR) and say so in the incident channel.
2. In the database provider's console, restore the chosen backup **to a new instance** (never over the damaged
   one, which is evidence), or use point-in-time recovery if the offer has it. Without a managed backup:
   `tempa-admin restore` of a `tempa-admin backup` dump into a new database.
3. Check the restored database from a pod or a jump host: `alembic current` is the release's head (or older:
   then the migrate initContainer upgrades it), `GET /readyz` answers `"rls": "enforced"` once tempa-api points
   at it, and `python -m tempa_api.audit verify` exits 0.
4. Point the `psql` vault (Terraform-managed for the instance) and therefore `TEMPA_DATABASE_URL` at the new
   instance through Terraform, let the ExternalSecret refresh and restart tempa-api (`kubectl rollout restart`,
   or Argo CD's Restart action). The KEK and the other secrets stay as they are.
5. Tell tenants which window of changes was lost (from the backup's time to the incident). Git tenants re-sync
   by themselves; managed tenants re-apply their drafts.

## Restoring one tenant

Into the running installation, without touching any other tenant. The tenant's rows are written through a
database session bound to that tenant, so row-level security refuses any row of another tenant whatever the file
says; only the id check, the accounts behind its users and the operator's home-tenant audit entry run in the
system context. The tenant comes back **suspended**, as the operator's suspension.

**From an export** (the operator console's Export, `POST /v1/operator/tenants/<id>/export`, or the tenant's own
`GET /v1/tenant/export`), on a tempa-api pod (it has `TEMPA_DATABASE_URL`):

```sh
python -m tempa_api.restore tenant --export acme.json --operator you@example.com --confirm acme
```

**From a backup**, when no export exists: restore the backup into a scratch instance (the provider's restore to
a new instance; or `pg_restore` of a `pg_dump -Fc` into a local docker Postgres), never into the live database,
then export the tenant from the scratch copy and restore that file:

```sh
python -m tempa_api.restore export --tenant acme --out acme.json --database-url <scratch URL as the schema owner>
python -m tempa_api.restore tenant --export acme.json --operator you@example.com --confirm acme
```

Delete the scratch instance and the file afterwards: both hold personal data.

**It refuses** (exit 2, nothing written) when the tenant exists (restore never overwrites; to roll a damaged
tenant back, export it for evidence, suspend and delete it, run the audit purge job, which erases its audit log
and tenant row ([operations.md](../operations.md#audit-purge-job-tempa-227); `--min-age-hours 0` to not wait a
day), then restore), when the deleted tenant's telemetry
deletion is still pending (it would delete the restored tenant's new telemetry: run it first), when the file is
not an export of this release, holds a row of another tenant, or when the database refuses a row (a domain or a
directory another tenant took in the meantime: resolve it, then run again).

**What comes back**: the tenant and its tree, repos, people (users, roles, the accounts behind them), invitations
(as records; their links died with the delete), domains, join and directory requests, devices, the config store
with every version (the loaded snapshots rebuilt from the stored files), drafts, subscriptions, assets,
assignments, cached profiles, the kill list and the audit log, whose chain verifies.

**What does not** (listed in the command's output): refresh tokens (people run `tempa login` again), MCP
connections (clients connect again), tenant secrets (the platform owner sets the Git token, deploy key, webhook
secret and MCP credentials again; their names are restored), sign-ins in flight, the policy build output (rebuilt
on first use), a partner's own library packs (published again), and telemetry (ClickHouse, which an export does
not hold). Identities are not in the export either: people sign in again (tested for an Entra sign-in; check
Google, GitHub and e-mail logins land on the restored user in your first real drill).

**Afterwards**: check the tenant in the operator console's support view, reactivate it, and tell its platform
owner what to re-enter. Both audit logs record `tenant.restore`.

**Into another installation** (a move to or from a dedicated or self-hosted installation, TEMPA-337) the same
write runs as an import, which can also bring the secrets' values: `python -m tempa_api.restore import`
([dedicated.md](dedicated.md#moving-a-tenant-between-installations)).

## The drill

`python -m tempa_api.restore drill` runs the per-tenant path end to end on fictional tenants and writes a drill
log. It runs against **local docker Postgres only** and refuses any other host:

```sh
docker run -d --name tempa-drill-pg -e POSTGRES_PASSWORD=drill -p 127.0.0.1:55441:5432 postgres:16-alpine
cd api && uv run python -m tempa_api.restore drill \
  --database-url postgresql+psycopg://postgres:drill@127.0.0.1:55441/postgres --log ../drill.md
docker rm -f tempa-drill-pg
```

It creates a throwaway role (no superuser, no BYPASSRLS, so row-level security applies) and database, migrates
it, seeds `zz-drill-home`, `zz-drill-acme` and `zz-drill-globex`, exports acme, suspends and deletes it, runs the
audit purge, restores
it from the export, and checks that acme is back, that globex is unchanged and that every audit chain verifies.
Then it drops the database and the role. The same flow runs in CI (`api/tests/test_restore_drill.py`), and the
detailed export, delete, restore and verify test is `api/tests/test_tenant_restore.py`.

Run the drill every quarter and after any change to the tenant tables, and record it with
[restore-drill-log.md](restore-drill-log.md). A drill of the whole-installation restore needs a person on the
database provider's console and a scratch instance; record it with the same template.

## Decisions for each installation

- Check whether your database instance type offers point-in-time recovery; if not, decide between a higher tier
  and more frequent backups to reach the 1 h RPO. Decide the backup retention (GDPR: note it in the DPIA; a
  deleted tenant's data lives on in backups until they expire).
- A staging database without backups is fine for fictional data, but the whole-installation drill needs an
  instance with a backup.
- ClickHouse backups: a nightly `BACKUP DATABASE tempa TO S3(...)` into object storage in the same jurisdiction,
  or snapshots of the volume, kept as long as the longest telemetry retention needs.
- Agree the RPO and RTO with the people who depend on the installation, and write them down where they look
  (a DPA or a service description may refer to them).
