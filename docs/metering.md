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

