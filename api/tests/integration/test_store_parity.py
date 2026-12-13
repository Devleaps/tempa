"""Both telemetry stores give the same answers (TEMPA-331).

One data set (`tests/telemetry_store_fixture.py`: Claude Code's events, counters and an answered ask, Tempa's
decisions and asks, work events, Codex's tokens, Copilot's agent turn, and a second tenant) is processed as
ingest processes it, then loaded into ClickHouse through the real OTEL Collector and into Postgres through the
Postgres store's own write path. Every question of `TelemetryStore` is then asked of both, for the tenant, for
the other tenant and for a part of the tree outside the data, and the answers must be equal: the same rows,
with the same values. Lists whose order a store does not define (ids, people, rows of the same time) are
compared as sets; sums of floats are rounded.

Needs ClickHouse with the collector (`docker compose up clickhouse otel-collector`, `clickhouse-init`) and a
Postgres (`TEMPA_TEST_DATABASE_URL`): the CI job `telemetry-parity`.
"""

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, text

from tempa_api.telemetry.codec import PROTOBUF
from tempa_api.telemetry_store import TelemetryStore
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tempa_api.telemetry_store.clickhouse.client import ClickHouse
from tempa_api.telemetry_store.postgres import PostgresStore
from tempa_api.telemetry_store.postgres import store as pg
from tests import telemetry_store_fixture as fx
from tests.integration.test_otel_pipeline import (
    CLICKHOUSE_URL,
    COLLECTOR_TOKEN,
    COLLECTOR_URL,
    READER_PASSWORD,
    READER_USER,
    eventually,
    query,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CLICKHOUSE_URL, reason="TEMPA_CLICKHOUSE_URL is not set"),
    pytest.mark.skipif(
        not os.environ.get("TEMPA_TEST_DATABASE_URL"), reason="TEMPA_TEST_DATABASE_URL is not set"
    ),
]

PATHS = {"ExportLogsServiceRequest": "/v1/logs", "ExportMetricsServiceRequest": "/v1/metrics"}
PATHS["ExportTraceServiceRequest"] = "/v1/traces"


@pytest.fixture(scope="module")
def data() -> fx.DataSet:
    run = uuid.uuid4().hex[:8]
    return fx.DataSet(run=run, tenant=f"zz-par-{run}", other=f"zz-par-{run}-b")


@pytest.fixture(scope="module")
def exports(data: fx.DataSet) -> list[tuple[str, Any]]:
    return fx.load(data)


@pytest.fixture(scope="module")
def clickhouse(data: fx.DataSet, exports: list[tuple[str, Any]]) -> ClickHouseStore:
    """The data set through the collector into ClickHouse, as ingest forwards it."""
    for _, export in exports:
        response = httpx.post(
            f"{COLLECTOR_URL}{PATHS[type(export).__name__]}",
            content=export.SerializeToString(),
            headers={"Content-Type": PROTOBUF, "Authorization": f"Bearer {COLLECTOR_TOKEN}"},
            timeout=30,
        )
        assert response.status_code == 200, response.text
    sessions = [data.claude, data.codex, data.other_session]

    def arrived() -> bool:
        rows = query(
            "SELECT count() AS n FROM otel_logs WHERE LogAttributes['session.id'] IN {s:Array(String)} "
            "OR LogAttributes['conversation.id'] IN {s:Array(String)}",
            s=str(sessions),
        )
        traces = query(
            "SELECT count() AS n FROM otel_traces "
            "WHERE SpanAttributes['gen_ai.conversation.id'] = {c:String}",
            c=data.copilot,
        )
        metrics = query(
            "SELECT count() AS n FROM otel_metrics_sum WHERE Attributes['session.id'] = {s:String}",
            s=data.claude,
        )
        logs = sum(
            len(e.resource_logs[0].scope_logs[0].log_records)
            for _, e in exports
            if hasattr(e, "resource_logs")
        )
        return int(rows[0]["n"]) >= logs and int(traces[0]["n"]) >= 3 and int(metrics[0]["n"]) >= 8

    eventually(arrived)
    assert CLICKHOUSE_URL
    url = CLICKHOUSE_URL
    return ClickHouseStore(
        lambda tenant: ClickHouse(url, READER_USER, READER_PASSWORD, "tempa", tenant=tenant), url=url
    )


@pytest.fixture
def postgres(
    app_engine: Engine, admin_engine: Engine, data: fx.DataSet, exports: list[tuple[str, Any]]
) -> Iterator[PostgresStore]:
    store = PostgresStore(app_engine)
    for tenant, export in exports:
        store.write(tenant, export)
    yield store
    with admin_engine.begin() as conn:
        for table in pg.TABLES:
            conn.execute(text(f"DELETE FROM {table} WHERE tenant_id LIKE 'zz-par-%'"))


def normal(value: Any) -> Any:
    """An answer with the order a store does not define taken out, and floats rounded."""
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {k: normal(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        items = [normal(v) for v in value]
        return sorted(items, key=repr)
    return value


Question = tuple[str, tuple[Any, ...]]
"""A store method's name and its arguments."""


def questions(data: fx.DataSet) -> dict[str, Question]:
    """Every question of the interface, for both tenants, in and outside the data's part of the tree."""
    now = datetime.now(UTC).replace(microsecond=0)
    start, end = now - timedelta(hours=1), now + timedelta(minutes=5)
    window, history, live = start - timedelta(days=30), now - timedelta(days=30), now - timedelta(minutes=10)
    previous = start - (end - start)
    midnight = now.replace(hour=0, minute=0, second=0)
    days_period = (midnight - timedelta(days=3), midnight + timedelta(days=1))
    days = ((now - timedelta(days=1)).date(), (now + timedelta(days=1)).date())
    sessions = [data.claude, data.codex, data.copilot, data.other_session]
    out: dict[str, Question] = {}
    for t in (data.tenant, data.other):
        for paths, where in ((fx.SCOPE, "in"), (fx.OUTSIDE, "out")):
            at = f"{t}/{where}"
            for harness in (None, "claude-code", "codex", "copilot"):
                for kpi in ("active_use", "policy_decisions", "harness_use"):
                    out[f"{kpi} {at}/{harness}"] = (kpi, (t, paths, start, end, harness))
                    # Whole days too: the stores' rollups answer them, the raw rows only the ends.
                    out[f"{kpi} {at}/{harness}/days"] = (kpi, (t, paths, *days_period, harness))
                out[f"asks {at}/{harness}"] = ("asks", (t, paths, previous, start, end, harness, 200))
            out[f"work_now {at}"] = ("work_now", (t, paths, live, now - timedelta(days=2), history))
            out[f"live_sessions {at}"] = ("live_sessions", (t, paths, live))
            out[f"work_items {at}"] = ("work_items", (t, paths, start, end, window))
            out[f"work_delivered {at}"] = ("work_delivered", (t, paths, start, end, window))
            out[f"item_changes {at}"] = ("item_changes", (t, paths, data.key, start))
            out[f"item_events {at}"] = ("item_events", (t, paths, sessions, start))
            for policy in ("no-secrets", "github", "(none)"):
                out[f"policy_sessions {at}/{policy}"] = ("policy_sessions", (t, paths, start, end, policy))
        out[f"active_developers {t}"] = ("active_developers", (t, start, end))
        out[f"session_totals {t}"] = ("session_totals", (t, sessions, history))
        out[f"own_decisions {t}"] = ("own_decisions", (t, data.user(t), start, end, 200))
        out[f"records_by_day {t}"] = ("records_by_day", (t, *days))
    return out


def ask(store: TelemetryStore, question: Question) -> Any:
    method, args = question
    return getattr(store, method)(*args)


def test_both_stores_give_the_same_answers(
    clickhouse: ClickHouseStore, postgres: PostgresStore, data: fx.DataSet
) -> None:
    asked = questions(data)
    different = {}
    for name, question in asked.items():
        from_clickhouse, from_postgres = normal(ask(clickhouse, question)), normal(ask(postgres, question))
        if from_clickhouse != from_postgres:
            different[name] = {"clickhouse": from_clickhouse, "postgres": from_postgres}
    assert different == {}
    # Not vacuous: the data set reaches every question.
    answered = {name.split()[0] for name, question in asked.items() if ask(postgres, question)}
    method_names = {
        "active_use",
        "policy_decisions",
        "harness_use",
        "active_developers",
        "work_now",
        "live_sessions",
        "policy_sessions",
        "work_items",
        "work_delivered",
        "session_totals",
        "item_changes",
        "item_events",
        "asks",
        "own_decisions",
        "records_by_day",
    }
    assert answered == method_names


def test_every_question_of_the_interface_is_compared(data: fx.DataSet) -> None:
    compared = {name.split()[0] for name in questions(data)}
    reads = {
        name
        for name in vars(TelemetryStore)
        if not name.startswith("_")
        and name
        not in {
            "cached",
            "probe",
            "retention_limits",
            "has_older",
            "delete_older",
            "delete_tenant",
            "expire",
        }
    }
    assert reads == compared
