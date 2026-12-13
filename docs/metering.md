# Usage metering (TEMPA-072)

Tempa meters per tenant and per day what billing (TEMPA-073) and the cost per tenant (TEMPA-076) need: how many
developers were active, how many telemetry records the tenant sent and how many policy decisions it asked
tempa-api for. Metering is **plan-agnostic**: it stores what happened, never a tier, a price or a limit.

## What is counted

One row per tenant, day and metric in Postgres (`usage_daily`, migration 0031). Days are **UTC** days.

| Metric | What it counts | Source |
|--------|----------------|--------|
| `active_developers` | distinct people with at least one decide call or one telemetry record that day | both |
| `active_developers_month` | distinct people with either from the 1st of the day's month up to and including that day | both |
| `telemetry_events` | telemetry records stored for the tenant that day: log records, spans and metric data points (as the ingest quota counts them) | ClickHouse |
| `decide_calls` | `POST /v1/decide` calls answered with a decision (a 429 or 503 is not one) | Postgres (`decide_tally`) |

- **People are pseudonyms.** A person is matched by the telemetry pseudonym (`tempa.user`, the tenant-salted
  HMAC of the user id, [telemetry.md](telemetry.md)), so someone with both telemetry and decide calls counts
  once. `usage_daily` holds counts only; `decide_tally` holds per day and pseudonym the number of decide calls
  (no name, no e-mail address, no user id). Without `TEMPA_TELEMETRY_PSEUDONYM_SECRET` a decide caller is a hash
  of the user id within the tenant instead.
- **Why a month metric.** Distinct people do not add up over days: ten people active on two days each is ten
  people, not twenty. The month's figure is kept per day, so the last day of a month holds the month's active
  developers.
- **Since TEMPA-123** the CLI decides most tool calls locally from the signed profile; `decide_calls` counts only
  what reached tempa-api. Local decisions show up in telemetry (`policy.decision` events).

## The job

- **Hourly** (`TEMPA_USAGE_METERING_MINUTES`, default 60; 0 turns it off): every tenant that is not being
  deleted, yesterday and today. Yesterday again, so telemetry that arrives after midnight is in it.
- **Idempotent.** A day is recomputed from its sources and each metric is upserted on
  `(tenant_id, day, metric)`, replacing the stored value. Running a day again, or two replicas running at the
  same time, never counts anything twice.
- **Each tenant in its own session bound to it** (row-level security); ClickHouse is read through the
  tenant-bound reader (row policies, TEMPA-054). Listing the tenant ids is the one system-context read.
- **ClickHouse down**: the tenant is skipped and logged (`usage metering of tenant … failed`); its stored days
  stay as they were and the next run fills them in. **ClickHouse not configured** (`TEMPA_CLICKHOUSE_URL`
  unset): telemetry counts as none and only decide calls are metered.
- **Again by hand**: `POST /v1/operator/usage/run?from=YYYY-MM-DD&to=YYYY-MM-DD[&tenant=<id>]` (operators, MCP
  `run_usage_metering`, at most 400 days, audited `usage.meter`). Use it to backfill after a deploy or after a
  ClickHouse outage longer than a day.
- **Retention**: `decide_tally` rows older than 400 days are deleted by the job; `usage_daily` is kept (a few
  rows per tenant and day). ClickHouse keeps events 90 days by default: a range older than the tenant's events
  retention cannot be metered again.

## Reading it

| Who | How |
|-----|-----|
| A tenant's platform owner | `GET /v1/tenant/usage?from&to` (MCP `get_tenant_usage`) |
| The installation's operators | `GET /v1/operator/usage?from&to` (MCP `list_usage`), tempa-web `/operator/usage` |

`from` and `to` are days (`YYYY-MM-DD`, UTC, inclusive); `to` defaults to today, `from` to the 1st of `to`'s
month; at most 400 days. The answer has the metered `days` (a day the job has not metered yet is missing),
`totals` (telemetry events and decide calls summed, the peak `active_developers`, the metered days) and
`months`: per calendar month in the range its distinct active developers from the 1st up to the last metered
day in the range (`through`).

## Cost per tenant (TEMPA-076)

The operators see an **estimated** infrastructure cost per tenant next to its revenue: tempa-web
`/operator/costs`, `GET /v1/operator/costs?from&to`, MCP `list_tenant_costs`. Operators only (403 for everyone
else, a tenant's platform owner included).

The estimate applies four unit prices from tempa-api's settings to the metered usage of the period. They are
not secrets; the answer names the prices it used (`cost_model`). Amounts are EUR, sent as decimal strings
rounded to cents (each part for show, the total from the exact parts).

| Part | Setting (default) | Applied to |
|------|-------------------|------------|
| `base` | `TEMPA_COST_TENANT_MONTH_EUR` (5.00) | every tenant, per month, prorated by the days of each calendar month in the period |
| `developers` | `TEMPA_COST_ACTIVE_DEVELOPER_MONTH_EUR` (0.50) | each calendar month's distinct active developers (`months[].active_developers`) |
| `telemetry` | `TEMPA_COST_MILLION_TELEMETRY_EVENTS_EUR` (2.00) | per million telemetry events |
| `decide` | `TEMPA_COST_MILLION_DECIDE_CALLS_EUR` (1.00) | per million decide calls |

A negative price refuses to start; 0 leaves a part out. **The defaults are starting points, not measured
costs.** Calibrate them once a month against the cloud bill: split the month's Tempa cost into what does not
grow with use (Postgres, the cluster's base, backups: divided by the number of tenants is `tenant_month`), what
grows with people (API replicas for profile syncs, heartbeats and the MCP proxy: divided by the month's active
developers) and what grows with telemetry (ClickHouse storage and ingest: divided by millions of events), and
set the four variables in the deployment (plain values, no secret store needed).

**Revenue** (TEMPA-077) is the tenant's Stripe invoices paid in the period, excluding tax (EUR), kept from the
`invoice.paid` webhook (the cloud module's billing documentation); the **margin** is revenue minus the
estimated cost. Both are `null` (`revenue_note` says why) while billing is not configured.

## How billing reads it

Billing (TEMPA-073, Stripe, the cloud module's billing documentation) charges per active developer per month (E6: "a billable
developer is an active developer"). Its seat job does this:

1. Wait until the month is closed: the job meters a day again the day after, so read on the 2nd of the next
   month or later (or meter the last day again first with `POST /v1/operator/usage/run`).
2. Read the month's figure in tempa-api's service layer: `usage.month_active_developers(session, tenant,
   month)` (the `active_developers_month` value of the month's last metered day; None when nothing is metered)
   or the same through `GET /v1/tenant/usage?from=<1st>&to=<last day>` → `months[0].active_developers`.
3. Report that number to Stripe as the quantity (seats) for the month, idempotently keyed on tenant and month,
   and keep the free tier, the price and any minimum in the plan catalogue (TEMPA-071), not here.

Open choices for that story: whether admins and auditors without activity are free (they are not counted
here unless they have a decide call or telemetry) and whether the month follows UTC or the customer's time
zone (metering is UTC today; a different zone needs a different day boundary, not a different table).
