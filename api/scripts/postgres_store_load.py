"""Load test of the Postgres telemetry store (TEMPA-329): write what N developers send in D days through the
store's own write path, then time the dashboards' questions on it and report the size on disk.

    cd api && TEMPA_LOAD_DATABASE_URL=postgresql+psycopg://... uv run scripts/postgres_store_load.py --days 7

The database must be migrated (`alembic upgrade head`). The rows go to the tenant `zz-load` and are deleted
again at the end unless `--keep` is given. The volume per developer and working day is a busy Claude Code
user's, from the dev cluster's ClickHouse (docs/telemetry.md): about 3,000 log records (prompts, model calls,
tool results and decisions, Tempa's own decisions and work events) and 2,000 metric data points (counters
every minute of activity), in exports of 50 log records and 40 points, as the OTLP exporters batch them.
"""

import argparse
import os
import statistics
import time
from datetime import UTC, datetime, timedelta

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.logs.v1.logs_pb2 import LogRecord, ResourceLogs, ScopeLogs
from opentelemetry.proto.metrics.v1.metrics_pb2 import (
    AggregationTemporality,
    Metric,
    NumberDataPoint,
    ResourceMetrics,
    ScopeMetrics,
    Sum,
)
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from sqlalchemy import create_engine, text

from tempa_api.telemetry_store.postgres import PostgresStore

TENANT = "zz-load"
LOGS_PER_DAY = 3000
POINTS_PER_DAY = 2000
LOGS_PER_EXPORT = 50
POINTS_PER_EXPORT = 40
TEAMS = 5
MIX: tuple[tuple[int, str, dict[str, str]], ...] = (
    (2, "claude_code.user_prompt", {}),
    (16, "claude_code.api_request", {"model": "claude-opus-5-5", "cost_usd": "0.04"}),
    (26, "claude_code.tool_result", {"tool_name": "Bash", "success": "true", "duration_ms": "830"}),
    (25, "claude_code.tool_decision", {"tool_name": "Bash", "decision": "accept", "source": "config"}),
    (1, "claude_code.tool_decision", {"tool_name": "Bash", "decision": "accept", "source": "user_temporary"}),
    (26, "policy.decision", {"decision": "allow", "policy_ids": '["universal"]', "tool_name": "Bash"}),
    (1, "policy.decision", {"decision": "ask", "policy_ids": '["github"]', "command_shape": "gh api"}),
    (1, "policy.decision", {"decision": "deny", "policy_ids": '["no-secrets"]', "tool_name": "Read"}),
    (1, "work.item", {"key": "acme-example/billing#12", "tracker": "github"}),
    (1, "work.step", {"step": "develop", "sub_step": "build", "key": "acme-example/billing#12"}),
)
"""Per hundred log records: a tool call is Claude Code's decision and result and Tempa's decision; one ask and
one deny, a prompt and the model calls; the work board's events are a handful a day."""
EVENTS = tuple((name, attributes) for weight, name, attributes in MIX for _ in range(weight))


def kvs(values: dict[str, str]) -> list[KeyValue]:
    return [KeyValue(key=k, value=AnyValue(string_value=v)) for k, v in values.items()]


def resource(dev: int, service: str) -> Resource:
    team = f"team-{dev % TEAMS}"
    return Resource(
        attributes=kvs(
            {
                "service.name": service,
                "tempa.tenant": TENANT,
                "tempa.node": team,
                "tempa.node_path": f"zz-load.opco.{team}",
                "tempa.team": team,
                "tempa.user": f"user-{dev:04d}",
                "tempa.device": f"device-{dev:04d}",
                "tempa.harness": "claude-code",
                "tempa.retention_days": "90",
                "tempa.work_board": "team",
            }
        )
    )


def nanos(at: datetime) -> int:
    return int(at.timestamp()) * 1_000_000_000 + at.microsecond * 1000


def log_export(dev: int, session: str, start: datetime, n: int, first: int = 0) -> ExportLogsServiceRequest:
    """Claude Code's own events and the tempa CLI's (its decisions and work events), as two resources."""
    records: dict[str, list[LogRecord]] = {"claude-code": [], "tempa-cli": []}
    for i in range(n):
        name, attributes = EVENTS[(first + i) % len(EVENTS)]
        at = nanos(start + timedelta(seconds=6 * i))
        service = "claude-code" if name.startswith("claude_code.") else "tempa-cli"
        records[service].append(
            LogRecord(
                time_unix_nano=at,
                observed_time_unix_nano=at,
                event_name=name,
                attributes=kvs({"session.id": session, "harness": "claude-code"} | attributes),
            )
        )
    return ExportLogsServiceRequest(
        resource_logs=[
            ResourceLogs(resource=resource(dev, service), scope_logs=[ScopeLogs(log_records=logs)])
            for service, logs in records.items()
        ]
    )


def metric_export(dev: int, session: str, start: datetime, n: int) -> ExportMetricsServiceRequest:
    points = [
        NumberDataPoint(
            time_unix_nano=nanos(start + timedelta(seconds=60 * i)),
            as_double=120.0,
            attributes=kvs({"session.id": session, "type": "input", "model": "claude-opus-5-5"}),
        )
        for i in range(n)
    ]
    metric = Metric(
        name="claude_code.token.usage",
        sum=Sum(
            data_points=points, aggregation_temporality=AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA
        ),
    )
    return ExportMetricsServiceRequest(
        resource_metrics=[
            ResourceMetrics(
                resource=resource(dev, "claude-code"), scope_metrics=[ScopeMetrics(metrics=[metric])]
            )
        ]
    )


def write_days(store: PostgresStore, developers: int, days: int, now: datetime) -> list[float]:
    """Every developer's day, oldest day first; the seconds each export took."""
    took: list[float] = []
    for day in range(days, 0, -1):
        morning = (now - timedelta(days=day)).replace(hour=8, minute=0, second=0, microsecond=0)
        for dev in range(developers):
            session = f"s-{dev}-{day}"
            for b in range(LOGS_PER_DAY // LOGS_PER_EXPORT):
                started = time.perf_counter()
                store.write(
                    TENANT,
                    log_export(
                        dev, session, morning + timedelta(minutes=5 * b), LOGS_PER_EXPORT, b * LOGS_PER_EXPORT
                    ),
                )
                took.append(time.perf_counter() - started)
            for b in range(POINTS_PER_DAY // POINTS_PER_EXPORT):
                started = time.perf_counter()
                store.write(
                    TENANT,
                    metric_export(dev, session, morning + timedelta(minutes=10 * b), POINTS_PER_EXPORT),
                )
                took.append(time.perf_counter() - started)
        print(f"  day -{day}: {developers} developers written", flush=True)
    return took


def timed(label: str, call: object) -> None:
    runs = []
    for _ in range(3):
        started = time.perf_counter()
        rows = call()  # type: ignore[operator]
        runs.append((time.perf_counter() - started) * 1000)
    print(f"  {label:<28} {min(runs):8.1f} ms (best of 3), {len(rows)} rows")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--developers", type=int, default=50)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--queries-only", action="store_true", help="time the questions on kept rows")
    args = parser.parse_args()
    url = os.environ["TEMPA_LOAD_DATABASE_URL"]
    engine = create_engine(url)
    store = PostgresStore(engine)
    now = datetime.now(UTC)
    rows = args.developers * args.days * (LOGS_PER_DAY + POINTS_PER_DAY)

    if not args.queries_only:
        print(f"writing {args.developers} developers x {args.days} days")
        started = time.perf_counter()
        took = write_days(store, args.developers, args.days, now)
        seconds = time.perf_counter() - started
        rate = rows / seconds
        print(f"wrote {rows:,} rows in {len(took):,} exports in {seconds:.0f} s: {rate:,.0f} rows/s")
        took.sort()
        print(
            f"  per export: p50 {statistics.median(took) * 1000:.1f} ms, "
            f"p95 {took[int(len(took) * 0.95)] * 1000:.1f} ms, max {took[-1] * 1000:.1f} ms"
        )

    with engine.connect() as conn:
        size = conn.scalar(
            text(
                "SELECT sum(pg_total_relation_size(c.oid)) FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'telemetry_partitions'"
            )
        )
    print(
        f"on disk (tables and indexes): {int(size or 0) / 1024 / 1024:,.0f} MiB, "
        f"{int(size or 0) / rows:.0f} bytes per row"
    )

    scope = [("zz-load",)]
    month, week = (now - timedelta(days=28), now), (now - timedelta(days=7), now)
    print("dashboard questions (the whole tenant):")
    timed("active_use, 28 days", lambda: store.active_use(TENANT, scope, *month))
    timed("policy_decisions, 28 days", lambda: store.policy_decisions(TENANT, scope, *month))
    timed("harness_use, 28 days", lambda: store.harness_use(TENANT, scope, *month))
    timed("active_use, 7 days", lambda: store.active_use(TENANT, scope, *week))
    timed("work_items, 7 days", lambda: store.work_items(TENANT, scope, *week, week[0] - timedelta(days=30)))
    timed(
        "asks, 28 days", lambda: store.asks(TENANT, scope, month[0] - timedelta(days=28), *month, None, 200)
    )
    timed("records_by_day, 28 days", lambda: store.records_by_day(TENANT, month[0].date(), now.date()))
    timed(
        "work_now",
        lambda: store.work_now(
            TENANT, scope, now - timedelta(days=2), now - timedelta(days=2), now - timedelta(days=30)
        ),
    )

    if not args.keep:
        store.delete_tenant(TENANT)
        print("deleted the load test's rows")


if __name__ == "__main__":
    main()
