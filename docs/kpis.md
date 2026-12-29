# KPIs

The dashboard answers "how is our organisation using AI in delivery this month" with these KPIs, served by
`GET /v1/kpis/{kpi}`. The Postgres KPIs are SQL versioned in `api/kpis/` (one file per KPI, with an `engine:`
header); the telemetry KPIs are questions to the telemetry store (`tempa_api/telemetry_store`, TEMPA-328: one
method each), whose ClickHouse implementation keeps its SQL in `tempa_api/telemetry_store/clickhouse/sql/`.

| KPI | Source | Per team |
|-----|--------|----------|
| `enrolment` · Enrolment and live config | Postgres: devices and heartbeats | known developers, enrolled (device not revoked, heartbeat within the stale window), in sync (device runs the live config version), and the two rates |
| `account_kinds` · Claude account kinds | Postgres: devices and heartbeats | per kind of Claude account (`api_key`, `cloud`, `team_or_enterprise`, `personal`, `unknown`, or `unreported` for an older CLI): enrolled devices (each once, by its last seen login), and how many of them attested that model training is off (TEMPA-132, [accounts.md](accounts.md)) |
| `active_use` · Active use | ClickHouse `sessions_rollup_since` (the session rollup) | per week: developers with at least one Claude Code session, sessions, and the share of the team's known developers |
| `policy_decisions` · Policy decisions by policy | ClickHouse `tempa_decisions_between` (the decisions rollup) | per policy and decision (allow, ask, deny, guidance, defer): count of Tempa decisions |
| `harness_use` · Use per harness | ClickHouse `sessions_rollup_since`, `tempa_decisions_between` and the `genai_spans` view | per coding harness (TEMPA-136, TEMPA-127): developers with a session, sessions, prompts, tokens, cost in USD (`cost_usd`, `null` for a harness that reports none: every harness but Claude Code, from its capability matrix), GitHub Copilot's AI units (`ai_units`, see below), Tempa's denials in sessions (`policy_denials`) and Tempa's decisions per outcome (`decisions`: `allow`, with guidance, `ask` and `deny`) |

"Known developers" are the users whose default team is that team, synced from Entra groups when they sign
in. Until SCIM (Phase 3) someone who never signed in is not counted.

**Sessions are read from a day before the period** (`sessions_since` rules, so ClickHouse reads those days
only, not the whole retention). A session counts in the period, and in the week, of its first activity since
then: one that started in the period counts as before, with all its prompts, tokens and cost; one resumed in the
period after a pause of more than a day counts there too, with what it did from a day before the period on. The
same holds for the active developers on the overview and the partner overview, and for the evidence report's
use per harness.

**Read from the rollups** (#674). The telemetry KPIs, the overview and the work board's session totals do not
add up raw events on every call: materialized views add them up per session and day, and per day and policy,
as the collector inserts them ([telemetry.md](telemetry.md#rollups)). `sessions_rollup_since(since)` answers
exactly what `sessions_since(since)` answers and `tempa_decisions_between(since, until)` what `tool_decisions`
answers for Tempa's decisions in the period: whole days come from the rollup, the hours between `since` and the
next midnight (and, for the decisions, between the last midnight and `until`) from the raw views. An
integration test compares both on the same data for whole-day, open and odd periods
(`tests/integration/test_rollups.py`). A day's rollup row expires at the start of the day its retention ends,
so a period that reaches back to the edge of the retention can count slightly less than the raw rows did.

**Timed.** Every answer of `/v1/kpis/*` and `/v1/overview` carries a `Server-Timing` header with the time of
each ClickHouse query and the rows it read, and tempa-api logs one line per query
([operations.md](operations.md#where-a-screens-time-goes)).

**Cached for a minute.** `GET /v1/kpis/{kpi}` and `GET /v1/overview` reuse a ClickHouse answer for the same
tenant, query and period for 60 seconds (in the replica's memory, never across tenants), so a number can be up
to a minute old. The work board always asks ClickHouse. The evidence report caches the whole report for 60
seconds per tenant, period and scopes instead, and says when it was generated
(the evidence module's documentation).

**Cost per harness, in the unit the harness reports** (TEMPA-127). `cost_usd` is US dollars (Claude Code);
`ai_units` is GitHub Copilot's AI units (AIU), the sum of `github.copilot.nano_aiu` / 10^9 over its
`invoke_agent` spans only (the `chat` span carries the same units, so it would count twice). Both are `null`
where the harness reports nothing, also Copilot in a period without an exported agent turn: a gap is never 0.
`tokens` is `null` too for a harness whose only telemetry is Tempa's hook (`telemetry-from-hook`: Antigravity,
TEMPA-182), whose hooks carry no token counts; its sessions, prompts and decisions count as for any harness.
tempa-web shows "not reported" for it. AI units come from Copilot's `invoke_agent` spans in the `genai_spans`
view (TEMPA-165); Tempa's decisions per outcome count each decision once (`decision_events` of the decisions
rollup, whatever number of policies decided it).

```json
{ "team": "team-platform", "harness": "copilot", "active_developers": 2, "sessions": 4, "prompts": 9,
  "tokens": 1500, "cost_usd": null, "ai_units": 7.5, "policy_denials": 2,
  "decisions": { "allow": 7, "ask": 1, "deny": 2 } }
```

## tempa-web

The dashboard (`/insights`, **Adoption and decisions**) has a **harness** filter next to the node and period (`?harness=copilot`): it
narrows the telemetry KPIs (active use, policy decisions, per harness), while enrolment and account kinds keep
counting devices. The **Per harness** card compares the harnesses: active developers, sessions, Tempa's allow,
ask and deny, and cost per harness (totals) and per team and harness (table).

**Every card streams** (#674). The header, the filters and the node picker show at once; each card waits for
its own KPIs only (`<Suspense>` with a "Loading …" placeholder, `components/deferred.tsx`), so a slow KPI holds
up its card and a failing one shows its error in its card, never the whole page. The same holds for the
decisions per policy on Guardrails, for the work board's sections ([work-board.md](work-board.md)) and for the
evidence report behind its header and period form.

**A dashboard that answers questions** (TEMPA-274):

- **Period.** The work board's presets (Today, This week, Last 7 days, Last 30 days, the default) next to the
  dates; the URL keeps the period (`?from=&to=`), so a link opens the same view.
- **Compared with the previous period.** Every rate over the period shows its change in percentage points
  against the period of the same length right before it: the share of known developers active in an average
  week (in total and per team), and Tempa's ask and deny rates. tempa-web gets the earlier figures by asking the
  same KPI for the earlier range; there is no extra API. Enrolment and "On the live config" are a snapshot of
  now (there is no history of heartbeats to compare with), and say so.
- **Plain labels.** `compliance_rate` is shown as **On the live config**: the share of enrolled developers
  whose device runs the live config version. The field keeps its name in the API. Every card says in one line
  what it measures.
- **Tables** sort by any column; a team links to its node page, the Fleet and the Work board (for that team
  and period). Active use is one row per team over the period (known developers, active per average week,
  sessions, share, change in share). Policy decisions are one row per team and policy with a column per
  decision (allow, ask, deny, ...) and a total; every policy is there, and the chart shows the 12 largest with
  the rest behind "Show the other policies". A decision count opens the work board's kanban for that team,
  policy and period (`/insights/work?node=&from=&to=&view=kanban&policy=`, see
  [work-board.md](work-board.md#endpoints)).
- **CSV per table**: the rows as shown, in the order shown, downloaded in the browser; the columns are the
  table's, so team stays the lowest grain and no developer is named in it.

## GET /v1/kpis/{kpi}

`GET /v1/kpis/{kpi}?node=<node id>&from=<ISO time>&to=<ISO time>[&harness=<id>]` (default: the tenant, the
last 28 days, every harness). Needs `kpi.read` (`team_lead`, `auditor`, `node_admin`, `platform_owner`).

- **`harness`** (`claude-code`, `codex`, `gemini-cli`, `copilot`, `antigravity`, or `unknown` for telemetry no harness can be
  told for) narrows the telemetry KPIs (`active_use`, `policy_decisions`, `harness_use`) to one harness; on a
  Postgres KPI it is 422. The answer echoes it (`harness`, `null` for every harness). The MCP tool `get_kpi`
  takes it too, with the same answer and refusals (a parity test proves it). How the harness of a row is
  known: [telemetry.md](telemetry.md#harnesses).

- **The viewer's subtree is always a filter.** Asking for a node inside your scope returns that node;
  asking for a node above it (for example the tenant as a team lead) returns only your own subtrees inside
  it (`scopes` in the answer); a node outside it is 403.
- **Team is the lowest grain.** Rows are grouped per team (and week or policy); no row names or identifies
  a developer or device, and pseudonyms never leave ClickHouse.
- `GET /v1/kpis` lists the available KPIs.

```json
{ "kpi": "enrolment", "title": "Enrolment and live config", "node": "devleaps",
  "scopes": ["devleaps.opco-nl.dept-delivery.team-platform"], "grain": "team", "harness": null,
  "live_version": "3f2c1a9",
  "from": "…", "to": "…",
  "rows": [{ "team": "team-platform", "developers": 3, "enrolled": 2, "in_sync": 1,
             "enrolment_rate": 0.6667, "compliance_rate": 0.5 }] }
```

## Asks report (#679)

`GET /v1/guardrails/asks?node=<node id>&from=<ISO time>&to=<ISO time>[&harness=<id>][&format=csv]` (default: the
tenant, the last 28 days; MCP `get_asks_report`; tempa-web **Guardrails › Asks**). The tool calls Tempa asked
developers to confirm, per rule (the sorted policy ids) and command shape (`gh api`, `mcp:github:create_issue`,
`Write path:home`, never the arguments; [telemetry.md](telemetry.md#asks-679)), the most first, read from
`tempa_asks_between` (the asks and answers rollups). Needs `kpi.read`, as `policy_decisions`, with the same
scoping (the viewer's subtrees inside the node; 403 outside). Counts only: no row names a developer.

Per row: `asks` in the period and `previous_asks` in the period of the same length before it, `trend` (the
change, `null` without previous asks), `approved`, `rejected`, `abandoned` (Esc, or no answer within 15
minutes) and `pending` (still within those 15 minutes), `approval_rate` (approved of approved, rejected and
abandoned; pending asks do not count), `developers` and `teams` who got the ask, `approving_developers`, the open
`exception_requests` for the rule on the viewer's nodes (count and ids, `/guardrails/exceptions`) and the
`suggestions`. `format=csv` gives the same rows as a CSV file; the page downloads the rows it shows.

**Suggestions** (`services/asks_report.py`, `THRESHOLDS`, in the answer as `thresholds`):

| Suggestion | When | Draft this change |
|------------|------|-------------------|
| `allow` | at least 10 asks answered or abandoned, approved at least 95% of the time, by at least 3 different developers, and the shape names a subcommand without a path outside the repo | a `policy_exceptions` entry on the node for `<shape>:*` (`gh api:*`) that waives the rule's policies |
| `narrow_allow` | the same, but the shape is only a program (`curl`) or names a path outside the repo | the same entry, with a narrower `command` the person gives (checked like the setting) |
| `deny` | at least 10 asks, rejected or abandoned at least half of the time; with guidance to put in the policy's reason | a `permissions.deny` rule on the node: `Bash(<shape>:*)`, or `mcp__<server>__<tool>` |
| `review` | 3 or more open exception requests for the rule | none: look at the rule and the requests |

An allow is only drafted where a policy exception can do it: one shell command (not a chain or a script), and a
rule an exception may waive (policy bundles and the default decision, never Tempa's own rules); otherwise the
suggestion's `change` is `null` and the policy bundle is the place to change. `permissions.allow` never changes a
Tempa decision ([policies.md](policies.md)), so an allow is always an exception.

**Draft this change**: `POST /v1/guardrails/asks/draft` (MCP `draft_from_ask`) with the row's `policy_ids`,
`command_shape` and `tool_name`, the suggestion's `kind` (`allow` or `deny`), the `node` and, for an allow,
optionally a narrower `command`. tempa-api derives the change again from the rule and the shape (never from the
caller), starts a draft from the live version with it (audited `config.draft_create`, origin `asks_report`) and
runs the policy test runner on the recorded shape as a sample, the draft next to live (`tests`). It never
publishes: the draft goes through the normal approval and publish. Needs `config.edit` on the tenant node, as
changing a draft's files; 422 when no setting can express the change or the config refuses it there (a locked
setting), and nothing is created.

## Configuration

| Variable | Value |
|----------|-------|
| `TEMPA_TELEMETRY_STORE` | the telemetry store the telemetry KPIs read: `clickhouse` (the default when `TEMPA_CLICKHOUSE_URL` is set); see [telemetry.md](telemetry.md#the-telemetry-store) |
| `TEMPA_CLICKHOUSE_URL` | ClickHouse HTTP endpoint, `http://tempa-clickhouse:8123` in the clusters |
| `TEMPA_CLICKHOUSE_USER`, `TEMPA_CLICKHOUSE_PASSWORD` | the read-only ClickHouse user for the views, `tempa_reader` |
| `TEMPA_CLICKHOUSE_DATABASE` | `tempa` |

**Tenant isolation.** Every question to the telemetry store names the caller's tenant. The ClickHouse store's
client is bound to it and sends it with every query as the setting `SQL_tempa_tenant`; row policies on the
telemetry tables let `tempa_reader` see only that tenant's rows, and nothing at all without it. The SQL still
filters on `{tenant:String}` as well. See [telemetry.md](telemetry.md#tenant-isolation-in-clickhouse).

Without a telemetry store, `enrolment` and `account_kinds` still work and the others answer 503; on an
installation that sends its telemetry to its own OTEL product only (`TEMPA_TELEMETRY_STORE=none`, TEMPA-330) they
answer 409, "telemetry is sent to your own OTEL product", and tempa-web says so.

## Adding a KPI

A Postgres KPI: add `api/kpis/<name>.sql` with the `-- kpi:`, `-- engine: postgres` and `-- title:` header
lines, take the scope as `:paths` (ltree paths), group by team, then add its row mapping in `tempa_api/kpis.py`
and a test proving scope isolation.

A telemetry KPI: add its name and title to `TELEMETRY_KPIS` in `tempa_api/kpis.py`, a row type in
`telemetry_store/rows.py` and a method to `TelemetryStore`, and implement it in every store: for ClickHouse a
`telemetry_store/clickhouse/sql/<name>.sql` with `-- kpi:` and `-- engine: clickhouse` headers that takes the
scope as `{paths:Array(String)}` (dotted node paths) and groups by team. A ClickHouse query that reads a new
table needs a `tempa_tenant` row policy on it in `deploy/clickhouse/views.sql` (a test checks every TTL table
has one); one that reads the views gets it already. Prefer the rollups for anything per session or per
decision over a period: they read a few rows per session and day, the views every event.
