# Restore drill log (template)

Copy this file to the drill's issue or story (or `docs/operations/drills/YYYY-MM-DD.md`) and fill it in. The
per-tenant drill prints its own log in this shape (`python -m tempa_api.restore drill --log drill.md`); add the
human parts. Fictional data only: never a real tenant, never production.

## Drill

| | |
|---|---|
| Date and time (with time zone) | |
| Who ran it / second person | |
| Kind | per-tenant (local) · per-tenant (staging, with a go-ahead) · whole installation (scratch instance) |
| Release under test | tempa-api `vX.Y.Z`, migration head `00NN` |
| Source | export file · `pg_dump -Fc` · managed database backup of `<date>` |
| Target | local docker Postgres · scratch instance `<name>` (never the live database) |
| Result | PASS · FAIL |

## Timings

| Step | Started | Took | Outcome | Note |
|------|---------|------|---------|------|
| Backup or export available | | | | |
| Scratch database ready (backup restores only) | | | | |
| Export | | | | |
| Delete (drill only) | | | | |
| Restore | | | | |
| Verify (counts, audit chains, other tenants unchanged) | | | | |
| Reactivate and smoke test (sign-in, `GET /v1/me`, profile sync) | | | | |
| **Total (measured RTO)** | | | | |

Data lost (measured RPO): from `<backup or export time>` to `<incident time>`.

## Checks

- [ ] Every tenant table of the restored tenant has its rows back (counts before and after attached)
- [ ] The other tenants' counts did not change (only the operator's home-tenant audit entries)
- [ ] `python -m tempa_api.audit verify` passes, the restored tenant's chain included
- [ ] The tenant came back suspended; the operator checked it and reactivated it
- [ ] What was not restored (tokens, connections, secrets) was told to the tenant's platform owner
- [ ] Scratch databases and export files deleted afterwards

## Findings and follow-ups

| Finding | Action | Issue |
|---------|--------|-------|
| | | |
