"""The Postgres telemetry store (TEMPA-329) on a real Postgres: what ingest writes, every question it answers,
tenant isolation, retention and deletion. Parity with the ClickHouse store: tests/integration."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.protobuf.message import Message
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, ArrayValue, KeyValue, KeyValueList
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from tempa_api import kpis
from tempa_api.auth.principal import Principal
from tempa_api.config import Settings
from tempa_api.services import telemetry_retention, usage, work_board
from tempa_api.telemetry.forwarder import ForwardError, get_forwarder
from tempa_api.telemetry.token import Retention
from tempa_api.telemetry_store import Limit, StoreUnavailable
from tempa_api.telemetry_store.postgres import PostgresStore, otlp
from tempa_api.telemetry_store.postgres import store as pg
from tests import telemetry_samples as s
from tests import telemetry_store_fixture as fx

A, B = "zz-pg-acme", "zz-pg-globex"


@pytest.fixture
def clean(admin_engine: Engine) -> Iterator[None]:
    def wipe() -> None:
        with admin_engine.begin() as conn:
            for table in pg.TABLES:
                conn.execute(text(f"DELETE FROM {table} WHERE tenant_id LIKE 'zz-pg-%'"))

    wipe()
    yield
    wipe()


@pytest.fixture
def store(app_engine: Engine, clean: None) -> PostgresStore:
    return PostgresStore(app_engine)


@pytest.fixture
def data(store: PostgresStore) -> fx.DataSet:
    dataset = fx.DataSet(run=uuid.uuid4().hex[:8], tenant=A, other=B)
    for tenant, export in fx.load(dataset):
        store.write(tenant, export)
    return dataset


# --- OTLP as rows (pure) ------------------------------------------------------------------------------------


def test_attributes_are_text_as_the_collector_writes_them() -> None:
    def text_of(value: AnyValue) -> str:
        return otlp.attribute_text(value)

    assert text_of(AnyValue(string_value="x")) == "x"
    assert text_of(AnyValue(int_value=12)) == "12"
    assert text_of(AnyValue(double_value=0.42)) == "0.42"
    assert text_of(AnyValue(double_value=3.0)) == "3"
    assert text_of(AnyValue(double_value=1e-7)) == "0.0000001"
    assert text_of(AnyValue(bool_value=True)) == "true"
    listed = AnyValue(array_value=ArrayValue(values=[AnyValue(string_value="a"), AnyValue(int_value=1)]))
    assert text_of(listed) == '["a",1]'
    mapped = AnyValue(kvlist_value=KeyValueList(values=[KeyValue(key="k", value=AnyValue(bool_value=False))]))
    assert text_of(mapped) == '{"k":false}'


def test_policy_ids_from_a_list_or_commas() -> None:
    assert otlp.policy_ids('["a","b"]') == ["a", "b"]
    assert otlp.policy_ids("a,,b") == ["a", "b"]
    assert otlp.policy_ids("") == [] and otlp.policy_ids("[broken") == []


def test_log_rows_name_the_event_session_and_harness_as_the_events_view() -> None:
    logs = fx.processed(A, s.claude_code_logs("sess-1", fx.EMAIL))
    rows = otlp.log_rows(logs)
    assert [r["event"] for r in rows] == [
        "claude_code.user_prompt",
        "claude_code.tool_decision",
        "claude_code.api_request",
    ]
    assert {r["session_id"] for r in rows} == {"sess-1"} and {r["harness"] for r in rows} == {"claude-code"}
    assert [r["activity"] for r in rows] == ["prompt", "", "api_request"]
    first = rows[0]
    assert first["tenant_id"] == A and first["team"] == "team-platform" and first["work_board"] == "named"
    assert "prompt" not in first["attributes"]  # scrubbed by ingest before it got here
    assert first["user_hash"] == fx.DataSet("r", A, B).user(A)
    codex = otlp.log_rows(fx.processed(A, s.codex_logs("cx")))
    assert {r["session_id"] for r in codex} == {"cx"}
    assert [r["amount"] for r in codex if r["event"] == "codex.sse_event"] == [260.0]


def test_a_resource_without_a_tenant_is_not_stored() -> None:
    logs = s.claude_code_logs("sess-1", fx.EMAIL)
    del logs.resource_logs[0].resource.attributes[:]
    assert otlp.log_rows(logs) == []


def test_span_and_metric_rows() -> None:
    spans = otlp.span_rows(fx.processed(A, s.copilot_traces("conv-1", fx.EMAIL)))
    turn = next(r for r in spans if r["operation"] == "invoke_agent")
    assert (turn["conversation_id"], turn["amount"], turn["nano_aiu"]) == ("conv-1", 660.0, 2_500_000_000)
    assert turn["harness"] == "copilot" and turn["duration_ms"] == 2000.0
    metrics = otlp.metric_rows(fx.processed(A, s.claude_code_metrics("sess-1", fx.EMAIL)))
    assert len(metrics) == 8 and all(r["kind"] == "sum" and r["is_delta"] for r in metrics)
    assert sum(r["value"] for r in metrics if r["metric"] == "claude_code.token.usage") == 7300


def test_a_batch_adds_its_sessions_up_per_day_by_the_rollups_rules() -> None:
    logs = otlp.log_rows(fx.processed(A, s.claude_code_logs("sess-1", fx.EMAIL)))
    metrics = otlp.metric_rows(fx.processed(A, s.claude_code_metrics("sess-1", fx.EMAIL)))
    [events] = otlp.session_days("telemetry_logs", logs)
    assert (events["retention_kind"], events["prompts"], events["seen_harness"]) == (
        "events",
        1,
        "claude-code",
    )
    assert events["ts"].hour == 0 and events["first_at"].microsecond == 0
    [aggregates] = otlp.session_days("telemetry_metrics", metrics)
    assert aggregates["retention_kind"] == "aggregates" and aggregates["counted_tokens"] == 7300
    assert aggregates["cost_usd"] == pytest.approx(0.42) and aggregates["token_points"] == 0
    turns = otlp.span_rows(fx.processed(A, s.copilot_traces("conv-1", fx.EMAIL)))
    [turn] = otlp.session_days("telemetry_spans", turns)
    assert (turn["session_id"], turn["agent_turn_tokens"]) == ("conv-1", 660.0)
    assert otlp.session_days("telemetry_logs", otlp.log_rows(fx.processed(A, s.drift_logs("")))) == []
    decided = otlp.decision_days(otlp.log_rows(fx.processed(A, s.tempa_logs("sess-1", harness="codex"))))
    assert [(d["policy_id"], d["outcome"], d["decisions"], d["decision_events"]) for d in decided] == [
        ("no-force-push", "deny", 1, 1),
        ("no-secrets", "deny", 1, 0),
    ]
    assert {d["harness"] for d in decided} == {"codex"}


def test_partition_days_go_in_ranges_of_at_most_32() -> None:
    first = datetime(2026, 1, 1, tzinfo=UTC).date()
    days = [first + timedelta(days=n) for n in (*range(40), 50)]
    assert pg._ranges(days) == [
        (first, first + timedelta(days=31)),
        (first + timedelta(days=32), first + timedelta(days=39)),
        (first + timedelta(days=50), first + timedelta(days=50)),
    ]


# --- the questions ------------------------------------------------------------------------------------------


def test_the_kpis(store: PostgresStore, data: fx.DataSet) -> None:
    start, end = fx.period()
    [active] = store.active_use(A, fx.SCOPE, start, end)
    assert (active["team"], active["active_developers"], active["sessions"]) == ("team-platform", 1, 3)
    monday = (datetime.now(UTC) - timedelta(days=datetime.now(UTC).weekday())).date().isoformat()
    assert active["week"] in (monday, (start - timedelta(days=start.weekday())).date().isoformat())
    decisions = {
        (r["policy_id"], r["decision"]): r["decisions"]
        for r in store.policy_decisions(A, fx.SCOPE, start, end)
    }
    assert decisions == {
        ("egress", "ask"): 1,
        ("github", "ask"): 1,
        ("network", "ask"): 1,
        ("no-force-push", "deny"): 1,
        ("no-secrets", "deny"): 1,
    }
    used = {r["harness"]: r for r in store.harness_use(A, fx.SCOPE, start, end)}
    claude = used["claude-code"]
    assert (claude["sessions"], claude["prompts"], claude["tokens"], claude["policy_denials"]) == (
        1,
        1,
        7300.0,
        1,
    )
    assert claude["cost_usd"] == pytest.approx(0.42)
    assert (claude["decisions_deny"], claude["decisions_ask"], claude["decisions_allow"]) == (1, 2, 0)
    assert used["codex"]["tokens"] == 260.0
    copilot = used["copilot"]
    assert (copilot["agent_turns"], copilot["nano_aiu"], copilot["tokens"]) == (1, 2_500_000_000, 660.0)
    assert store.active_use(A, fx.OUTSIDE, start, end) == []
    assert store.active_use(A, fx.SCOPE, start, end, harness="codex")[0]["sessions"] == 1
    assert store.active_developers(A, start, end) == [{"team": "team-platform", "active_developers": 1}]
    # Through the KPI service as the routes call it.
    [row] = kpis.active_use(store, {"team-platform": 2}, A, fx.SCOPE, start, end)
    assert row["active_rate"] == 0.5


def test_the_work_board(store: PostgresStore, data: fx.DataSet) -> None:
    now = datetime.now(UTC)
    start, end = fx.period(now)
    live = {
        r["session_id"]: r for r in store.work_now(A, fx.SCOPE, now - timedelta(minutes=10), start, start)
    }
    claude = live[data.claude]
    assert claude["key"] == data.key and claude["step"] == "deliver" and claude["work_board"] == "named"
    assert len(claude["started_at"]) == 19 and len(claude["item_at"]) == 29 and claude["cleared"] is False
    assert live[data.codex]["key"] == "" and live[data.codex]["item_at"] == ""
    assert set(store.live_sessions(A, fx.SCOPE, now - timedelta(minutes=10))) == {
        data.claude,
        data.codex,
        data.copilot,
    }
    [item] = store.work_items(A, fx.SCOPE, start, end, start - timedelta(days=30))
    assert (item["key"], item["latest_step"], item["item_tracker"]) == (data.key, "deliver", "github")
    assert item["session_ids"] == [data.claude] and item["people"] == [
        (data.user(A), "named", "team-platform")
    ]
    [delivered] = store.work_delivered(A, fx.SCOPE, start, end, start - timedelta(days=30))
    assert [step for _, step, _ in delivered["steps"]] == ["develop", "deliver"]
    assert delivered["delivered_at"] == delivered["steps"][-1][0]
    [totals] = store.session_totals(A, [data.claude], start - timedelta(days=30))
    assert (totals["tokens"], totals["harness"]) == (7300.0, "claude-code")
    assert totals["cost_usd"] == pytest.approx(0.42)
    changes = store.item_changes(A, fx.SCOPE, data.key, start)
    assert [(c["session_id"], c["item_key"], c["cleared"]) for c in changes] == [
        (data.claude, data.key, False)
    ]
    events = store.item_events(A, fx.SCOPE, [data.claude], start)
    assert [e["event"] for e in events][:1] and {e["session_id"] for e in events} == {data.claude}
    assert store.policy_sessions(A, fx.SCOPE, start, end, "no-secrets") == [data.claude]
    assert store.policy_sessions(A, fx.SCOPE, start, end, "(none)") == []


def test_the_work_board_service_reads_the_store(
    store: PostgresStore, data: fx.DataSet, settings: Settings
) -> None:
    now = datetime.now(UTC)
    start, end = fx.period(now)
    principal = Principal(user_id=uuid.uuid4(), tenant_id=A, email="lead@example.com")
    namer = work_board.Namer(None, settings, principal, None, "", now)  # type: ignore[arg-type]
    cards = work_board.item_rows(store, namer, fx.SCOPE, start, end, own_only=False)
    assert [c["item"]["key"] for c in cards] == [data.key] and cards[0]["column"] == "deliver"
    assert cards[0]["cost_usd"] == pytest.approx(0.42)
    log = work_board.item_log(store, namer, fx.SCOPE, data.key, own_only=False)
    assert log is not None and log["delivered_at"] is not None


def test_guardrails(store: PostgresStore, data: fx.DataSet) -> None:
    now = datetime.now(UTC)
    start, end = fx.period(now)
    rows = {
        r["command_shape"]: r for r in store.asks(A, fx.SCOPE, start - (end - start), start, end, None, 50)
    }
    gh = rows["gh api"]
    assert (gh["policies"], gh["asks"], gh["approved"], gh["developers"]) == (["github"], 1, 1, 1)
    curl = rows["curl"]
    assert curl["policies"] == ["egress", "network"] and curl["pending"] == 1 and curl["approved"] == 0
    mine = store.own_decisions(A, data.user(A), start, end, 200)
    assert [d["decision"] for d in mine].count("ask") == 2 and [d["decision"] for d in mine].count(
        "deny"
    ) == 1
    deny = next(d for d in mine if d["decision"] == "deny")
    assert (
        deny["policy_ids"] == ["no-force-push", "no-secrets"] and deny["reason"] == "use --force-with-lease"
    )
    assert len(deny["at"]) == 26
    assert store.own_decisions(A, "someone-else", start, end, 200) == []


def test_usage_metering(store: PostgresStore, data: fx.DataSet) -> None:
    today = datetime.now(UTC).date()
    days = store.records_by_day(A, today - timedelta(days=1), today)
    assert sum(d["records"] for d in days) == 3 + 8 + 2 + 1 + 1 + 1 + 3 + 3 + 3
    assert {p for d in days for p in d["people"]} == {data.user(A)}
    assert usage.telemetry_by_day(store, A, today, today)[today].people == frozenset({data.user(A)})


# --- tenants, retention and deletion ------------------------------------------------------------------------


def test_a_store_answers_with_the_asked_tenants_rows_only(store: PostgresStore, data: fx.DataSet) -> None:
    start, end = fx.period()
    other = store.policy_decisions(B, fx.SCOPE, start, end)
    assert {(r["policy_id"], r["decisions"]) for r in other} == {("no-force-push", 1), ("no-secrets", 1)}
    assert [r["key"] for r in store.work_items(B, fx.SCOPE, start, end, start)] == [data.key]
    assert store.own_decisions(B, data.user(A), start, end, 10) == []


def test_row_level_security_holds_the_tables(app_engine: Engine, data: fx.DataSet) -> None:
    """Bound to one tenant, the app role sees no other tenant's rows and cannot write one."""
    with app_engine.connect() as conn, conn.begin():
        conn.execute(text("SELECT set_config('tempa.tenant_id', :t, true)"), {"t": B})
        tenants = set(conn.scalars(text("SELECT DISTINCT tenant_id FROM telemetry_logs")))
        assert tenants == {B}
    with app_engine.connect() as conn, conn.begin():
        assert conn.scalar(text("SELECT count(*) FROM telemetry_logs")) == 0  # no tenant bound: nothing
    with pytest.raises(DBAPIError, match="row-level security"), app_engine.connect() as conn, conn.begin():
        conn.execute(text("SELECT set_config('tempa.tenant_id', :t, true)"), {"t": B})
        conn.execute(
            text("INSERT INTO telemetry_logs (tenant_id, ts, retention_days) VALUES (:t, now(), 90)"),
            {"t": A},
        )


def test_the_partitions_are_out_of_the_app_roles_reach(app_engine: Engine, data: fx.DataSet) -> None:
    part = f"telemetry_partitions.telemetry_logs_p{datetime.now(UTC):%Y%m%d}"
    with pytest.raises(DBAPIError, match="permission denied"), app_engine.connect() as conn:
        conn.execute(text(f"SELECT count(*) FROM {part}"))


def test_the_purge_deletes_a_tenants_rows_beyond_its_retention(
    store: PostgresStore, data: fx.DataSet
) -> None:
    later = PostgresStore(store.engine, clock=lambda: datetime.now(UTC) + timedelta(days=20))
    outcome = telemetry_retention.purge_tenant(later, A, Retention(events_days=14, aggregates_days=30))
    assert outcome.error is None
    assert outcome.purged == [
        "telemetry_logs",
        "telemetry_spans",
        "telemetry_session_days.events",
        "telemetry_decision_days",
    ]
    start, end = fx.period()
    assert store.policy_decisions(A, fx.SCOPE, start, end) == []
    assert store.records_by_day(A, start.date(), end.date())  # the metric points stay (30 days)
    assert store.policy_decisions(B, fx.SCOPE, start, end)  # another tenant's rows stay
    again = telemetry_retention.purge_tenant(later, A, Retention(events_days=14, aggregates_days=30))
    assert again.purged == []


def test_expire_drops_a_day_whose_rows_are_all_past_their_retention(
    store: PostgresStore, admin_engine: Engine, clean: None
) -> None:
    old = datetime.now(UTC) - timedelta(days=40)
    logs = fx.processed(A, s.tempa_logs("old-session"))
    for record in logs.resource_logs[0].scope_logs[0].log_records:
        record.time_unix_nano = record.observed_time_unix_nano = int(old.timestamp()) * 1_000_000_000
    store.write(A, logs)
    part = f"telemetry_logs_p{old:%Y%m%d}"

    def exists() -> bool:
        with admin_engine.connect() as conn:
            return conn.scalar(
                text("SELECT to_regclass(:p) IS NOT NULL"), {"p": f"telemetry_partitions.{part}"}
            )

    assert exists()
    store.expire()  # the day's empty span and metric partitions go
    assert exists()  # 90 days stamped on its rows: kept
    later = PostgresStore(store.engine, clock=lambda: datetime.now(UTC) + timedelta(days=60))
    assert later.expire() >= 1
    assert not exists()
    # The day comes back when telemetry for it arrives again.
    store.write(A, logs)
    assert exists()


def test_deleting_a_tenant_deletes_its_telemetry_only(store: PostgresStore, data: fx.DataSet) -> None:
    store.delete_tenant(A)
    start, end = fx.period()
    assert store.records_by_day(A, start.date(), end.date()) == []
    assert store.records_by_day(B, start.date(), end.date())


def test_a_failing_database_is_store_unavailable(clean: None) -> None:

    down = PostgresStore(create_engine("postgresql+psycopg://nobody:x@127.0.0.1:9/none"))
    with pytest.raises(StoreUnavailable):
        down.live_sessions(A, fx.SCOPE, datetime.now(UTC))
    assert down.probe()["reachable"] is False
    assert down.retention_limits(Retention()) == [
        Limit("telemetry_logs", "ts", 90),
        Limit("telemetry_spans", "ts", 90),
        Limit("telemetry_metrics", "ts", 396),
        Limit("telemetry_session_days", "ts", 90, "events"),
        Limit("telemetry_session_days", "ts", 396, "aggregates"),
        Limit("telemetry_decision_days", "ts", 90),
    ]


# --- ingest ------------------------------------------------------------------------------------------------


class Collector:
    def __init__(self, fail: bool = False) -> None:
        self.paths: list[str] = []
        self.fail = fail

    async def forward(self, path: str, payload: bytes) -> int:
        if self.fail:
            raise ForwardError("down")
        self.paths.append(path)
        return 200


@pytest.fixture
def postgres_ingest(settings: Settings, app: FastAPI, clean: None) -> Iterator[Collector]:
    settings.telemetry_store = "postgres"
    settings.telemetry_token_secret = SecretStr(s.TOKEN_SECRET)
    settings.telemetry_pseudonym_secret = SecretStr(s.PSEUDONYM_SECRET)
    settings.public_url = s.ISSUER
    collector = Collector()
    app.dependency_overrides[get_forwarder] = lambda: collector
    yield collector


def post(client: TestClient, export: Message, path: str = "logs") -> Any:
    return client.post(
        f"/v1/otlp/v1/{path}",
        content=export.SerializeToString(),
        headers={
            "Authorization": f"Bearer {s.token(s.claims(tenant='devleaps'))}",
            "Content-Type": "application/x-protobuf",
        },
    )


def test_ingest_writes_the_postgres_store_and_forwards(
    client: TestClient, postgres_ingest: Collector, app_engine: Engine, admin_engine: Engine
) -> None:
    try:
        response = post(client, s.tempa_logs("pg-ingest", harness="claude-code"))
        assert response.status_code == 200, response.text
        assert postgres_ingest.paths == ["/v1/logs"]
        store = PostgresStore(app_engine)
        start, end = fx.period()
        rows = store.policy_decisions("devleaps", [("devleaps",)], start, end)
        assert {r["policy_id"] for r in rows} == {"no-force-push", "no-secrets"}
        assert post(client, s.copilot_traces("pg-conv", fx.EMAIL), "traces").status_code == 200
        assert post(client, s.claude_code_metrics("pg-ingest", fx.EMAIL), "metrics").status_code == 200
        assert store.records_by_day("devleaps", start.date(), end.date())[0]["records"] == 2 + 3 + 8
    finally:
        with admin_engine.begin() as conn:
            for table in pg.TABLES:
                conn.execute(text(f"DELETE FROM {table} WHERE tenant_id = 'devleaps'"))


def test_ingest_keeps_a_stored_batch_when_the_collector_fails(
    client: TestClient, postgres_ingest: Collector, settings: Settings, admin_engine: Engine
) -> None:
    postgres_ingest.fail = True
    try:
        assert post(client, s.tempa_logs("pg-down")).status_code == 200  # stored; not sent again
        settings.otel_collector_url = ""
        assert post(client, s.tempa_logs("pg-no-collector")).status_code == 200
        with admin_engine.connect() as conn:
            stored = conn.scalar(text("SELECT count(*) FROM telemetry_logs WHERE tenant_id = 'devleaps'"))
        assert stored == 4
    finally:
        with admin_engine.begin() as conn:
            for table in pg.TABLES:
                conn.execute(text(f"DELETE FROM {table} WHERE tenant_id = 'devleaps'"))


def test_a_log_export_of_another_shape_is_refused_by_the_writer(store: PostgresStore) -> None:
    with pytest.raises(TypeError):
        store.write(A, AnyValue())
    assert store.write(A, ExportLogsServiceRequest()) == 0
