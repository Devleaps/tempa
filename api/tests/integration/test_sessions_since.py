"""The time-bounded session queries on real ClickHouse: `sessions_since` against `sessions`, the live board's
totals of a long session, the window KPIs and the delivered items' look-back.

Needs the compose telemetry stack, as test_otel_pipeline.py:

    docker compose up -d --wait clickhouse otel-collector && docker compose run --rm clickhouse-init
    TEMPA_CLICKHOUSE_URL=http://127.0.0.1:8123 uv run pytest -m integration tests/integration
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest

from tempa_api import kpis
from tempa_api.auth.principal import Principal
from tempa_api.config import Settings, get_settings
from tempa_api.main import create_app
from tempa_api.services import work_board
from tempa_api.telemetry_store.clickhouse.client import ch_datetime
from tests import telemetry_samples as s
from tests.integration.test_otel_pipeline import (
    CLICKHOUSE_URL,
    COLLECTOR_TOKEN,
    COLLECTOR_URL,
    EMAIL,
    PROTO,
    eventually,
    query,
    query_as_reader,
    store_of,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CLICKHOUSE_URL, reason="TEMPA_CLICKHOUSE_URL is not set"),
]

DAY = 86_400
NANOS = 1_000_000_000
NODE = f"zz-since-{uuid.uuid4().hex[:8]}"
SCOPE = [("devleaps", NODE)]
"""A node of its own, so the counts below are this module's sessions only."""


def logs_ago(request: ExportLogsServiceRequest, seconds: int) -> ExportLogsServiceRequest:
    for resource_logs in request.resource_logs:
        for scope_logs in resource_logs.scope_logs:
            for record in scope_logs.log_records:
                record.time_unix_nano -= seconds * NANOS
                record.observed_time_unix_nano -= seconds * NANOS
    return request


def metrics_ago(request: ExportMetricsServiceRequest, seconds: int) -> ExportMetricsServiceRequest:
    for resource_metrics in request.resource_metrics:
        for scope_metrics in resource_metrics.scope_metrics:
            for metric in scope_metrics.metrics:
                for point in metric.sum.data_points:
                    point.time_unix_nano -= seconds * NANOS
                    point.start_time_unix_nano -= seconds * NANOS
    return request


def turn(session: str, seconds_ago: int) -> list[Any]:
    """One Claude Code turn of a session, `seconds_ago`: a prompt, a decision, a model call and its counters
    (0.42 USD, 7300 tokens), and Tempa's policy decision."""
    return [
        logs_ago(s.claude_code_logs(session, EMAIL), seconds_ago),
        logs_ago(s.tempa_logs(session), seconds_ago),
        metrics_ago(s.claude_code_metrics(session, EMAIL), seconds_ago),
    ]


def path_for(message: Any) -> str:
    return "/v1/otlp/v1/logs" if isinstance(message, ExportLogsServiceRequest) else "/v1/otlp/v1/metrics"


@pytest.fixture(scope="module")
def sent() -> dict[str, str]:
    """Three sessions of one device: one 10 days old and active now (paused for more than a day), one 40 days
    old and active now (older than the board's look-back), and one that only started now. Plus two work items:
    one started 10 days ago and delivered now, one delivered 45 days ago and again now."""
    assert CLICKHOUSE_URL
    run = uuid.uuid4().hex[:12]
    ids = {
        "long": f"it-since-long-{run}",
        "older": f"it-since-older-{run}",
        "fresh": f"it-since-fresh-{run}",
        "work": f"it-since-work-{run}",
        "item": f"Devleaps/shop#{int(run[:6], 16)}",
        "again": f"Devleaps/tempa#{int(run[6:], 16)}",
    }
    settings = Settings(
        public_url=s.ISSUER,
        telemetry_token_secret=s.TOKEN_SECRET,
        telemetry_pseudonym_secret=s.PSEUDONYM_SECRET,
        otel_collector_url=COLLECTOR_URL,
        otel_collector_token=COLLECTOR_TOKEN,
    )
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)
    claims = s.claims(f"it-since-device-{run}").model_copy(
        update={"node": NODE, "node_path": f"devleaps.{NODE}", "team": NODE}
    )
    headers = {"Authorization": f"Bearer {s.token(claims)}"} | PROTO
    messages = [
        *turn(ids["long"], 10 * DAY),
        *turn(ids["long"], 60),
        *turn(ids["older"], 40 * DAY),
        *turn(ids["older"], 60),
        *turn(ids["fresh"], 60),
        s.work_logs(ids["work"], ids["item"], (10 * DAY, 5 * DAY, 30)),
        s.work_logs(ids["work"], ids["again"], (45 * DAY, 45 * DAY - 120, 45 * DAY - 60)),
        s.work_logs(ids["work"], ids["again"], (300, 120, 20)),
    ]
    for message in messages:
        response = client.post(path_for(message), content=message.SerializeToString(), headers=headers)
        assert response.status_code == 200, response.text

    def arrived() -> bool:
        sessions = [ids["long"], ids["older"], ids["fresh"]]
        logs = query(
            "SELECT count() AS n FROM otel_logs WHERE LogAttributes['session.id'] IN {s:Array(String)}",
            s=str(sessions + [ids["work"]]),
        )
        points = query(
            "SELECT count() AS n FROM otel_metrics_sum WHERE Attributes['session.id'] IN {s:Array(String)}",
            s=str(sessions),
        )
        return int(logs[0]["n"]) >= 5 * 5 + 9 and int(points[0]["n"]) >= 5 * 8

    eventually(arrived)
    return ids


def whole(session: str) -> dict[str, Any]:
    [row] = query_as_reader(
        "SELECT * FROM sessions WHERE session_id = {s:String}", SQL_tempa_tenant="devleaps", param_s=session
    )
    return row


def since(session: str, days: int) -> list[dict[str, Any]]:
    return query_as_reader(
        "SELECT * FROM sessions_since(since = now() - toIntervalDay({d:UInt32})) "
        "WHERE session_id = {s:String}",
        SQL_tempa_tenant="devleaps",
        param_s=session,
        param_d=str(days),
    )


def test_sessions_since_matches_sessions_inside_the_bound(sent: dict[str, str]) -> None:
    for session, days in ((sent["long"], 20), (sent["fresh"], 1), (sent["older"], 60)):
        assert since(session, days) == [whole(session)], session


def test_sessions_since_reads_only_the_rows_since_the_bound(sent: dict[str, str]) -> None:
    [older] = since(sent["older"], 20)
    assert int(older["prompts"]) == 1 and int(whole(sent["older"])["prompts"]) == 2
    assert float(older["cost_usd"]) == pytest.approx(0.42)
    assert older["started_at"] > whole(sent["older"])["started_at"]


def test_sessions_since_keeps_the_tenant_row_policy(sent: dict[str, str]) -> None:
    sql = "SELECT tenant, count() AS n FROM sessions_since(since = now() - toIntervalDay(60)) GROUP BY tenant"
    assert query_as_reader(sql) == []
    assert {r["tenant"] for r in query_as_reader(sql, SQL_tempa_tenant="acme")} <= {"acme"}
    assert {r["tenant"] for r in query_as_reader(sql, SQL_tempa_tenant="devleaps")} == {"devleaps"}


def board(now: datetime) -> work_board.Namer:
    principal = Principal(user_id=uuid.uuid4(), tenant_id="devleaps", email="lead@example.com")
    settings = Settings(public_url=s.ISSUER, telemetry_pseudonym_secret=s.PSEUDONYM_SECRET)
    return work_board.Namer(None, settings, principal, None, "", now)  # type: ignore[arg-type]


def test_the_live_board_shows_whole_sessions_within_its_look_back(sent: dict[str, str]) -> None:
    rows = work_board.now_rows(store_of("devleaps"), board(datetime.now(UTC)), SCOPE, own_only=False)
    live = {r["session"]: r for r in rows}
    assert {sent["long"], sent["older"], sent["fresh"]} <= set(live)
    for session in (sent["long"], sent["fresh"]):
        expected = whole(session)
        row = live[session]
        started = datetime.fromisoformat(expected["started_at"]).replace(tzinfo=UTC)
        assert row["started_at"] == started.isoformat()
        assert row["activity"] == {
            "prompts": int(expected["prompts"]),
            "tool_calls": int(expected["tool_results"]),
            "cost_usd": round(float(expected["cost_usd"]), 4),
        }
    assert live[sent["long"]]["activity"]["prompts"] == 2
    assert live[sent["long"]]["activity"]["cost_usd"] == pytest.approx(0.84)
    # Older than SESSION_HISTORY: the board adds up the last 30 days only.
    assert live[sent["older"]]["activity"]["prompts"] == 1


def test_a_window_kpi_counts_a_session_resumed_in_it(sent: dict[str, str]) -> None:
    """A session paused for more than a day before the window counts in the window it was resumed in, with
    what it did from a day before the window on. Before `sessions_since` only the fresh session counted here:
    the other two started (long) before the window."""
    now = datetime.now(UTC)
    start, end = now - timedelta(hours=1), now + timedelta(hours=1)
    assert whole(sent["long"])["started_at"] < ch_datetime(start - timedelta(days=9))
    rows = store_of("devleaps").active_use("devleaps", SCOPE, start, end, "claude-code")
    assert [(r["team"], int(r["sessions"]), int(r["active_developers"])) for r in rows] == [(NODE, 3, 1)]
    [used] = kpis.harness_use(store_of("devleaps"), "devleaps", SCOPE, start, end, "claude-code")
    assert (used["sessions"], used["prompts"], used["tokens"]) == (3, 3, 3 * 7300)
    assert used["cost_usd"] == pytest.approx(3 * 0.42)
    # The window before: nothing started there.
    earlier = store_of("devleaps").active_use(
        "devleaps", SCOPE, start - timedelta(days=2), start, "claude-code"
    )
    assert earlier == []


def test_delivered_looks_back_the_item_history(sent: dict[str, str]) -> None:
    now = datetime.now(UTC)
    start, end = now - timedelta(hours=1), now + timedelta(minutes=5)
    rows = work_board.delivered_rows(store_of("devleaps"), board(now), SCOPE, start, end, own_only=False)
    by_key = {r["item"]["key"]: r for r in rows}
    item = by_key[sent["item"].lower()]
    assert 10 * DAY - 120 <= item["seconds_to_deliver"] <= 10 * DAY + 120
    assert [st["step"] for st in item["steps"]] == ["develop", "deliver"]
    # First delivered 45 days ago, before the look-back: delivered again now, from its recent events on.
    again = by_key[sent["again"].lower()]
    assert again["seconds_to_deliver"] <= 600
