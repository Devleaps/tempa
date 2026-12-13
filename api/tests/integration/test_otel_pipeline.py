"""End to end: sample OTLP through tempa-api's ingest, the OTEL Collector and ClickHouse.

Needs the compose telemetry stack (CI job `telemetry`):

    docker compose up -d --wait clickhouse otel-collector && docker compose run --rm clickhouse-init
    TEMPA_CLICKHOUSE_URL=http://127.0.0.1:8123 uv run pytest -m integration tests/integration
"""

import json
import os
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue

from tempa_api import kpis
from tempa_api.auth.principal import Principal
from tempa_api.config import Settings, get_settings
from tempa_api.main import create_app
from tempa_api.services import exception_requests, usage, work_board
from tempa_api.telemetry import codec
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tempa_api.telemetry.token import TelemetryClaims
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tempa_api.telemetry_store.clickhouse.client import ClickHouse
from tests import telemetry_samples as s

CLICKHOUSE_URL = os.environ.get("TEMPA_CLICKHOUSE_URL")
CLICKHOUSE_USER = os.environ.get("TEMPA_CLICKHOUSE_USER", "tempa")
CLICKHOUSE_PASSWORD = os.environ.get("TEMPA_CLICKHOUSE_PASSWORD", "tempa")
# The read-only KPI user clickhouse-init creates (docker-compose.yml); the row policies bind it.
READER_USER = os.environ.get("TEMPA_CLICKHOUSE_READER_USER", "tempa_reader")
READER_PASSWORD = os.environ.get("TEMPA_CLICKHOUSE_READER_PASSWORD", "tempa")
COLLECTOR_URL = os.environ.get("TEMPA_OTEL_COLLECTOR_URL", "http://127.0.0.1:4318")
COLLECTOR_TOKEN = os.environ.get("TEMPA_OTEL_COLLECTOR_TOKEN", "dev-collector-token")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CLICKHOUSE_URL, reason="TEMPA_CLICKHOUSE_URL is not set"),
]

EMAIL = "Jane.Doe@Example.com"
SALT = tenant_salt(s.PSEUDONYM_SECRET, "devleaps")
PROTO = {"Content-Type": codec.PROTOBUF}


def query(sql: str, **params: str) -> list[dict[str, Any]]:
    assert CLICKHOUSE_URL
    response = httpx.post(
        CLICKHOUSE_URL,
        params={"database": "tempa", "default_format": "JSONEachRow"}
        | {f"param_{k}": v for k, v in params.items()},
        content=sql,
        headers={"X-ClickHouse-User": CLICKHOUSE_USER, "X-ClickHouse-Key": CLICKHOUSE_PASSWORD},
        timeout=30,
    )
    response.raise_for_status()
    return [json.loads(line) for line in response.text.splitlines() if line]


def reader(tenant: str) -> ClickHouse:
    """tempa-api's ClickHouse client: the read-only user, bound to a tenant (row policies, TEMPA-054)."""
    assert CLICKHOUSE_URL
    return ClickHouse(CLICKHOUSE_URL, READER_USER, READER_PASSWORD, "tempa", tenant=tenant)


def store_of(tenant: str) -> ClickHouseStore:
    """tempa-api's ClickHouse store with its reader bound to `tenant`, whichever tenant a query names."""
    return ClickHouseStore(lambda _: reader(tenant))


def query_as_reader(sql: str, **settings: str) -> list[dict[str, Any]]:
    """Raw SQL as the reader, with whatever custom settings are given (none: no tenant bound)."""
    assert CLICKHOUSE_URL
    response = httpx.post(
        CLICKHOUSE_URL,
        params={"database": "tempa", "default_format": "JSONEachRow"} | settings,
        content=sql,
        headers={"X-ClickHouse-User": READER_USER, "X-ClickHouse-Key": READER_PASSWORD},
        timeout=30,
    )
    response.raise_for_status()
    return [json.loads(line) for line in response.text.splitlines() if line]


def eventually(check: Callable[[], bool], timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("telemetry did not arrive in ClickHouse in time")
        time.sleep(2)


UNLISTED = "zz.new_harness_field"
"""An attribute a new harness version might send that the public page does not list (#648)."""
UNLISTED_VALUE = "zz-a-value-only-the-new-field-holds"


def unlisted_kv() -> KeyValue:
    return KeyValue(key=UNLISTED, value=AnyValue(string_value=UNLISTED_VALUE))


def with_unlisted_logs(request: ExportLogsServiceRequest) -> ExportLogsServiceRequest:
    """The unlisted attribute on the resource, the scope and every record."""
    for resource_logs in request.resource_logs:
        resource_logs.resource.attributes.append(unlisted_kv())
        for scope_logs in resource_logs.scope_logs:
            scope_logs.scope.attributes.append(unlisted_kv())
            for record in scope_logs.log_records:
                record.attributes.append(unlisted_kv())
    return request


def with_unlisted_metrics(request: ExportMetricsServiceRequest) -> ExportMetricsServiceRequest:
    """The unlisted attribute on the resource, the scope and every sum's data points."""
    for resource_metrics in request.resource_metrics:
        resource_metrics.resource.attributes.append(unlisted_kv())
        for scope_metrics in resource_metrics.scope_metrics:
            scope_metrics.scope.attributes.append(unlisted_kv())
            for metric in scope_metrics.metrics:
                for point in metric.sum.data_points:
                    point.attributes.append(unlisted_kv())
    return request


@pytest.fixture(scope="module")
def ids() -> dict[str, str]:
    """Send the samples once; each test then checks what arrived."""
    run = uuid.uuid4().hex[:12]
    ids = {
        "device": f"it-device-{run}",
        "optin_device": f"it-optin-{run}",
        "session": f"it-sess-{run}",
        "optin_session": f"it-optin-sess-{run}",
        "unstamped_session": f"it-unstamped-{run}",
        "direct_session": f"it-direct-{run}",
        "acme_device": f"it-acme-{run}",
        "acme_session": f"it-acme-sess-{run}",
        "conversation": f"it-conv-{run}",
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

    # Straight to the collector: without its token, and with its token but nothing tempa-api stamped.
    unstamped = s.tempa_logs(ids["unstamped_session"])
    del unstamped.resource_logs[0].resource.attributes[:]
    direct_logs = f"{COLLECTOR_URL}/v1/logs"
    assert httpx.post(direct_logs, content=unstamped.SerializeToString(), headers=PROTO).status_code == 401
    collector_auth = PROTO | {"Authorization": f"Bearer {COLLECTOR_TOKEN}"}
    assert httpx.post(direct_logs, content=unstamped.SerializeToString(), headers=collector_auth).is_success
    # Stamped-looking but bypassing tempa-api: the collector still drops the prompt.
    direct = s.claude_code_logs(ids["direct_session"], EMAIL).SerializeToString()
    assert httpx.post(direct_logs, content=direct, headers=collector_auth).is_success

    auth = {"Authorization": f"Bearer {s.token(s.claims(ids['device']))}"} | PROTO
    optin = {"Authorization": f"Bearer {s.token(s.claims(ids['optin_device'], content=True))}"} | PROTO
    acme = {"Authorization": f"Bearer {s.token(s.claims(ids['acme_device'], tenant='acme'))}"} | PROTO
    sends = [
        ("/v1/otlp/v1/metrics", with_unlisted_metrics(s.claude_code_metrics(ids["session"], EMAIL)), auth),
        ("/v1/otlp/v1/logs", with_unlisted_logs(s.claude_code_logs(ids["session"], EMAIL)), auth),
        ("/v1/otlp/v1/logs", s.tempa_logs(ids["session"]), auth),
        ("/v1/otlp/v1/logs", s.claude_code_logs(ids["optin_session"], EMAIL), optin),
        # GitHub Copilot's spans (TEMPA-165).
        ("/v1/otlp/v1/traces", s.copilot_traces(ids["conversation"], EMAIL), auth),
        # A second tenant on the same tables, for the row policies (TEMPA-054).
        ("/v1/otlp/v1/metrics", s.claude_code_metrics(ids["acme_session"], EMAIL), acme),
        ("/v1/otlp/v1/logs", s.claude_code_logs(ids["acme_session"], EMAIL), acme),
        ("/v1/otlp/v1/logs", s.tempa_logs(ids["acme_session"]), acme),
    ]
    for path, message, headers in sends:
        response = client.post(path, content=message.SerializeToString(), headers=headers)
        assert response.status_code == 200, response.text

    sessions = [ids["session"], ids["optin_session"], ids["direct_session"]]

    def arrived() -> bool:
        logs = query(
            "SELECT count() AS n FROM otel_logs WHERE LogAttributes['session.id'] IN {s:Array(String)}",
            s=str(sessions),
        )
        points = query(
            "SELECT count() AS n FROM otel_metrics_sum WHERE Attributes['session.id'] = {s:String}",
            s=ids["session"],
        )
        acme_logs = query(
            "SELECT count() AS n FROM otel_logs WHERE LogAttributes['session.id'] = {s:String}",
            s=ids["acme_session"],
        )
        acme_points = query(
            "SELECT count() AS n FROM otel_metrics_sum WHERE Attributes['session.id'] = {s:String}",
            s=ids["acme_session"],
        )
        spans = query(
            "SELECT count() AS n FROM otel_traces "
            "WHERE SpanAttributes['gen_ai.conversation.id'] = {s:String}",
            s=ids["conversation"],
        )
        return (
            int(logs[0]["n"]) >= 11
            and int(points[0]["n"]) >= 8
            and int(acme_logs[0]["n"]) >= 5
            and int(acme_points[0]["n"]) >= 8
            and int(spans[0]["n"]) >= 3
        )

    eventually(arrived)
    return ids


def logs_for(session: str) -> list[dict[str, Any]]:
    return query(
        "SELECT ResourceAttributes, LogAttributes, Body FROM otel_logs "
        "WHERE LogAttributes['session.id'] = {s:String}",
        s=session,
    )


def test_logs_are_pseudonymised_and_enriched(ids: dict[str, str]) -> None:
    rows = logs_for(ids["session"])
    assert len(rows) == 5
    for row in rows:
        resource, record = row["ResourceAttributes"], row["LogAttributes"]
        assert resource["tempa.tenant"] == "devleaps"
        assert resource["tempa.node"] == "team-platform"
        assert resource["tempa.team"] == "team-platform"
        assert resource["tempa.profile_version"] == "cfg-abc123"
        assert resource["tempa.device"] == ids["device"]
        assert resource["tempa.user"] == pseudonymise(SALT, "user-1")
        assert resource["tempa.retention_days"] == "90"
        assert not any(k.startswith("tempa.") for k in record)
        assert "prompt" not in record
        assert "prompt_text" not in record
        assert "tool_parameters" not in record
        if "user.email" in record:
            assert record["user.email"] == pseudonymise(SALT, EMAIL)
    claude = [r for r in rows if r["ResourceAttributes"]["service.name"] == "claude-code"]
    assert len(claude) == 3
    assert {r["LogAttributes"]["user.email"] for r in claude} == {pseudonymise(SALT, EMAIL)}
    assert all(EMAIL.lower() not in str(r).lower() for r in rows)


def test_content_is_kept_for_opted_in_nodes(ids: dict[str, str]) -> None:
    prompts = [r for r in logs_for(ids["optin_session"]) if r["Body"] == "claude_code.user_prompt"]
    assert len(prompts) == 1
    assert prompts[0]["LogAttributes"]["prompt"] == s.SECRET_PROMPT
    assert prompts[0]["LogAttributes"]["user.email"] == pseudonymise(SALT, EMAIL)
    assert prompts[0]["ResourceAttributes"]["tempa.content"] == "true"


def test_an_unlisted_attribute_never_reaches_clickhouse(ids: dict[str, str]) -> None:
    """#648: ingest keeps only what the public page lists; the session's logs and metrics carried a new field
    on the resource, the scope and every record or data point, and none of it, name or value, was stored."""
    tables = {
        "otel_logs": ("ResourceAttributes", "ScopeAttributes", "LogAttributes"),
        "otel_metrics_sum": ("ResourceAttributes", "ScopeAttributes", "Attributes"),
    }
    for table, (resource, scope, record) in tables.items():
        rows = query(
            f"SELECT {resource} AS r, {scope} AS sc, {record} AS a FROM {table} "
            f"WHERE {record}['session.id'] = {{s:String}}",
            s=ids["session"],
        )
        assert rows, table
        for row in rows:
            assert all(UNLISTED not in row[column] for column in ("r", "sc", "a")), table
            assert UNLISTED_VALUE not in json.dumps(row), table


def test_collector_guards_bypassing_writes(ids: dict[str, str]) -> None:
    assert logs_for(ids["unstamped_session"]) == []
    direct = logs_for(ids["direct_session"])
    assert len(direct) == 3
    assert all("prompt" not in r["LogAttributes"] for r in direct)


def test_metrics_are_pseudonymised_and_enriched(ids: dict[str, str]) -> None:
    rows = query(
        "SELECT MetricName, ResourceAttributes, Attributes, Value FROM otel_metrics_sum "
        "WHERE Attributes['session.id'] = {s:String}",
        s=ids["session"],
    )
    assert {r["MetricName"] for r in rows} >= {"claude_code.token.usage", "claude_code.cost.usage"}
    for row in rows:
        assert row["ResourceAttributes"]["tempa.device"] == ids["device"]
        assert row["ResourceAttributes"]["tempa.retention_days"] == "396"
        assert row["Attributes"]["user.email"] == pseudonymise(SALT, EMAIL)


def test_sessions_view(ids: dict[str, str]) -> None:
    [row] = query("SELECT * FROM sessions WHERE session_id = {s:String}", s=ids["session"])
    assert row["tenant"] == "devleaps"
    assert row["team"] == "team-platform"
    assert row["device"] == ids["device"]
    assert row["user_hash"] == pseudonymise(SALT, "user-1")
    assert row["profile_version"] == "cfg-abc123"
    assert int(row["prompts"]) == 1
    assert int(row["api_requests"]) == 1
    assert int(row["policy_denials"]) == 1
    assert float(row["cost_usd"]) == pytest.approx(0.42)
    assert float(row["tokens"]) == 7300
    assert float(row["active_seconds"]) == 95
    assert float(row["lines_added"]) == 40


def test_tool_decisions_view(ids: dict[str, str]) -> None:
    rows = query("SELECT * FROM tool_decisions WHERE session_id = {s:String}", s=ids["session"])
    by_origin = {r["origin"]: r for r in rows}
    assert set(by_origin) == {"tempa", "claude-code"}
    tempa = by_origin["tempa"]
    assert tempa["decision"] == "deny"
    assert tempa["tool_name"] == "Bash"
    assert tempa["policy_ids"] == ["no-force-push", "no-secrets"]
    assert tempa["bundle_version"] == "bundle-7"
    assert float(tempa["latency_ms"]) == 12
    claude = by_origin["claude-code"]
    assert claude["decision"] == "accept"
    assert claude["decision_source"] == "config"


def test_token_usage_view(ids: dict[str, str]) -> None:
    [row] = query("SELECT * FROM token_usage WHERE device = {d:String}", d=ids["device"])
    assert row["model"] == "claude-opus-5-5"
    assert float(row["input_tokens"]) == 1200
    assert float(row["output_tokens"]) == 300
    assert float(row["cache_read_tokens"]) == 5000
    assert float(row["cache_creation_tokens"]) == 800
    assert float(row["cost_usd"]) == pytest.approx(0.42)


def test_genai_spans_view(ids: dict[str, str]) -> None:
    """Copilot's spans (TEMPA-165): stamped, pseudonymised, content dropped, AI units and tools as columns."""
    rows = query(
        "SELECT * FROM genai_spans WHERE conversation_id = {s:String} ORDER BY span",
        s=ids["conversation"],
    )
    by_operation = {r["operation"]: r for r in rows}
    assert set(by_operation) == {"invoke_agent", "chat", "execute_tool"}
    agent, chat, tool = by_operation["invoke_agent"], by_operation["chat"], by_operation["execute_tool"]
    assert {r["harness"] for r in rows} == {"copilot"}
    assert chat["device"] == ids["device"]
    assert chat["service"] == "github-copilot"
    assert chat["model"] == "claude-sonnet-4.5"
    assert "gen_ai.input.messages" not in chat["attributes"]
    # AI units: on the root span and the model call alike; the root is the one to sum.
    assert int(agent["nano_aiu"]) == int(chat["nano_aiu"]) == 2_500_000_000
    assert tool["tool_name"] == "bash"
    assert "gen_ai.tool.call.arguments" not in tool["attributes"]
    assert agent["attributes"]["user.email"] == pseudonymise(SALT, EMAIL)
    assert agent["attributes"]["enduser.pseudo.id"] == pseudonymise(SALT, "copilot-user-7")


def test_profile_syncs_view(ids: dict[str, str]) -> None:
    [row] = query("SELECT * FROM profile_syncs WHERE device = {d:String}", d=ids["device"])
    assert row["profile_version"] == "cfg-abc123"
    assert row["team"] == "team-platform"
    assert bool(row["changed"])
    assert float(row["duration_ms"]) == 340


def test_retention_follows_the_stamped_tenant_setting(ids: dict[str, str]) -> None:
    rows = query(
        "SELECT name, engine_full FROM system.tables WHERE database = 'tempa' AND name LIKE 'otel_%' "
        "AND engine LIKE '%MergeTree'"
    )
    tables = {r["name"]: r["engine_full"] for r in rows}
    assert {"otel_logs", "otel_metrics_sum", "otel_traces"} <= set(tables)
    # The exporter's trace-id index has trace ids and times only, no tenant: a fixed events retention.
    assert "toIntervalDay(90)" in tables.pop("otel_traces_trace_id_ts")
    for engine in tables.values():
        assert "tempa.retention_days" in engine
        assert "ttl_only_drop_parts = 0" in engine


def test_the_reader_cannot_read_the_trace_id_index() -> None:
    """It has no tenant column for a row policy (TEMPA-165)."""
    with pytest.raises(httpx.HTTPStatusError):
        query_as_reader("SELECT count() AS n FROM otel_traces_trace_id_ts", SQL_tempa_tenant="devleaps")


def test_kpi_sql_runs_against_clickhouse(ids: dict[str, str]) -> None:
    """The ClickHouse KPIs of TEMPA-024 run on the real views, as the tenant-bound reader, and stay inside
    the given subtrees."""
    client = store_of("devleaps")
    start, end = datetime.now(UTC) - timedelta(days=1), datetime.now(UTC) + timedelta(hours=1)
    nl = [("devleaps", "opco-nl")]
    decisions = kpis.policy_decisions(client, "devleaps", nl, start, end)
    assert decisions and {r["team"] for r in decisions} == {"team-platform"}
    assert all(r["decisions"] >= 1 for r in decisions)
    active = kpis.active_use(client, {"team-platform": 4}, "devleaps", nl, start, end)
    assert active and active[0]["team"] == "team-platform" and active[0]["developers"] == 4
    assert kpis.policy_decisions(client, "devleaps", [("devleaps", "opco-sr")], start, end) == []
    assert kpis.active_use(client, {}, "devleaps", [("devleaps", "opco-nl-other")], start, end) == []


# --- tenant isolation in ClickHouse (TEMPA-054) ---------------------------------------------------------

TENANT_TABLES = [
    "otel_logs",
    "otel_metrics_sum",
    "otel_metrics_gauge",
    "otel_metrics_histogram",
    "otel_metrics_exponential_histogram",
    "otel_metrics_summary",
    "otel_traces",
    # The rollups (#674), filled at ingest from the tables above.
    "rollup_session_days",
    "rollup_decision_days",
    # The asks report's (#679).
    "rollup_ask_calls",
    "rollup_answer_calls",
]
TENANT_VIEWS = [
    "genai_spans",
    "events",
    "metric_points",
    "sessions",
    "tool_decisions",
    "token_usage",
    "profile_syncs",
    "work_events",
]


def test_every_telemetry_table_has_the_tenant_row_policy() -> None:
    rows = query(
        "SELECT table, select_filter, apply_to_list FROM system.row_policies "
        "WHERE database = 'tempa' AND short_name = 'tempa_tenant'"
    )
    policies = {r["table"]: r for r in rows}
    assert set(policies) == set(TENANT_TABLES)
    for policy in policies.values():
        assert "getSettingOrDefault('SQL_tempa_tenant', '')" in policy["select_filter"]
        assert policy["apply_to_list"] == [READER_USER]


def test_the_reader_sees_nothing_without_a_tenant(ids: dict[str, str]) -> None:
    assert int(query(f"SELECT count() AS n FROM {TENANT_TABLES[0]}")[0]["n"]) > 0  # the writer sees rows
    for name in TENANT_TABLES + TENANT_VIEWS:
        assert int(query_as_reader(f"SELECT count() AS n FROM {name}")[0]["n"]) == 0, name
        assert int(query_as_reader(f"SELECT count() AS n FROM {name}", SQL_tempa_tenant="")[0]["n"]) == 0, (
            name
        )


def test_the_reader_sees_only_the_bound_tenant(ids: dict[str, str]) -> None:
    for tenant, other in (("devleaps", "acme"), ("acme", "devleaps")):
        for name in ("events", "metric_points", "sessions", "rollup_session_days", "rollup_decision_days"):
            rows = query_as_reader(
                f"SELECT tenant, count() AS n FROM {name} GROUP BY tenant", SQL_tempa_tenant=tenant
            )
            assert {r["tenant"] for r in rows} == {tenant}, (name, tenant)
        raw = query_as_reader(
            "SELECT countIf(ResourceAttributes['tempa.tenant'] = {other:String}) AS n FROM otel_logs",
            SQL_tempa_tenant=tenant,
            param_other=other,
        )
        assert int(raw[0]["n"]) == 0
    # The writer has no policy and still sees both tenants.
    both = query(
        "SELECT DISTINCT tenant FROM events WHERE session_id IN {s:Array(String)}",
        s=str([ids["session"], ids["acme_session"]]),
    )
    assert {r["tenant"] for r in both} == {"devleaps", "acme"}


def test_the_row_policy_wins_over_the_sql_filter(ids: dict[str, str]) -> None:
    """A KPI asked for devleaps' rows by a reader bound to acme gets acme's view of devleaps: nothing. The
    acme rows carry the same node path as devleaps' (the samples share it), so only the tenant separates
    them."""
    start, end = datetime.now(UTC) - timedelta(days=1), datetime.now(UTC) + timedelta(hours=1)
    nl = [("devleaps", "opco-nl")]
    assert kpis.policy_decisions(store_of("acme"), "devleaps", nl, start, end) == []
    assert kpis.active_use(store_of("acme"), {}, "devleaps", nl, start, end) == []
    # Bound to acme and asking for acme, the same SQL finds acme's own rows.
    assert kpis.policy_decisions(store_of("acme"), "acme", nl, start, end)
    assert kpis.active_use(store_of("acme"), {}, "acme", nl, start, end)


def test_views_split_every_harness_onto_one_model() -> None:
    """TEMPA-136: Gemini CLI, Codex and Copilot telemetry, and the CLI's events from a Copilot hook, land in
    the same sessions, token usage and tool decisions as Claude Code's, each with its harness."""
    assert CLICKHOUSE_URL
    run = uuid.uuid4().hex[:12]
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
    sessions = {h: f"it-{h}-{run}" for h in ("gemini-cli", "codex", "copilot", "antigravity", "copilot-0")}
    devices = {h: f"it-{h}-device-{run}" for h in sessions}
    sends: dict[str, list[tuple[str, Any]]] = {
        "gemini-cli": [
            ("logs", s.gemini_logs(sessions["gemini-cli"])),
            ("metrics", s.gemini_metrics(sessions["gemini-cli"])),
        ],
        "codex": [("logs", s.codex_logs(sessions["codex"]))],
        "copilot": [
            # Copilot CLI 1.0's token counters, without a session (TEMPA-199).
            ("metrics", s.copilot_metrics()),
            ("logs", s.tempa_logs(sessions["copilot"], harness="copilot")),
            # Its agent turn as spans, with the AI units (TEMPA-165), for harness_use (TEMPA-127), and the
            # session's tokens (TEMPA-199).
            ("traces", s.copilot_traces(sessions["copilot"], EMAIL)),
            # A call it denied after Tempa's hook did (TEMPA-199).
            ("traces", s.copilot_permission_traces(sessions["copilot"])),
        ],
        # No OTLP of its own: Tempa's hook reports the turn (TEMPA-182, telemetry-from-hook).
        "antigravity": [("logs", s.antigravity_logs(sessions["antigravity"]))],
        # A Copilot before its CLI 1.0: the token histogram, with the session, next to the same spans.
        "copilot-0": [
            ("metrics", s.copilot_histogram_metrics(sessions["copilot-0"])),
            ("traces", s.copilot_traces(sessions["copilot-0"], EMAIL)),
        ],
    }
    for harness, messages in sends.items():
        headers = {"Authorization": f"Bearer {s.token(s.claims(devices[harness]))}"} | PROTO
        for kind, message in messages:
            response = client.post(
                f"/v1/otlp/v1/{kind}", content=message.SerializeToString(), headers=headers
            )
            assert response.status_code == 200, response.text

    def arrived() -> bool:
        rows = query(
            "SELECT count() AS n FROM sessions WHERE session_id IN {s:Array(String)} AND tokens > 0",
            s=str(list(sessions.values())),
        )
        spans = query(
            "SELECT count() AS n FROM genai_spans WHERE conversation_id = {s:String}", s=sessions["copilot"]
        )
        hook = query(
            "SELECT count() AS n FROM events WHERE session_id = {s:String}", s=sessions["antigravity"]
        )
        permission = query(
            "SELECT count() AS n FROM tool_decisions WHERE session_id = {s:String} AND origin = 'copilot'",
            s=sessions["copilot"],
        )
        counters = query(
            "SELECT count() AS n FROM token_usage WHERE device = {d:String}", d=devices["copilot"]
        )
        return (
            int(rows[0]["n"]) >= 4
            and int(spans[0]["n"]) >= 3
            and int(hook[0]["n"]) >= 8
            and int(permission[0]["n"]) >= 1
            and int(counters[0]["n"]) >= 1
        )

    eventually(arrived)
    by_session = {
        r["session_id"]: r
        for r in query(
            "SELECT * FROM sessions WHERE session_id IN {s:Array(String)}", s=str(list(sessions.values()))
        )
    }
    gemini, codex, copilot = (by_session[sessions[h]] for h in ("gemini-cli", "codex", "copilot"))
    assert (gemini["harness"], int(gemini["prompts"]), int(gemini["api_requests"])) == ("gemini-cli", 1, 1)
    # Gemini's input includes its cached tokens, and its GenAI histogram repeats input and output (TEMPA-156):
    # input + output + thought + tool.
    assert int(gemini["tool_results"]) == 1 and float(gemini["tokens"]) == 155
    # Codex's input includes its cached tokens and its output its reasoning tokens (TEMPA-147).
    assert (codex["harness"], int(codex["prompts"]), float(codex["tokens"])) == ("codex", 1, 260)
    # Copilot CLI 1.0's counters have no session: its session's tokens are its agent turn's, input (with
    # the cached tokens) plus output (TEMPA-199). An older Copilot's histogram counts, not its spans.
    assert (copilot["harness"], float(copilot["tokens"]), int(copilot["policy_denials"])) == (
        "copilot",
        660,
        1,
    )
    older = by_session[sessions["copilot-0"]]
    assert (older["harness"], float(older["tokens"])) == ("copilot", 370)
    assert all(float(r["cost_usd"]) == 0 for r in (gemini, codex, copilot))
    # Antigravity's turn from Tempa's hook (TEMPA-182): a prompt, two model calls, a tool result, no tokens.
    agy = by_session[sessions["antigravity"]]
    assert (agy["harness"], int(agy["prompts"]), int(agy["api_requests"]), int(agy["tool_results"])) == (
        "antigravity",
        1,
        2,
        1,
    )
    assert float(agy["tokens"]) == 0 and float(agy["cost_usd"]) == 0

    usage = {
        r["harness"]: r
        for r in query(
            "SELECT * FROM token_usage WHERE device IN {d:Array(String)}",
            d=str([d for h, d in devices.items() if h != "copilot-0"]),
        )
    }
    assert set(usage) == {"gemini-cli", "codex", "copilot"}
    # Input is what was not read from the cache, plus the tool-use prompt; thought tokens are output.
    assert (float(usage["gemini-cli"]["input_tokens"]), float(usage["gemini-cli"]["output_tokens"])) == (
        55,
        50,
    )
    assert (
        float(usage["gemini-cli"]["cache_read_tokens"]) == 50
        and usage["gemini-cli"]["model"] == "gemini-2.5-pro"
    )
    assert (float(usage["codex"]["input_tokens"]), float(usage["codex"]["output_tokens"])) == (100, 60)
    assert float(usage["codex"]["cache_read_tokens"]) == 100
    # Copilot CLI 1.0: input less its cache reads and writes, output with its reasoning tokens (TEMPA-199).
    copilot_usage = usage["copilot"]
    assert (float(copilot_usage["input_tokens"]), float(copilot_usage["output_tokens"])) == (350, 60)
    assert (float(copilot_usage["cache_read_tokens"]), float(copilot_usage["cache_creation_tokens"])) == (
        200,
        50,
    )
    assert copilot_usage["model"] == s.COPILOT_MODEL
    [histogram] = query("SELECT * FROM token_usage WHERE device = {d:String}", d=devices["copilot-0"])
    assert (float(histogram["input_tokens"]), float(histogram["output_tokens"])) == (300, 70)
    assert histogram["model"] == "gpt-5"
    assert all(r["cost_usd"] is None for r in usage.values())  # no harness but Claude Code reports a cost

    decisions = query(
        "SELECT harness, origin, tool_name, decision, outcome FROM tool_decisions "
        "WHERE session_id IN {s:Array(String)} ORDER BY origin",
        s=str(list(sessions.values())),
    )
    assert {(r["origin"], r["harness"], r["tool_name"], r["outcome"]) for r in decisions} == {
        ("gemini-cli", "gemini-cli", "run_shell_command", "allow"),
        ("codex", "codex", "shell", "allow"),
        ("tempa", "copilot", "Bash", "deny"),
        # Copilot's own record of the call it denied, a `permission` span (TEMPA-199).
        ("copilot", "copilot", "bash", "deny"),
        ("tempa", "antigravity", "run_command", "allow"),
    }
    [permission] = query(
        "SELECT decision, decision_source, policy_ids, latency_ms FROM tool_decisions "
        "WHERE session_id = {s:String} AND origin = 'copilot'",
        s=sessions["copilot"],
    )
    assert permission == {
        "decision": "denied-no-approval-rule-and-could-not-request-from-user",
        "decision_source": "hook",
        "policy_ids": [],
        "latency_ms": None,
    }
    syncs = query("SELECT harness FROM profile_syncs WHERE device = {d:String}", d=devices["copilot"])
    assert [r["harness"] for r in syncs] == ["copilot"]

    # The KPIs split per harness, as the tenant-bound reader.
    start, end = datetime.now(UTC) - timedelta(days=1), datetime.now(UTC) + timedelta(hours=1)
    nl = [("devleaps", "opco-nl")]
    per_harness = {
        r["harness"]: r for r in kpis.harness_use(store_of("devleaps"), "devleaps", nl, start, end)
    }
    assert {"gemini-cli", "codex", "copilot", "antigravity"} <= set(per_harness)
    # Tempa's hook is Antigravity's only telemetry: tokens and cost are not reported, never 0.
    assert per_harness["antigravity"]["prompts"] >= 1
    assert per_harness["antigravity"]["tokens"] is None and per_harness["antigravity"]["cost_usd"] is None
    assert per_harness["copilot"]["cost_usd"] is None and per_harness["copilot"]["policy_denials"] >= 1
    # TEMPA-127: Tempa's decisions per harness, and Copilot's AI units from its root spans only (2.5 AIU a
    # turn; the module's other samples may add turns of their own), while the others report none: null, not 0.
    assert per_harness["copilot"]["decisions"]["deny"] >= 1
    [turns] = query(
        "SELECT count() AS n FROM genai_spans WHERE tenant = 'devleaps' AND team = 'team-platform' "
        "AND harness = 'copilot' AND operation = 'invoke_agent' AND ts >= now() - INTERVAL 1 DAY"
    )
    assert int(turns["n"]) >= 1
    # The chat span carries the same AI units as its turn: counted once, from the root.
    assert per_harness["copilot"]["ai_units"] == 2.5 * int(turns["n"])
    assert per_harness["codex"]["ai_units"] is None and per_harness["codex"]["cost_usd"] is None
    only_copilot_use = kpis.harness_use(store_of("devleaps"), "devleaps", nl, start, end, harness="copilot")
    assert [r["harness"] for r in only_copilot_use] == ["copilot"]
    only_copilot = kpis.policy_decisions(store_of("devleaps"), "devleaps", nl, start, end, harness="copilot")
    assert only_copilot and {r["decision"] for r in only_copilot} == {"deny"}
    assert kpis.active_use(store_of("devleaps"), {}, "devleaps", nl, start, end, harness="codex")


def test_usage_sql_runs_against_clickhouse(ids: dict[str, str]) -> None:
    """TEMPA-072: the metering's telemetry query on the exporter's tables, as the tenant-bound reader: records
    and the people (pseudonyms) per day, one tenant at a time."""
    today = datetime.now(UTC).date()
    first = today - timedelta(days=1)
    days = usage.telemetry_by_day(store_of("devleaps"), "devleaps", first, today)
    assert days and set(days) <= {first, today}
    # Logs, metric points and spans of the samples sent above (and of other tests in this module).
    assert sum(d.events for d in days.values()) >= 11 + 8 + 3
    people = set().union(*(d.people for d in days.values()))
    assert pseudonymise(SALT, "user-1") in people and all(len(p) == 32 for p in people)
    acme = usage.telemetry_by_day(store_of("acme"), "acme", first, today)
    assert sum(d.events for d in acme.values()) >= 5 + 8
    assert set().union(*(d.people for d in acme.values())) == {
        pseudonymise(tenant_salt(s.PSEUDONYM_SECRET, "acme"), "user-1")
    }
    # The reader bound to acme sees nothing of devleaps, whatever the SQL asks for.
    assert usage.telemetry_by_day(store_of("acme"), "devleaps", first, today) == {}


def test_work_board_sql_runs_against_clickhouse() -> None:
    """TEMPA-036: the work board views and queries on real ClickHouse, for a session with Claude Code events
    and the CLI's work events. The repo's profile turns on tool details, so the item keeps its title
    (#648). The item log shows a model error with its HTTP status code, which ingest keeps."""
    assert CLICKHOUSE_URL
    run = uuid.uuid4().hex[:12]
    session, key = f"it-work-{run}", f"Devleaps/shop#{int(run[:6], 16)}"
    stored = key.lower()  # the work_events view keeps repo keys in lower case (TEMPA-049)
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
    claims = s.claims(f"it-work-device-{run}", tool_details=True)
    headers = {"Authorization": f"Bearer {s.token(claims)}"} | PROTO
    for message in (
        s.claude_code_logs(session, EMAIL),
        s.work_logs(session, key),
        s.claude_code_error_logs(session, EMAIL),
    ):
        assert (
            client.post("/v1/otlp/v1/logs", content=message.SerializeToString(), headers=headers).status_code
            == 200
        )

    def arrived() -> bool:
        rows = query("SELECT count() AS n FROM work_events WHERE session_id = {s:String}", s=session)
        return int(rows[0]["n"]) >= 3

    eventually(arrived)
    ch = store_of("devleaps")
    principal = Principal(user_id=uuid.uuid4(), tenant_id="devleaps", email="lead@example.com")
    namer = work_board.Namer(None, settings, principal, None, "", datetime.now(UTC))  # type: ignore[arg-type]
    nl = [("devleaps", "opco-nl")]

    now = [r for r in work_board.now_rows(ch, namer, nl, own_only=False) if r["session"] == session]
    assert len(now) == 1
    assert now[0]["item"]["key"] == stored and now[0]["step"] == {"step": "deliver", "sub_step": "merged"}
    assert now[0]["person"] is None and now[0]["team"] == "team-platform"
    assert work_board.now_rows(ch, namer, [("devleaps", "opco-sr")], own_only=False) == []

    start, end = datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(minutes=5)
    delivered = [
        r
        for r in work_board.delivered_rows(ch, namer, nl, start, end, own_only=False)
        if r["item"]["key"] == stored
    ]
    assert len(delivered) == 1
    row = delivered[0]
    assert row["item"]["title"] == "Integration item" and row["people"] == [] and row["others"] == 1
    assert [st["step"] for st in row["steps"]] == ["develop", "deliver"]
    assert 200 <= row["seconds_to_deliver"] <= 330 and row["sessions"] == 1

    # TEMPA-047: the same item on the kanban, in the deliver column, with its session live.
    items = [
        r
        for r in work_board.item_rows(ch, namer, nl, start, end, own_only=False)
        if r["item"]["key"] == stored
    ]
    assert len(items) == 1
    card = items[0]
    assert card["column"] == "deliver" and card["step"] == {"step": "deliver", "sub_step": "merged"}
    assert card["live"] is True and card["sessions"] == 1 and card["others"] == 1
    assert work_board.item_rows(ch, namer, [("devleaps", "opco-sr")], start, end, own_only=False) == []

    # TEMPA-049: the item's log, asked for in the case of the URL, with its steps and decisions.
    log = work_board.item_log(ch, namer, nl, key, own_only=False)
    assert log is not None and log["item"]["key"] == stored
    assert log["delivered_at"] is not None and [st["step"] for st in log["steps"]] == ["develop", "deliver"]
    assert {e["kind"] for e in log["events"]} >= {"item", "step", "error"}
    errors = [e for e in log["events"] if e["kind"] == "error"]
    assert [(e["model"], e["status_code"]) for e in errors] == [("claude-opus-5-5", "529")]
    assert work_board.item_log(ch, namer, [("devleaps", "opco-sr")], key, own_only=False) is None


def logs_of(session: str) -> dict[str, dict[str, str]]:
    """A session's log records (`session.id`, or Codex's `conversation.id`) by event name: the attributes."""
    rows = query(
        "SELECT LogAttributes FROM otel_logs "
        "WHERE LogAttributes['session.id'] = {s:String} OR LogAttributes['conversation.id'] = {s:String}",
        s=session,
    )
    return {r["LogAttributes"]["event.name"]: r["LogAttributes"] for r in rows}


def test_the_six_fields_reach_clickhouse_only_as_decided() -> None:
    """#648 through ingest, the collector and ClickHouse: the repo's remote is a code per tenant; a work
    item's title, URL and branch and an agent's error message arrive only where the repo's profile turns on
    tool details, a yes or no in `error` either way; Codex's MCP servers by name only. The collector's
    backstop drops the same for a write that bypasses ingest, and the work board shows an item without a
    title."""
    run = uuid.uuid4().hex[:12]
    off, on, acme, direct = (f"it-six-{name}-{run}" for name in ("off", "on", "acme", "direct"))
    key = f"Devleaps/shop#{int(run[:6], 16)}"
    servers = "tempa, https://mcp.example.com/sse, npx -y @acme/server"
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

    def send(session: str, claims: TelemetryClaims) -> None:
        headers = {"Authorization": f"Bearer {s.token(claims)}"} | PROTO
        for message in (
            s.drift_logs(session),
            s.work_logs(session, key),
            s.claude_code_error_logs(session, EMAIL),
            s.antigravity_logs(session),
            s.codex_start_logs(session, servers),
        ):
            response = client.post("/v1/otlp/v1/logs", content=message.SerializeToString(), headers=headers)
            assert response.status_code == 200, response.text

    send(off, s.claims(f"it-six-off-device-{run}"))
    send(on, s.claims(f"it-six-on-device-{run}", tool_details=True))
    send(acme, s.claims(f"it-six-acme-device-{run}", tenant="acme"))
    # Stamped-looking but straight to the collector: its backstop drops the message, title, URL and branch.
    collector_auth = PROTO | {"Authorization": f"Bearer {COLLECTOR_TOKEN}"}
    for message in (
        s.work_logs(direct, key),
        s.claude_code_error_logs(direct, EMAIL),
        s.antigravity_logs(direct),
    ):
        response = httpx.post(
            f"{COLLECTOR_URL}/v1/logs", content=message.SerializeToString(), headers=collector_auth
        )
        assert response.is_success, response.text

    eventually(
        lambda: all(len(logs_of(session)) >= 13 for session in (off, on, acme)) and len(logs_of(direct)) >= 11
    )
    dumped = json.dumps([logs_of(session) for session in (off, on, acme, direct)])
    assert "mcp.example.com" not in dumped and "npx" not in dumped

    # repo: a code, the same within a tenant, another in another tenant; the remote is nowhere.
    codes = {session: logs_of(session)["render.drift"]["repo"] for session in (off, on, acme)}
    assert codes[off] == codes[on] == pseudonymise(SALT, s.REMOTE)
    assert codes[acme] == pseudonymise(tenant_salt(s.PSEUDONYM_SECRET, "acme"), s.REMOTE) != codes[off]
    assert s.REMOTE not in dumped

    for session in (off, on):
        assert logs_of(session)["codex.conversation_starts"]["mcp_servers"] == "tempa"

    for session in (off, direct):
        events = logs_of(session)
        assert {"title", "url", "branch"} & set(events["work.item"]) == set()
        assert events["work.item"]["key"] == key
        assert "error" not in events["api_error"] and "error" not in events["tool_result"]
        assert events["api_error"]["status_code"] == "529"  # a number, kept without tool details
        assert (events["hook.tool_result"]["error"], events["hook.turn_end"]["error"]) == ("true", "false")
    assert s.SECRET_ERROR not in json.dumps([logs_of(off), logs_of(direct)])

    opted_in = logs_of(on)
    assert opted_in["work.item"]["title"] == "Integration item"
    assert opted_in["work.item"]["branch"] == "292-integration-item"
    assert opted_in["work.item"]["url"].startswith("https://github.com/Devleaps/shop/issues/")
    assert opted_in["api_error"]["error"] == s.SECRET_ERROR
    assert opted_in["hook.tool_result"]["error"] == "true"

    # The work board degrades where tool details are off: the item by its key, no title, link or branch.
    principal = Principal(user_id=uuid.uuid4(), tenant_id="devleaps", email="lead@example.com")
    namer = work_board.Namer(None, settings, principal, None, "", datetime.now(UTC))  # type: ignore[arg-type]
    rows = {
        r["session"]: r
        for r in work_board.now_rows(store_of("devleaps"), namer, [("devleaps", "opco-nl")], own_only=False)
    }
    assert rows[off]["item"] == {"key": key.lower(), "url": None, "title": None, "tracker": "github"}
    assert rows[off]["branch"] is None and rows[off]["step"] == {"step": "deliver", "sub_step": "merged"}
    assert rows[on]["item"]["title"] == "Integration item" and rows[on]["branch"] == "292-integration-item"


def test_my_decisions_sql_runs_against_clickhouse() -> None:
    """TEMPA-259: My decisions on real ClickHouse, as the tenant-bound reader: the CLI's deny with its reason
    where the repo opted in to tool details and without it elsewhere, the same id as the decision log view
    gives it, and nobody else's rows."""
    run = uuid.uuid4().hex[:12]
    me, other = uuid.uuid4(), uuid.uuid4()
    plain = f"it-mine-plain-{run}"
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
    sessions = {me: f"it-mine-{run}", other: f"it-theirs-{run}"}
    sends = [(me, sessions[me], True), (other, sessions[other], True), (me, plain, False)]
    for user, session, tool_details in sends:
        claims = s.claims(f"it-dec-{run}-{user.hex[:6]}", tool_details=tool_details)
        claims = claims.model_copy(update={"user": str(user)})
        headers = {"Authorization": f"Bearer {s.token(claims)}"} | PROTO
        message = s.tempa_logs(session, harness="codex", reason="force pushes are blocked")
        response = client.post("/v1/otlp/v1/logs", content=message.SerializeToString(), headers=headers)
        assert response.status_code == 200, response.text

    def arrived() -> bool:
        rows = query(
            "SELECT count() AS n FROM tool_decisions WHERE session_id IN {s:Array(String)}",
            s=str([*sessions.values(), plain]),
        )
        return int(rows[0]["n"]) >= 3

    eventually(arrived)
    principal = Principal(user_id=me, tenant_id="devleaps", email="dev@example.com")
    start, end = datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(minutes=5)
    mine = exception_requests.own_decisions(store_of("devleaps"), settings, principal, start, end)
    assert sorted(d["session"] for d in mine) == sorted([sessions[me], plain])
    by_session = {d["session"]: d for d in mine}
    # Without the repo's tool-detail opt-in ingest drops the reason; the words from the policy ids stay.
    assert by_session[plain]["policy_reason"] is None and by_session[plain]["reason"]
    decision = by_session[sessions[me]]
    assert decision | {"id": "x", "at": "x"} == {
        "id": "x",
        "at": "x",
        "tool": "Bash",
        "decision": "deny",
        "policy_ids": ["no-force-push", "no-secrets"],
        "node": "team-platform",
        "team": "team-platform",
        "harness": "codex",
        "session": sessions[me],
        "policy_reason": "force pushes are blocked",
        "exception": True,
        "reason": "Your team's no-force-push and no-secrets policies denied this call.",
    }
    [logged] = query(
        "SELECT toString(toDateTime64(ts, 6, 'UTC')) AS at, session_id, tool_name, policy_ids "
        "FROM tool_decisions WHERE session_id = {s:String} AND origin = 'tempa'",
        s=sessions[me],
    )
    assert decision["id"] == exception_requests.decision_id(logged)


PUBLIC_PAGE = Path(__file__).resolve().parents[3] / "web" / "src" / "lib" / "collected.json"
"""The fields the public page "What Tempa collects" lists (TEMPA-292)."""
ATTRIBUTE_COLUMNS = {
    "otel_logs": ("ResourceAttributes", "ScopeAttributes", "LogAttributes"),
    "otel_metrics_sum": ("ResourceAttributes", "ScopeAttributes", "Attributes"),
    "otel_metrics_histogram": ("ResourceAttributes", "ScopeAttributes", "Attributes"),
    # The exporter's span table has no scope attributes.
    "otel_traces": ("ResourceAttributes", "SpanAttributes"),
}


def test_every_attribute_in_clickhouse_is_on_the_public_page(ids: dict[str, str]) -> None:
    """TEMPA-292: what this run's samples left in ClickHouse, after ingest and the collector, is on the public
    page. A new attribute that reaches ClickHouse fails here until web/src/lib/collected.json lists it."""
    page = json.loads(PUBLIC_PAGE.read_text())
    listed = {field["key"] for group in page["groups"] for field in group["fields"]}
    devices = [ids["device"], ids["optin_device"], ids["acme_device"]]
    found: set[str] = set()
    for table, columns in ATTRIBUTE_COLUMNS.items():
        keys = ", ".join(f"mapKeys({column})" for column in columns)
        rows = query(
            f"SELECT DISTINCT arrayJoin(arrayConcat({keys})) AS key FROM {table} "
            "WHERE ResourceAttributes['tempa.device'] IN {d:Array(String)}",
            d=str(devices),
        )
        found |= {row["key"] for row in rows}
    assert {"tempa.user", "user.email", "prompt", "gen_ai.conversation.id"} <= found
    assert sorted(found - listed) == []
