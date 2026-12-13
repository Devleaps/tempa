"""The asks report (#679) on real ClickHouse: Tempa's asks and the harnesses' answers go through ingest and
the collector, the materialized views fill their rollups, and `tempa_asks_between` pairs each ask with the
developer's answer; the report's SQL ranks them. The backfill rebuilds the rollups.

Needs the compose telemetry stack, as test_otel_pipeline.py:

    docker compose up -d --wait clickhouse otel-collector && docker compose run --rm clickhouse-init
    TEMPA_CLICKHOUSE_URL=http://127.0.0.1:8123 uv run pytest -m integration tests/integration
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest

from tempa_api.config import Settings, get_settings
from tempa_api.main import create_app
from tempa_api.services import asks_report
from tempa_api.telemetry_store.clickhouse.client import ch_array, ch_datetime
from tempa_api.telemetry_store.clickhouse.store import sql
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
    reader,
)
from tests.integration.test_rollups import BACKFILL, admin, shifted, statements

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CLICKHOUSE_URL, reason="TEMPA_CLICKHOUSE_URL is not set"),
]

HOUR = 3_600
DAY = 86_400
RUN = uuid.uuid4().hex[:8]
NODE = f"zz-asks-{RUN}"
PATH = f"devleaps.{NODE}"


def sid(name: str) -> str:
    return f"it-asks-{name}-{RUN}"


# Each case: the session, the ask (shape, seconds ago, with the call's id or not), a hook's own decision on
# the call (decision, seconds after the ask; Claude Code's `source` hook), the answer (decision, source,
# seconds after the ask; None for none) and the developer. The outcome `tempa_asks_between` must give.
CASES: dict[str, dict[str, Any]] = {
    # Approved in Claude Code's prompt, by three developers.
    "gh-1": {
        "shape": "gh api",
        "ago": 2 * HOUR,
        "dev": 1,
        "answer": ("accept", "user_temporary", 20),
        "out": "approved",
    },
    "gh-2": {
        "shape": "gh api",
        "ago": 3 * HOUR,
        "dev": 2,
        "answer": ("accept", "user_permanent", 4),
        "out": "approved",
    },
    "gh-3": {
        "shape": "gh api",
        "ago": 5 * HOUR,
        "dev": 3,
        "answer": ("accept", "user_temporary", 60),
        "out": "approved",
    },
    "gh-4": {
        "shape": "gh api",
        "ago": 26 * HOUR,
        "dev": 1,
        "answer": ("accept", "user_temporary", 9),
        "out": "approved",
    },
    # Turned down: rejected, Esc (abandoned), and never answered.
    "push-1": {
        "shape": "git push",
        "ago": HOUR,
        "dev": 1,
        "answer": ("reject", "user_reject", 5),
        "out": "rejected",
    },
    "push-2": {
        "shape": "git push",
        "ago": 2 * HOUR,
        "dev": 2,
        "answer": ("reject", "user_abort", 3),
        "out": "abandoned",
    },
    "push-3": {"shape": "git push", "ago": 4 * HOUR, "dev": 3, "answer": None, "out": "abandoned"},
    # Claude Code's config accepted a later call: that is no one's answer.
    "plan": {
        "shape": "terraform plan",
        "ago": 3 * HOUR,
        "dev": 1,
        "answer": ("accept", "config", 2),
        "out": "abandoned",
    },
    # An answer after the 15-minute window is not this ask's.
    "late": {
        "shape": "npm publish",
        "ago": 2 * HOUR,
        "dev": 2,
        "answer": ("accept", "user_temporary", 1200),
        "out": "abandoned",
    },
    # Claude Code with the call's id on both sides (`tool_use_id`). A hook's own decision on the call
    # (`source` hook: Tempa's, or another PreToolUse or PermissionRequest hook's) is no one's answer, even
    # before the developer's: alone the ask stays unanswered; the developer's later answer on the call pairs.
    "hook": {
        "shape": "kubectl delete",
        "ago": 3 * HOUR,
        "dev": 2,
        "id": True,
        "hook": ("accept", 1),
        "answer": None,
        "out": "abandoned",
    },
    "hook-then-dev": {
        "shape": "kubectl delete",
        "ago": 2 * HOUR,
        "dev": 3,
        "id": True,
        "hook": ("reject", 1),
        "answer": ("accept", "user_temporary", 10),
        "out": "approved",
    },
    # Still within the window: pending.
    "now": {"shape": "make deploy", "ago": 30, "dev": 1, "answer": None, "out": "pending"},
    # The period before (the trend).
    "gh-old": {
        "shape": "gh api",
        "ago": 30 * DAY,
        "dev": 1,
        "answer": ("accept", "user_temporary", 8),
        "out": "approved",
    },
}


def claims(dev: int, tenant: str = "devleaps") -> Any:
    """A developer of the node. In acme the samples' one person (`user-1`): test_otel_pipeline.py counts the
    people of that tenant."""
    user = f"asks-user-{dev}-{RUN}" if tenant == "devleaps" else "user-1"
    return s.claims(f"it-asks-device-{dev}-{RUN}", tenant=tenant).model_copy(
        update={"node": NODE, "node_path": PATH, "team": NODE, "user": user}
    )


def tool_use_id(name: str) -> str:
    return f"toolu_{name.replace('-', '')}{RUN}"


@pytest.fixture(scope="module")
def sent() -> None:
    assert CLICKHOUSE_URL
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

    def send(message: ExportLogsServiceRequest, seconds_ago: int, dev: int, tenant: str = "devleaps") -> None:
        headers = {"Authorization": f"Bearer {s.token(claims(dev, tenant))}"} | PROTO
        body = shifted(message, seconds_ago).SerializeToString()
        response = client.post("/v1/otlp/v1/logs", content=body, headers=headers)
        assert response.status_code == 200, response.text

    for name, case in CASES.items():
        # Without the call's id (an older CLI's ask) these pair on the session and the tool's name; with it
        # (`"id"`), on the call: Claude Code's `tool_decision` carries the `tool_use_id` its hooks get.
        call = tool_use_id(name) if case.get("id") else None
        send(
            s.ask_logs(sid(name), case["shape"], policy_ids=["tempa/default-decision"], tool_use_id=call),
            case["ago"],
            case["dev"],
        )
        if case.get("hook"):
            decision, after = case["hook"]
            send(
                s.claude_code_answer_logs(sid(name), EMAIL, decision, "hook", tool_use_id=call),
                case["ago"] - after,
                case["dev"],
            )
        if case["answer"]:
            decision, source, after = case["answer"]
            send(
                s.claude_code_answer_logs(sid(name), EMAIL, decision, source, tool_use_id=call),
                case["ago"] - after,
                case["dev"],
            )
    # Codex: the ask's call id is the answer's `call_id`, though the tool names differ; another call's answer
    # just before it in the same session is not this ask's.
    codex = sid("codex")
    send(
        s.ask_logs(codex, "npm publish", policy_ids=["registry"], tool_use_id=f"exec-{RUN}", harness="codex"),
        HOUR,
        3,
    )
    send(s.codex_answer_logs(codex, f"exec-other-{RUN}", "approved"), HOUR - 1, 3)
    send(s.codex_answer_logs(codex, f"exec-{RUN}", "denied"), HOUR - 7, 3)
    # Another tenant's ask on a node of the same name.
    send(s.ask_logs(sid("acme"), "gh api"), HOUR, 1, tenant="acme")
    # Straight to the collector with an argument in the shape: the collector's backstop drops it.
    direct = s.ask_logs(sid("direct"), "gh api repos/acme-example/billing")
    for kv in direct.resource_logs[0].resource.attributes:
        if kv.key == "tempa.tenant":
            kv.value.string_value = "devleaps"
    collector = PROTO | {"Authorization": f"Bearer {COLLECTOR_TOKEN}"}
    assert httpx.post(
        f"{COLLECTOR_URL}/v1/logs", content=direct.SerializeToString(), headers=collector
    ).is_success

    def arrived() -> bool:
        asks = query("SELECT count() AS n FROM rollup_ask_calls WHERE node = {n:String}", n=NODE)
        answers = query(
            "SELECT count() AS n FROM rollup_answer_calls WHERE session_id LIKE {p:String}",
            p=f"it-asks-%-{RUN}",
        )
        direct_rows = query(
            "SELECT count() AS n FROM otel_logs WHERE LogAttributes['session.id'] = {s:String}",
            s=sid("direct"),
        )
        # 14 asks here (the 13 cases and Codex's); 9 answers a person gave and 2 from Codex.
        return int(asks[0]["n"]) >= 14 and int(answers[0]["n"]) >= 11 and int(direct_rows[0]["n"]) >= 1

    eventually(arrived)


def outcomes(since: datetime, until: datetime) -> dict[str, str]:
    rows = query_as_reader(
        "SELECT session_id, outcome "
        "FROM tempa_asks_between(since = {since:DateTime}, until = {until:DateTime}) "
        "WHERE node = {node:String}",
        SQL_tempa_tenant="devleaps",
        param_since=ch_datetime(since),
        param_until=ch_datetime(until),
        param_node=NODE,
    )
    return {r["session_id"]: r["outcome"] for r in rows}


def test_an_ask_is_paired_with_the_developers_answer(sent: None) -> None:
    now = datetime.now(UTC)
    found = outcomes(now - timedelta(days=40), now + timedelta(minutes=1))
    expected = {sid(name): case["out"] for name, case in CASES.items()} | {sid("codex"): "rejected"}
    assert found == expected


def test_a_hooks_own_decision_is_not_an_answer(sent: None) -> None:
    """Claude Code's `tool_decision` with `source` hook is a hook's decision, not the developer's: it never
    reaches rollup_answer_calls, so it cannot pair with an ask; the developer's answer on the call does."""
    rows = query(
        "SELECT session_id, call_id, answer FROM rollup_answer_calls "
        "WHERE session_id IN ({a:String}, {b:String}) ORDER BY session_id",
        a=sid("hook"),
        b=sid("hook-then-dev"),
    )
    assert rows == [
        {"session_id": sid("hook-then-dev"), "call_id": tool_use_id("hook-then-dev"), "answer": "approved"}
    ]
    found = outcomes(datetime.now(UTC) - timedelta(days=1), datetime.now(UTC) + timedelta(minutes=1))
    assert (found[sid("hook")], found[sid("hook-then-dev")]) == ("abandoned", "approved")


def test_an_ask_keeps_its_rule_and_shape_and_no_argument(sent: None) -> None:
    rows = query(
        "SELECT session_id, policy_ids, command_shape, tool_use_id FROM rollup_ask_calls "
        "WHERE node = {n:String} AND session_id = {s:String}",
        n=NODE,
        s=sid("codex"),
    )
    assert rows == [
        {
            "session_id": sid("codex"),
            "policy_ids": ["registry"],
            "command_shape": "npm publish",
            "tool_use_id": f"exec-{RUN}",
        }
    ]
    [direct] = query(
        "SELECT LogAttributes FROM otel_logs WHERE LogAttributes['session.id'] = {s:String}", s=sid("direct")
    )
    assert "command_shape" not in direct["LogAttributes"]
    assert direct["LogAttributes"]["decision"] == "ask"


def report(start: datetime, end: datetime) -> list[dict[str, Any]]:
    params = {
        "tenant": "devleaps",
        "paths": ch_array([PATH]),
        "previous": ch_datetime(start - (end - start)),
        "from": ch_datetime(start),
        "to": ch_datetime(end),
        "harness": "",
        "limit": "50",
    }
    return asks_report.report_rows(reader("devleaps").query(sql("asks_report"), params), {})


def test_the_report_ranks_asks_with_the_approval_rate_and_distinct_developers(sent: None) -> None:
    now = datetime.now(UTC)
    rows = report(now - timedelta(days=28), now + timedelta(minutes=1))
    assert [(r["command_shape"], r["rule"], r["asks"]) for r in rows] == [
        ("gh api", "tempa/default-decision", 4),
        ("git push", "tempa/default-decision", 3),
        ("kubectl delete", "tempa/default-decision", 2),
        ("make deploy", "tempa/default-decision", 1),
        ("npm publish", "registry", 1),
        ("npm publish", "tempa/default-decision", 1),
        ("terraform plan", "tempa/default-decision", 1),
    ]
    gh, push, kubectl = rows[0], rows[1], rows[2]
    assert (gh["approved"], gh["developers"], gh["approving_developers"], gh["teams"]) == (4, 3, 3, 1)
    assert gh["approval_rate"] == 1.0 and gh["previous_asks"] == 1 and gh["trend"] == 3.0
    assert (push["approved"], push["rejected"], push["abandoned"], push["approval_rate"]) == (0, 1, 2, 0.0)
    # The hooks' own decisions count for nothing: one approved by the developer, one never answered.
    assert (kubectl["approved"], kubectl["rejected"], kubectl["abandoned"]) == (1, 0, 1)
    assert rows[3]["pending"] == 1 and rows[3]["approval_rate"] is None
    # Not vacuous: acme's ask on a node of the same name is not counted, nor is it visible to devleaps.
    assert sum(r["asks"] for r in rows) == 13


def test_the_backfill_rebuilds_the_asks_and_answers(sent: None) -> None:
    now = datetime.now(UTC)
    window = (now - timedelta(days=40), now + timedelta(minutes=1))
    expected = outcomes(*window)
    admin(f"DELETE FROM rollup_ask_calls WHERE node = '{NODE}' AND day < today()")
    admin(f"DELETE FROM rollup_answer_calls WHERE session_id LIKE 'it-asks-%-{RUN}' AND day < today()")
    assert outcomes(*window) != expected
    for _ in range(2):
        for statement in statements(BACKFILL.read_text()):
            admin(statement)
        assert outcomes(*window) == expected
