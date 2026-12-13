"""telemetry in Postgres: logs, spans and metric points, partitioned by day (TEMPA-329)

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-01

The Postgres telemetry store (`TEMPA_TELEMETRY_STORE=postgres`, docs/telemetry.md "The telemetry store") keeps
what ingest accepted in three tables, one row per log record, span and metric data point
(`telemetry_store/postgres/otlp.py` says which columns), and adds a batch up per day as it writes it: its
sessions into `telemetry_session_days` and Tempa's decisions into `telemetry_decision_days`, the rollups of
ClickHouse's `rollup_session_days` and `rollup_decision_days` (#674), so the KPIs and the work board read a few
rows per day instead of every event. Created on every installation; the tables stay empty while another store
is in use.

- **Partitioned by day** (`ts`, declarative range partitioning, no extension: Azure Database for PostgreSQL
  Flexible Server has it). The partitions live in the schema `telemetry_partitions`, which the app role has no
  access to: tempa-api reads and writes through the parent tables only, so their row-level security always
  applies.
- **Row-level security per tenant** on the parents, the forced `tenant_isolation` policy of every tenant table.
  No foreign key to `tenants`: a deleted tenant's telemetry goes with its telemetry deletion job (TEMPA-055).
- `telemetry_ensure_partitions(first, last)` creates the day partitions of a range (at most 32 days, so a client
  clock far off cannot create thousands); tempa-api calls it before it writes a day it has not seen.
- `telemetry_expire(now)` is the retention: a past day's partition goes once every row in it is past the
  retention stamped on it at ingest (`retention_days`), else only those rows are deleted. Run by the retention
  job; the purge per tenant (TEMPA-285) deletes what a shorter retention no longer keeps.

Both functions are SECURITY DEFINER (they create and drop tables, which the app role may not) with a fixed
search_path, serialised by an advisory lock. Idempotent; downgrade drops the tables, partitions and functions.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0065"
down_revision: str | None = "0064"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY = "tenant_isolation"
CONDITION = (
    "current_setting('tempa.system', true) = 'on' OR tenant_id = current_setting('tempa.tenant_id', true)"
)
TABLES = (
    "telemetry_logs",
    "telemetry_spans",
    "telemetry_metrics",
    "telemetry_session_days",
    "telemetry_decision_days",
)
SCHEMA = "telemetry_partitions"

COMMON = """
    tenant_id varchar(64) NOT NULL,
    ts timestamptz NOT NULL,
    retention_days integer NOT NULL CHECK (retention_days BETWEEN 1 AND 3650),
    node text NOT NULL DEFAULT '',
    node_path text NOT NULL DEFAULT '',
    team text NOT NULL DEFAULT '',
    device text NOT NULL DEFAULT '',
    user_hash text NOT NULL DEFAULT '',
    profile_version text NOT NULL DEFAULT '',
    service text NOT NULL DEFAULT '',
    harness text NOT NULL DEFAULT 'unknown',
    session_id text NOT NULL DEFAULT '',
    attributes jsonb NOT NULL DEFAULT '{}',
    resource jsonb NOT NULL DEFAULT '{}'"""

CREATE = {
    "telemetry_logs": f"""
CREATE TABLE IF NOT EXISTS telemetry_logs ({COMMON},
    event text NOT NULL DEFAULT '',
    activity text NOT NULL DEFAULT '',
    work_board text NOT NULL DEFAULT 'team',
    decision text NOT NULL DEFAULT '',
    policy_ids text[] NOT NULL DEFAULT '{{}}',
    amount double precision NOT NULL DEFAULT 0,
    body text NOT NULL DEFAULT ''
) PARTITION BY RANGE (ts)""",
    "telemetry_spans": f"""
CREATE TABLE IF NOT EXISTS telemetry_spans ({COMMON},
    span_name text NOT NULL DEFAULT '',
    trace_id text NOT NULL DEFAULT '',
    span_id text NOT NULL DEFAULT '',
    duration_ms double precision NOT NULL DEFAULT 0,
    status text NOT NULL DEFAULT '',
    conversation_id text NOT NULL DEFAULT '',
    operation text NOT NULL DEFAULT '',
    amount double precision NOT NULL DEFAULT 0,
    nano_aiu bigint NOT NULL DEFAULT 0
) PARTITION BY RANGE (ts)""",
    "telemetry_metrics": f"""
CREATE TABLE IF NOT EXISTS telemetry_metrics ({COMMON},
    metric text NOT NULL DEFAULT '',
    kind text NOT NULL DEFAULT '',
    value double precision NOT NULL DEFAULT 0,
    is_delta boolean NOT NULL DEFAULT false
) PARTITION BY RANGE (ts)""",
    "telemetry_session_days": """
CREATE TABLE IF NOT EXISTS telemetry_session_days (
    tenant_id varchar(64) NOT NULL,
    ts timestamptz NOT NULL,
    session_id text NOT NULL,
    retention_kind text NOT NULL CHECK (retention_kind IN ('events', 'aggregates')),
    retention_days integer NOT NULL CHECK (retention_days BETWEEN 1 AND 3650),
    node text NOT NULL,
    node_path text NOT NULL,
    team text NOT NULL,
    device text NOT NULL,
    user_hash text NOT NULL,
    seen_harness text COLLATE "C" NOT NULL DEFAULT '',
    first_at timestamptz NOT NULL,
    last_at timestamptz NOT NULL,
    prompts bigint NOT NULL DEFAULT 0,
    tool_results bigint NOT NULL DEFAULT 0,
    policy_denials bigint NOT NULL DEFAULT 0,
    cost_usd double precision NOT NULL DEFAULT 0,
    counted_tokens double precision NOT NULL DEFAULT 0,
    token_points bigint NOT NULL DEFAULT 0,
    agent_turn_tokens double precision NOT NULL DEFAULT 0
) PARTITION BY RANGE (ts)""",
    "telemetry_decision_days": """
CREATE TABLE IF NOT EXISTS telemetry_decision_days (
    tenant_id varchar(64) NOT NULL,
    ts timestamptz NOT NULL,
    retention_days integer NOT NULL CHECK (retention_days BETWEEN 1 AND 3650),
    node_path text NOT NULL,
    node text NOT NULL,
    team text NOT NULL,
    harness text NOT NULL,
    policy_id text NOT NULL,
    decision text NOT NULL,
    outcome text NOT NULL,
    decisions bigint NOT NULL DEFAULT 0,
    decision_events bigint NOT NULL DEFAULT 0
) PARTITION BY RANGE (ts)""",
}

INDEXES = (
    # Tempa's decisions per day, node, team, harness, policy and decision (ClickHouse's rollup_decision_days).
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_telemetry_decision_days ON telemetry_decision_days "
    "(tenant_id, ts, retention_days, node_path, node, team, harness, policy_id, decision)",
    # The rollup's key: one row per session and day (`ts`, its midnight), retention and stamp; tempa-api adds a
    # batch's partial totals to it (`INSERT ... ON CONFLICT DO UPDATE`).
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_telemetry_session_days ON telemetry_session_days "
    "(tenant_id, ts, session_id, retention_kind, retention_days, node_path, node, team, device, user_hash)",
    "CREATE INDEX IF NOT EXISTS ix_telemetry_logs_tenant_ts ON telemetry_logs (tenant_id, ts)",
    "CREATE INDEX IF NOT EXISTS ix_telemetry_logs_session ON telemetry_logs (tenant_id, session_id, ts)",
    "CREATE INDEX IF NOT EXISTS ix_telemetry_logs_event ON telemetry_logs (tenant_id, event, ts)",
    # The asks report's asks and the work board's events: a few rows a day among thousands.
    "CREATE INDEX IF NOT EXISTS ix_telemetry_logs_asks ON telemetry_logs (tenant_id, ts) "
    "WHERE event = 'policy.decision' AND decision = 'ask'",
    "CREATE INDEX IF NOT EXISTS ix_telemetry_logs_work ON telemetry_logs (tenant_id, ts) "
    "WHERE event IN ('work.item', 'work.step')",
    "CREATE INDEX IF NOT EXISTS ix_telemetry_spans_tenant_ts ON telemetry_spans (tenant_id, ts)",
    "CREATE INDEX IF NOT EXISTS ix_telemetry_metrics_tenant_ts ON telemetry_metrics (tenant_id, ts)",
)

ENSURE = f"""
CREATE OR REPLACE FUNCTION telemetry_ensure_partitions(p_first date, p_last date) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
    d date;
    t text;
    part text;
    created integer := 0;
BEGIN
    IF p_first IS NULL OR p_last IS NULL OR p_last < p_first OR p_last - p_first > 31 THEN
        RAISE EXCEPTION 'telemetry partitions: at most 32 days at a time, not % to %', p_first, p_last;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtext('telemetry_partitions'));
    FOR d IN SELECT generate_series(p_first, p_last, interval '1 day')::date LOOP
        FOREACH t IN ARRAY ARRAY['telemetry_logs', 'telemetry_spans', 'telemetry_metrics', 'telemetry_session_days',
                                   'telemetry_decision_days'] LOOP
            part := t || '_p' || to_char(d, 'YYYYMMDD');
            IF to_regclass('{SCHEMA}.' || part) IS NULL THEN
                EXECUTE format(
                    'CREATE TABLE {SCHEMA}.%I PARTITION OF public.%I FOR VALUES FROM (%L) TO (%L)',
                    part, t, d::timestamp AT TIME ZONE 'UTC', (d + 1)::timestamp AT TIME ZONE 'UTC'
                );
                created := created + 1;
            END IF;
        END LOOP;
    END LOOP;
    RETURN created;
END;
$$
"""

EXPIRE = f"""
CREATE OR REPLACE FUNCTION telemetry_expire(p_now timestamptz) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp SET timezone = 'UTC' AS $$
DECLARE
    p record;
    day date;
    keeps boolean;
    dropped integer := 0;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('telemetry_partitions'));
    FOR p IN
        SELECT c.relname AS part
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_class parent ON parent.oid = i.inhparent
        WHERE n.nspname = '{SCHEMA}'
          AND parent.relname IN ('telemetry_logs', 'telemetry_spans', 'telemetry_metrics', 'telemetry_session_days',
                                 'telemetry_decision_days')
          AND c.relname ~ '_p[0-9]{{8}}$'
    LOOP
        day := to_date(right(p.part, 8), 'YYYYMMDD');
        CONTINUE WHEN day + 1 > p_now::date;
        EXECUTE format(
            'SELECT EXISTS (SELECT 1 FROM {SCHEMA}.%I WHERE ts >= %L::timestamptz - make_interval(days => retention_days))',
            p.part, p_now
        ) INTO keeps;
        IF keeps THEN
            EXECUTE format(
                'DELETE FROM {SCHEMA}.%I WHERE ts < %L::timestamptz - make_interval(days => retention_days)',
                p.part, p_now
            );
        ELSE
            EXECUTE format('DROP TABLE {SCHEMA}.%I', p.part);
            dropped := dropped + 1;
        END IF;
    END LOOP;
    RETURN dropped;
END;
$$
"""


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    for table in TABLES:
        op.execute(CREATE[table])
    for index in INDEXES:
        op.execute(index)
    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"CREATE POLICY {POLICY} ON {table} FOR ALL USING ({CONDITION}) WITH CHECK ({CONDITION})")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(ENSURE)
    op.execute(EXPIRE)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS telemetry_expire(timestamptz)")
    op.execute("DROP FUNCTION IF EXISTS telemetry_ensure_partitions(date, date)")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
