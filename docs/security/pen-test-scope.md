# Pen test: scope and rules of engagement

Story: TEMPA-129 (epic TEMPA-E13). For an external tester of the Tempa tenant boundary. Read with
[threat-model.md](threat-model.md), which lists every threat Devleaps considered, its mitigation and the test that
proves it: the most useful findings are the ones that contradict a row there.

> **Never against production.** `tempa.devleaps.nl` and everything behind it (its Postgres, ClickHouse, collector,
> vaults and Entra registration) are out of scope, always, whatever a finding seems to need. Testing on dev
> (the dev installation of Tempa Cloud) starts only after a named Devleaps person has given a written go-ahead for a time window
> (below). Without it, test against a local installation (`docker compose up`, [install.md](../install.md)).

## Goal

Find any way for one tenant, its partner, an outsider or a signed-in person to read, change or deny another
tenant's data, or to do more in a tenant than their roles allow. Secondary: the sign-in flows, the device flow,
MCP OAuth and the telemetry ingest.

## In scope

| Target | Where | Notes |
|--------|-------|-------|
| tempa-web (admin UI and its BFF under `/api/`) | `https://<dev host>/` | Next.js; every change goes through `/api/tempa/...` |
| tempa-api (REST, `/device`, sign-in, MCP OAuth, `/mcp`, OTLP ingest) | `https://<dev host>/v1/`, `/device`, `/mcp`, `/.well-known/` | FastAPI; OpenAPI at `/docs` on a local installation |
| The `tempa` CLI and Claude Code plugin | npm package `@devleaps/tempa`, your own laptop | Talks to the API only; client-side enforcement is out of scope as a finding (by design) |
| Tenant-supplied content | config packages, Git sources, policies (Rego) and their test runner, library packs | Server-side handling only |
| The source code | read access to `Devleaps/tempa` for the test window | White-box is welcome |

## Out of scope

- Production (`tempa.devleaps.nl`), always.
- Scaleway itself (Kapsule, RDB, Secret Manager, the load balancer), GitHub, Microsoft Entra, Google, the SMTP
  relay and Anthropic: report a finding in them to the vendor, not by testing it here.
- Other Devleaps systems on the same clusters or domains (Bridge, Atlas, `*.devleaps.nl` other than the
  Tempa hosts), and the clusters' control planes.
- Denial of service by volume (load tests, floods). Showing that one request costs too much is in scope; proving it
  by taking dev down is not.
- Social engineering of Devleaps people, physical access, and phishing of real people.
- Bypassing Tempa's guardrails on your own laptop (editing the hook, the cache or the harness settings): Tempa is
  guardrails with an audit trail, not DLP ([threat-model.md](threat-model.md), T-CLI-7).

## What Devleaps provides

- Two or three **test tenants** on dev created for the test (fictional names such as `zz-pentest-a`,
  `zz-pentest-b`, a partner `zz-pentest-partner` with one client), each with fictional people at
  `example.com`-style addresses or Google or GitHub test accounts the tester controls.
- Per tenant: a `platform_owner`, a `node_admin`, a `team_lead`, a `developer` and an `auditor` login; one
  `partner_admin` in the partner.
- No operator account by default. If operator routes are in scope for a round, Devleaps runs those steps with
  the tester watching.
- A contact who can suspend a tenant, read logs and stop the test on request (below).

## Rules of engagement

1. **Written go-ahead first.** A named Devleaps person (the Tempa maintainer on duty) confirms the window, the
   tenants and the tester's source IPs in writing. No go-ahead, no traffic to dev.
2. **Only the test tenants.** Never read, change or delete data of a tenant you were not given, even when a
   finding makes it possible: stop at the proof (a row count, an id, a single field) and report.
3. **No persistence and no lateral movement** beyond what proves a finding: no shells left behind, no new
   accounts outside the test tenants, no pivot into other cluster workloads. An SSRF proof stops at a request to a
   host Devleaps names for it, not the cloud metadata service.
4. **Secrets you find**: stop, do not use them, report at once. Devleaps rotates them.
5. **Rate**: at most a few requests per second per target; automated scanners in passive or low-intensity mode
   only. No OWASP ZAP active scan without a separate go-ahead (it writes data into a shared environment).
6. **Data**: fictional only. Never put real personal data or real company code in a tenant, a prompt or a
   telemetry batch.
7. **Stop on request** from the Devleaps contact, or yourself when something looks like it affects anyone outside
   the test tenants, then report it at once.
8. **Reporting**: findings in writing with steps to reproduce, the affected threat-model row (or "new"), the
   impact on the tenant boundary and a CVSS 4.0 vector. Critical findings (cross-tenant read or write, secret
   disclosure, authentication bypass) by phone or the agreed channel the same day. Devleaps fixes each finding
   with a test that proves it and adds the row to the threat model.
9. **Disclosure**: no publication without Devleaps' agreement; the usual window is 90 days after the fix
   ([SECURITY.md](../../SECURITY.md)).

## Suggested test cases

Starting points, not a limit:

- Cross-tenant reads and writes through every route and MCP tool: swap ids, node keys, tenant headers
  (`X-Tempa-Tenant`), user codes, draft ids, pack ids; replay another tenant's tokens.
- The device flow and the e-mail, Google, GitHub and Entra sign-ins: state and PKCE handling, account linking
  with unverified addresses, invites and verified-domain joins into a tenant you do not belong to.
- MCP OAuth: client registration, redirect URIs, code and refresh-token replay, consent.
- Partner to client: everything a partner admin can reach in a client and in other partners' clients.
- Tenant-supplied content: Git source URLs (SSRF, protocols, host keys), config packages and library packs
  (path traversal, links, bombs), Rego policies and their test runner (environment, network, timeouts).
- Telemetry: forged tenant or retention attributes, oversized and compressed batches, another tenant's token.
- The admin UI: CSRF against the BFF, clickjacking, XSS through Markdown, names and descriptions.

## Before and after a round (Devleaps)

- Before: create the test tenants on dev, check `GET /readyz` says `"rls": "enforced"`, take a `pg_dump -Fc` of dev
  ([backup-restore.md](../operations/backup-restore.md) once TEMPA-130 lands), note the release under test.
- After: export and delete the test tenants through the operator console, rotate any secret the tester saw, and
  record the round (date, tester, release, findings, fixes) in the story or issue of the round.

The pen test itself is human work: contracting the tester, the go-ahead, the round and the fixes. TEMPA-129 only
prepares it.
