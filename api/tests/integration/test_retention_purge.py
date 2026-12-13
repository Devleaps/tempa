"""The retention purge (TEMPA-285) against a real ClickHouse: the exporter's own otel_* tables, the reader's
row policies and a lightweight delete.

Needs the compose telemetry stack (CI job `telemetry`), see test_otel_pipeline.py:

    docker compose up -d --wait clickhouse otel-collector && docker compose run --rm clickhouse-init
    TEMPA_CLICKHOUSE_URL=http://127.0.0.1:8123 uv run pytest -m integration tests/integration
"""

import os
import time
from collections.abc import Iterator

import httpx
import pytest

from tempa_api.config import Settings
from tempa_api.services import telemetry_retention as purge
from tempa_api.telemetry.token import Retention
from tempa_api.telemetry_store import Limit
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tempa_api.telemetry_store.clickhouse.client import ClickHouseWriter

CLICKHOUSE_URL = os.environ.get("TEMPA_CLICKHOUSE_URL")
ADMIN_USER = os.environ.get("TEMPA_CLICKHOUSE_USER", "tempa")
ADMIN_PASSWORD = os.environ.get("TEMPA_CLICKHOUSE_PASSWORD", "tempa")
READER_USER = os.environ.get("TEMPA_CLICKHOUSE_READER_USER", "tempa_reader")
READER_PASSWORD = os.environ.get("TEMPA_CLICKHOUSE_READER_PASSWORD", "tempa")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CLICKHOUSE_URL, reason="TEMPA_CLICKHOUSE_URL is not set"),
]

SHORT = "zz-test-retention-short"
LONG = "zz-test-retention-long"
TABLES = ("otel_logs", "otel_metrics_sum")
ROLLUPS = ("rollup_session_days", "rollup_decision_days")


def run(sql: str) -> str:
    assert CLICKHOUSE_URL
    response = httpx.post(
        CLICKHOUSE_URL,
        params={"database": "tempa", "mutations_sync": "1"},
        content=sql,
        headers={"X-ClickHouse-User": ADMIN_USER, "X-ClickHouse-Key": ADMIN_PASSWORD},
        timeout=60,
    )
    response.raise_for_status()
    return response.text


def ages(tenant: str, table: str) -> list[int]:
    """The age in days of each of the tenant's rows in `table`, as the administrator sees them."""
    column = "Timestamp" if table == "otel_logs" else "TimeUnix"
    text = run(
        f"SELECT dateDiff('day', {column}, now()) AS age FROM {table} "
        f"WHERE ResourceAttributes['tempa.tenant'] = '{tenant}' ORDER BY age FORMAT TSV"
    )
    return [int(line) for line in text.split()]


def clean() -> None:
    for table in TABLES:
        run(f"ALTER TABLE {table} DELETE WHERE ResourceAttributes['tempa.tenant'] IN ('{SHORT}', '{LONG}')")
    for rollup in ROLLUPS:
        # A lightweight delete: an ALTER DELETE rewrites every daily part of the rollup, which is slow.
        run(f"DELETE FROM {rollup} WHERE tenant IN ('{SHORT}', '{LONG}')")


def seed(tenant: str) -> None:
    """A row of one day and one of thirty days old per table, stamped with a long retention so the TTL
    keeps them: only the purge removes them."""
    resource = f"map('tempa.tenant', '{tenant}', 'tempa.retention_days', '3650')"
    for days in (1, 30):
        run(
            "INSERT INTO otel_logs (Timestamp, ResourceAttributes, Body) "
            f"VALUES (now() - toIntervalDay({days}), {resource}, 'zz-test')"
        )
        run(
            "INSERT INTO otel_metrics_sum (TimeUnix, ResourceAttributes, MetricName, Value) "
            f"VALUES (now() - toIntervalDay({days}), {resource}, 'zz_test', 1)"
        )


@pytest.fixture
def seeded() -> Iterator[None]:
    clean()
    seed(SHORT)
    seed(LONG)
    yield
    clean()


def store() -> ClickHouseStore:
    settings = Settings(
        clickhouse_url=CLICKHOUSE_URL,
        clickhouse_user=READER_USER,
        clickhouse_password=READER_PASSWORD,
        clickhouse_writer_user=ADMIN_USER,
        clickhouse_writer_password=ADMIN_PASSWORD,
    )
    return ClickHouseStore.from_settings(settings)


def wait_for(check: ClickHouseStore, tenant: str, days: int) -> None:
    """The lightweight delete runs in the background: wait until the reader no longer sees the rows."""
    deadline = time.monotonic() + 30
    while any(
        check.has_older(tenant, Limit(t, c, days))
        for t, c in (("otel_logs", "Timestamp"), ("otel_metrics_sum", "TimeUnix"))
    ):
        assert time.monotonic() < deadline, "the purged rows are still there after 30 s"
        time.sleep(0.5)


def test_the_purge_removes_one_tenants_old_rows_and_is_idempotent(seeded: None) -> None:
    clickhouse = store()
    assert clickhouse.has_older(SHORT, Limit("otel_logs", "Timestamp", 14))

    outcome = purge.purge_tenant(clickhouse, SHORT, Retention(events_days=14, aggregates_days=14))
    assert outcome.error is None and outcome.purged == ["otel_logs", "otel_metrics_sum"]
    wait_for(clickhouse, SHORT, 14)
    for table in TABLES:
        assert ages(SHORT, table) == [1], table  # the old row is gone, the new one stays
        assert ages(LONG, table) == [1, 30], table  # another tenant's rows are untouched

    again = purge.purge_tenant(clickhouse, SHORT, Retention(events_days=14, aggregates_days=14))
    assert again.error is None and again.purged == []


def test_a_tenant_within_its_retention_is_left_alone(seeded: None) -> None:
    outcome = purge.purge_tenant(store(), LONG, Retention(events_days=90, aggregates_days=396))
    assert outcome.purged == [] and outcome.error is None
    assert ages(LONG, "otel_logs") == [1, 30]


# --- the rollups (#674) ----------------------------------------------------------------------------------


def seed_sessions(tenant: str, retention_days: int = 3650) -> None:
    """A session row per source of each rollup, one and thirty days old: a Tempa decision (both rollups, the
    events retention) and a cost counter (the session rollup, the aggregates retention). The materialized
    views fill the rollups as the rows are inserted."""
    resource = (
        f"map('tempa.tenant', '{tenant}', 'tempa.team', 'zz-team', "
        f"'tempa.retention_days', '{retention_days}')"
    )
    for days in (1, 30):
        attributes = f"map('session.id', 'zz-session-{days}', 'decision', 'deny', 'policy_ids', 'zz-policy')"
        run(
            "INSERT INTO otel_logs (Timestamp, ServiceName, EventName, ResourceAttributes, LogAttributes) "
            f"VALUES (now() - toIntervalDay({days}), 'tempa-cli', 'policy.decision', {resource}, "
            f"{attributes})"
        )
        run(
            "INSERT INTO otel_metrics_sum "
            "(TimeUnix, ResourceAttributes, MetricName, Value, Attributes, AggregationTemporality) "
            f"VALUES (now() - toIntervalDay({days}), {resource}, 'claude_code.cost.usage', 1, "
            f"map('session.id', 'zz-session-{days}'), 1)"
        )


def rollup_ages(tenant: str, table: str, kind: str) -> list[int]:
    text = run(
        f"SELECT DISTINCT dateDiff('day', day, today()) AS age FROM {table} "
        f"WHERE tenant = '{tenant}' AND retention_kind = '{kind}' ORDER BY age FORMAT TSV"
    )
    return [int(line) for line in text.split()]


ROLLUP_KINDS = (
    ("rollup_session_days", "events"),
    ("rollup_session_days", "aggregates"),
    ("rollup_decision_days", "events"),
)


@pytest.fixture
def sessions() -> Iterator[None]:
    clean()
    seed_sessions(SHORT)
    seed_sessions(LONG)
    yield
    clean()


def test_the_materialized_views_fill_the_rollups(sessions: None) -> None:
    for table, kind in ROLLUP_KINDS:
        assert rollup_ages(SHORT, table, kind) == [1, 30], (table, kind)


def test_the_purge_removes_a_tenants_old_rollup_rows(sessions: None) -> None:
    clickhouse = store()
    outcome = purge.purge_tenant(clickhouse, SHORT, Retention(events_days=14, aggregates_days=14))
    assert outcome.error is None
    assert outcome.purged == [
        "otel_logs",
        "otel_metrics_sum",
        "rollup_session_days.events",
        "rollup_session_days.aggregates",
        "rollup_decision_days.events",
    ]
    deadline = time.monotonic() + 30
    while any(
        clickhouse.has_older(SHORT, lim)
        for lim in clickhouse.retention_limits(Retention(events_days=14, aggregates_days=14))
    ):
        assert time.monotonic() < deadline, "the purged rows are still there after 30 s"
        time.sleep(0.5)
    for table, kind in ROLLUP_KINDS:
        assert rollup_ages(SHORT, table, kind) == [1], (table, kind)
        assert rollup_ages(LONG, table, kind) == [1, 30], (table, kind)  # another tenant's rows stay


def test_a_shorter_events_retention_leaves_the_aggregates_rollup_rows(sessions: None) -> None:
    outcome = purge.purge_tenant(store(), SHORT, Retention(events_days=14, aggregates_days=396))
    assert outcome.error is None
    assert "rollup_session_days.aggregates" not in outcome.purged
    assert "rollup_session_days.events" in outcome.purged


def test_tenant_deletion_deletes_the_rollup_rows(sessions: None) -> None:
    assert CLICKHOUSE_URL
    ClickHouseWriter(CLICKHOUSE_URL, ADMIN_USER, ADMIN_PASSWORD, "tempa").delete_tenant(SHORT)
    deadline = time.monotonic() + 90
    while any(rollup_ages(SHORT, table, kind) for table, kind in ROLLUP_KINDS):
        assert time.monotonic() < deadline, "the deleted tenant's rollup rows are still there after 90 s"
        time.sleep(0.5)
    assert rollup_ages(LONG, "rollup_session_days", "events") == [1, 30]


def test_rollup_rows_expire_with_the_retention_stamped_on_their_raw_rows() -> None:
    """TTL: a day's rollup row goes when its stamped retention has passed, as its raw rows do."""
    clean()
    try:
        seed_sessions(SHORT, retention_days=7)
        seed_sessions(LONG)
        for rollup in ROLLUPS:
            run(f"OPTIMIZE TABLE {rollup} FINAL")
        for table, kind in ROLLUP_KINDS:
            assert rollup_ages(SHORT, table, kind) == [1], (table, kind)
            assert rollup_ages(LONG, table, kind) == [1, 30], (table, kind)
    finally:
        clean()
