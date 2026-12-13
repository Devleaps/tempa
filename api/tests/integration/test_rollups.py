"""The rollups (#674) on real ClickHouse: what the materialized views write at ingest gives the same answers
as the views over the raw rows, for the KPIs, the work board and any window, and the backfill rebuilds them.

Needs the compose telemetry stack, as test_otel_pipeline.py:

    docker compose up -d --wait clickhouse otel-collector && docker compose run --rm clickhouse-init
    TEMPA_CLICKHOUSE_URL=http://127.0.0.1:8123 uv run pytest -m integration tests/integration
"""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path as FsPath
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from tempa_api.config import Settings, get_settings
from tempa_api.main import create_app
from tempa_api.services import work_board
from tempa_api.telemetry_store.clickhouse.client import ch_array, ch_datetime
from tempa_api.telemetry_store.clickhouse.store import sql
from tests import telemetry_samples as s
from tests.integration.test_otel_pipeline import (
    CLICKHOUSE_PASSWORD,
    CLICKHOUSE_URL,
    CLICKHOUSE_USER,
    COLLECTOR_TOKEN,
    COLLECTOR_URL,
    EMAIL,
    PROTO,
    eventually,
    query,
    query_as_reader,
    reader,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CLICKHOUSE_URL, reason="TEMPA_CLICKHOUSE_URL is not set"),
]

DAY = 86_400
HOUR = 3_600
NANOS = 1_000_000_000
NODE = f"zz-rollup-{uuid.uuid4().hex[:8]}"
SCOPE = [("devleaps", NODE)]
BACKFILL = FsPath(__file__).parents[3] / "deploy" / "clickhouse" / "backfill-rollups.sql"

Message = ExportLogsServiceRequest | ExportMetricsServiceRequest | ExportTraceServiceRequest

# The KPI SQL before the rollups (main before #674): the reference answers.
VIEW_POLICY_DECISIONS = """
SELECT team, policy_id, decision, count() AS decisions
FROM tool_decisions
ARRAY JOIN if(empty(policy_ids), ['(none)'], policy_ids) AS policy_id
WHERE tenant = {tenant:String}
  AND origin = 'tempa'
  AND team != ''
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
  AND ts >= {from:DateTime}
  AND ts < {to:DateTime}
  AND ({harness:String} = '' OR harness = {harness:String})
GROUP BY team, policy_id, decision
ORDER BY team, policy_id, decision
"""
VIEW_HARNESS_USE = """
SELECT
    team,
    harness,
    uniqExactIf(user_hash, source = 'session') AS active_developers,
    countIf(source = 'session') AS sessions,
    sum(prompts) AS prompts,
    sum(tokens) AS tokens,
    sum(cost_usd) AS cost_usd,
    sum(policy_denials) AS policy_denials,
    countIf(source = 'decision' AND outcome = 'allow') AS decisions_allow,
    countIf(source = 'decision' AND outcome = 'ask') AS decisions_ask,
    countIf(source = 'decision' AND outcome = 'deny') AS decisions_deny,
    countIf(source = 'agent_turn') AS agent_turns,
    sum(nano_aiu) AS nano_aiu
FROM
(
    SELECT 'session' AS source, tenant, node_path, team, harness, toDateTime(started_at) AS at, user_hash,
        prompts, tokens, cost_usd, policy_denials, '' AS outcome, toUInt64(0) AS nano_aiu
    FROM sessions_since(since = {from:DateTime} - INTERVAL 1 DAY)
    UNION ALL
    SELECT 'decision' AS source, tenant, node_path, team, harness, toDateTime(ts) AS at, '' AS user_hash,
        toUInt64(0) AS prompts, toFloat64(0) AS tokens, toFloat64(0) AS cost_usd,
        toUInt64(0) AS policy_denials, outcome, toUInt64(0) AS nano_aiu
    FROM tool_decisions
    WHERE origin = 'tempa'
    UNION ALL
    SELECT 'agent_turn' AS source, tenant, node_path, team, harness, toDateTime(ts) AS at, '' AS user_hash,
        toUInt64(0) AS prompts, toFloat64(0) AS tokens, toFloat64(0) AS cost_usd,
        toUInt64(0) AS policy_denials, '' AS outcome, nano_aiu
    FROM genai_spans
    WHERE operation = 'invoke_agent'
)
WHERE tenant = {tenant:String}
  AND team != ''
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
  AND at >= {from:DateTime}
  AND at < {to:DateTime}
  AND ({harness:String} = '' OR harness = {harness:String})
GROUP BY team, harness
ORDER BY team, harness
"""


def on_raw_views(sql: str) -> str:
    """The same query on the raw `sessions_since`: the rollup view has its signature and columns."""
    assert "sessions_rollup_since(" in sql
    return sql.replace("sessions_rollup_since(", "sessions_since(")


def shifted(message: Message, seconds: int) -> Message:
    """Every record, point and span of an OTLP message `seconds` earlier."""
    delta = seconds * NANOS
    if isinstance(message, ExportLogsServiceRequest):
        for rl in message.resource_logs:
            for sl in rl.scope_logs:
                for record in sl.log_records:
                    record.time_unix_nano -= delta
                    record.observed_time_unix_nano -= delta
    elif isinstance(message, ExportMetricsServiceRequest):
        for rm in message.resource_metrics:
            for sm in rm.scope_metrics:
                for metric in sm.metrics:
                    for number in metric.sum.data_points:
                        number.time_unix_nano -= delta
                        number.start_time_unix_nano -= delta
                    for histogram in metric.histogram.data_points:
                        histogram.time_unix_nano -= delta
                        histogram.start_time_unix_nano -= delta
    else:
        for rs in message.resource_spans:
            for ss in rs.scope_spans:
                for span in ss.spans:
                    span.start_time_unix_nano -= delta
                    span.end_time_unix_nano -= delta
    return message


def path_for(message: Message) -> str:
    if isinstance(message, ExportLogsServiceRequest):
        return "/v1/otlp/v1/logs"
    if isinstance(message, ExportMetricsServiceRequest):
        return "/v1/otlp/v1/metrics"
    return "/v1/otlp/v1/traces"


def turn(session: str, seconds_ago: int) -> list[Message]:
    """A Claude Code turn (a prompt, a model call, counters with cost and tokens) and Tempa's deny."""
    return [
        shifted(s.claude_code_logs(session, EMAIL), seconds_ago),
        shifted(s.tempa_logs(session), seconds_ago),
        shifted(s.claude_code_metrics(session, EMAIL), seconds_ago),
    ]


@pytest.fixture(scope="module")
def sent() -> dict[str, str]:
    """Sessions spread over the last 40 days and over the hours of a day, in four harnesses: a Claude Code
    session resumed after ten days, one after forty, one on two days, one fresh; an Antigravity session (Tempa
    allowed it with no policy); Codex (tokens from its log events); Copilot with its token histogram and its
    agent turns (the histogram counts), and Copilot with agent turns only (the turns count)."""
    assert CLICKHOUSE_URL
    run = uuid.uuid4().hex[:12]
    ids = {
        k: f"it-rollup-{k}-{run}"
        for k in ("long", "older", "two_days", "fresh", "agy", "codex", "hist", "spans")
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
    claims = s.claims(f"it-rollup-device-{run}").model_copy(
        update={"node": NODE, "node_path": f"devleaps.{NODE}", "team": NODE}
    )
    headers = {"Authorization": f"Bearer {s.token(claims)}"} | PROTO
    messages: list[Message] = [
        *turn(ids["long"], 10 * DAY),
        *turn(ids["long"], 60),
        *turn(ids["older"], 40 * DAY),
        *turn(ids["older"], 60),
        *turn(ids["two_days"], 3 * DAY + 5 * HOUR),
        *turn(ids["two_days"], 2 * DAY + 7 * HOUR),
        *turn(ids["fresh"], 60),
        shifted(s.antigravity_logs(ids["agy"]), 2 * DAY + 3 * HOUR),
        shifted(s.codex_logs(ids["codex"]), 6 * DAY),
        shifted(s.copilot_histogram_metrics(ids["hist"]), DAY + 2 * HOUR),
        shifted(s.copilot_traces(ids["hist"], EMAIL), DAY + 2 * HOUR),
        shifted(s.copilot_traces(ids["spans"], EMAIL), 4 * DAY + 11 * HOUR),
    ]
    for message in messages:
        response = client.post(path_for(message), content=message.SerializeToString(), headers=headers)
        assert response.status_code == 200, response.text

    def rows_of_node(table: str) -> int:
        found = query(
            f"SELECT count() AS n FROM {table} WHERE ResourceAttributes['tempa.node'] = {{n:String}}", n=NODE
        )
        return int(found[0]["n"])

    def arrived() -> bool:
        return (
            rows_of_node("otel_logs") >= 7 * 5 + 8 + 3
            and rows_of_node("otel_metrics_sum") >= 7 * 8
            and rows_of_node("otel_metrics_histogram") >= 2
            and rows_of_node("otel_traces") >= 6
        )

    eventually(arrived)
    return ids


def normal(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows in a fixed order with floats rounded: a sum over the rollup adds the numbers in another order."""
    return sorted(
        ({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()} for row in rows),
        key=lambda r: [str(v) for v in r.values()],
    )


def sessions_from(view: str, since: datetime) -> list[dict[str, Any]]:
    return normal(
        query_as_reader(
            f"SELECT * FROM {view}(since = {{since:DateTime}}) WHERE node = {{node:String}}",
            SQL_tempa_tenant="devleaps",
            param_since=ch_datetime(since),
            param_node=NODE,
        )
    )


def midnight(at: datetime) -> datetime:
    return at.replace(hour=0, minute=0, second=0, microsecond=0)


def bounds(now: datetime) -> list[datetime]:
    """Look-backs at midnights and inside days, before, between and after the fixture's rows."""
    found = [
        now - timedelta(days=days, hours=hours) for days in (0, 1, 2, 3, 4, 6, 10, 41) for hours in (0, 4, 13)
    ]
    found += [midnight(now) - timedelta(days=days) for days in (0, 1, 2, 3, 5, 11, 45)]
    return found


def test_the_rollup_view_has_the_rows_of_sessions_since(sent: dict[str, str]) -> None:
    now = datetime.now(UTC)
    whole = sessions_from("sessions_since", now - timedelta(days=60))
    assert {r["session_id"] for r in whole} == set(sent.values())
    for since in bounds(now):
        assert sessions_from("sessions_rollup_since", since) == sessions_from("sessions_since", since), since


def test_the_token_rules_hold_in_the_rollup(sent: dict[str, str]) -> None:
    """Copilot's agent turns count only when the session has no token histogram (TEMPA-199)."""
    rows = {
        r["session_id"]: r
        for r in sessions_from("sessions_rollup_since", datetime.now(UTC) - timedelta(days=60))
    }
    assert rows[sent["hist"]]["tokens"] == 370
    assert rows[sent["spans"]]["tokens"] == 660
    assert rows[sent["long"]]["tokens"] == 2 * 7300 and int(rows[sent["long"]]["prompts"]) == 2
    assert rows[sent["hist"]]["harness"] == "copilot" and rows[sent["agy"]]["harness"] == "antigravity"


def kpi_params(start: datetime, end: datetime, harness: str = "") -> dict[str, str]:
    return {
        "tenant": "devleaps",
        "paths": ch_array([".".join(p) for p in SCOPE]),
        "from": ch_datetime(start),
        "to": ch_datetime(end),
        "harness": harness,
    }


def windows(now: datetime) -> list[tuple[datetime, datetime]]:
    """Periods as the dashboard asks for them (whole days, or up to now) and odd ones (inside one day)."""
    today = midnight(now)
    return [
        (now - timedelta(days=7), now),
        (now - timedelta(days=30), now),
        (now - timedelta(days=45), now + timedelta(hours=1)),
        (today - timedelta(days=7), today + timedelta(days=1)),
        (today - timedelta(days=30), today + timedelta(days=1)),
        (today - timedelta(days=3), today - timedelta(days=2)),
        (now - timedelta(days=3, hours=6), now - timedelta(days=2, hours=1)),
        (now - timedelta(days=2, hours=8), now - timedelta(days=2, hours=1)),
        (today - timedelta(days=2), now - timedelta(days=2, hours=1)),
    ]


@pytest.mark.parametrize("harness", ["", "claude-code", "copilot", "antigravity"])
def test_the_window_kpis_answer_as_the_views_did(sent: dict[str, str], harness: str) -> None:
    client = reader("devleaps")

    for start, end in windows(datetime.now(UTC)):
        params = kpi_params(start, end, harness)
        for new, old in (
            (sql("active_use"), on_raw_views(sql("active_use"))),
            (sql("harness_use"), VIEW_HARNESS_USE),
            (sql("policy_decisions"), VIEW_POLICY_DECISIONS),
        ):
            assert normal(client.query(new, params)) == normal(client.query(old, params)), (
                start,
                end,
                new[:30],
            )
    # Not vacuous: the 30-day window holds every harness's sessions and Tempa's decisions.
    month = kpi_params(datetime.now(UTC) - timedelta(days=30), datetime.now(UTC))
    used = {r["harness"]: r for r in client.query(sql("harness_use"), month)}
    assert {"claude-code", "copilot", "antigravity", "codex"} <= set(used)
    # The sample's hook decisions name no harness (an older CLI): 'unknown'; Antigravity's hook names it.
    assert int(used["unknown"]["decisions_deny"]) > 0 and int(used["antigravity"]["decisions_allow"]) > 0
    policies = {r["policy_id"] for r in client.query(sql("policy_decisions"), month)}
    assert {"no-force-push", "no-secrets", "(none)"} <= policies


def test_the_decisions_between_count_one_decision_once(sent: dict[str, str]) -> None:
    now = datetime.now(UTC)
    rows = query_as_reader(
        "SELECT sum(decisions) AS per_policy, sum(decision_events) AS each_once "
        "FROM tempa_decisions_between(since = {since:DateTime}, until = {until:DateTime}) "
        "WHERE node = {node:String} AND decision = 'deny'",
        SQL_tempa_tenant="devleaps",
        param_since=ch_datetime(now - timedelta(days=45)),
        param_until=ch_datetime(now),
        param_node=NODE,
    )
    # Seven Claude Code turns, one deny each, decided by two policies.
    assert (int(rows[0]["per_policy"]), int(rows[0]["each_once"])) == (14, 7)


def board_params(now: datetime) -> dict[str, str]:
    return {
        "tenant": "devleaps",
        "paths": ch_array([".".join(p) for p in SCOPE]),
        "since": ch_datetime(now - work_board.ONLINE_WITHIN),
        "window": ch_datetime(now - work_board.CONTEXT_WINDOW),
        "history": ch_datetime(now - work_board.SESSION_HISTORY),
    }


def test_the_work_board_reads_answer_as_the_views_did(sent: dict[str, str]) -> None:
    client = reader("devleaps")
    now = datetime.now(UTC)
    live = sql("now")
    assert normal(client.query(live, board_params(now))) == normal(
        client.query(on_raw_views(live), board_params(now))
    )
    assert {r["session_id"] for r in client.query(live, board_params(now))} >= {
        sent["long"],
        sent["older"],
        sent["fresh"],
    }
    totals = sql("session_totals")
    for history in (
        now - timedelta(days=30),
        now - timedelta(days=3, hours=2),
        midnight(now) - timedelta(days=11),
    ):
        params = {
            "tenant": "devleaps",
            "sessions": ch_array(list(sent.values())),
            "history": ch_datetime(history),
        }
        assert normal(client.query(totals, params)) == normal(client.query(on_raw_views(totals), params)), (
            history
        )


def admin(sql: str) -> None:
    assert CLICKHOUSE_URL
    response = httpx.post(
        CLICKHOUSE_URL,
        params={"database": "tempa", "mutations_sync": "2"},
        content=sql,
        headers={"X-ClickHouse-User": CLICKHOUSE_USER, "X-ClickHouse-Key": CLICKHOUSE_PASSWORD},
        timeout=300,
    )
    response.raise_for_status()


def statements(text: str) -> list[str]:
    """The backfill file's statements, without its comment lines."""
    lines = [line for line in text.splitlines() if not line.startswith("--")]
    return [st.strip() for st in "\n".join(lines).split(";") if st.strip()]


def test_the_backfill_rebuilds_the_days_the_views_did_not_see(sent: dict[str, str]) -> None:
    """Rows the materialized views never saw (as before they existed): the backfill adds them up again from
    the raw rows, and running it twice changes nothing."""
    since = datetime.now(UTC) - timedelta(days=60)
    expected = sessions_from("sessions_since", since)
    for rollup in ("rollup_session_days", "rollup_decision_days"):
        admin(f"DELETE FROM {rollup} WHERE node = '{NODE}' AND day < today()")
    assert sessions_from("sessions_rollup_since", since) != expected
    for _ in range(2):
        for statement in statements(BACKFILL.read_text()):
            admin(statement)
        assert sessions_from("sessions_rollup_since", since) == expected
    month = kpi_params(datetime.now(UTC) - timedelta(days=30), datetime.now(UTC))
    client = reader("devleaps")
    decisions = sql("policy_decisions")
    assert normal(client.query(decisions, month)) == normal(client.query(VIEW_POLICY_DECISIONS, month))
