"""KPI API with node scoping (TEMPA-024)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tempa_api import kpis
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, User
from tempa_api.routes.kpis import get_telemetry_store
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tempa_api.telemetry_store.clickhouse import client as ch
from tests.auth_helpers import auth, entra_token

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
DEV = entra_token("dev@example.com", ["grp-platform"])


class FakeClickHouse:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        self.calls.append((sql, params))
        if "GROUP BY team, harness" in sql:
            row = {
                "active_developers": "2",
                "sessions": "4",
                "prompts": "9",
                "tokens": "1500.0",
                "decisions_allow": "7",
                "decisions_ask": "1",
            }
            return [
                {
                    "team": "team-platform",
                    "harness": "claude-code",
                    "cost_usd": "1.23456",
                    "policy_denials": "1",
                    "decisions_deny": "1",
                    "agent_turns": "0",
                    "nano_aiu": "0",
                }
                | row,
                {
                    "team": "team-platform",
                    "harness": "copilot",
                    "cost_usd": "0",
                    "policy_denials": "2",
                    "decisions_deny": "2",
                    "agent_turns": "3",
                    "nano_aiu": "7500000000",
                }
                | row,
                # Copilot without exported agent turns: its AI units are unknown, not zero.
                {
                    "team": "team-data",
                    "harness": "copilot",
                    "cost_usd": "0",
                    "policy_denials": "0",
                    "decisions_deny": "0",
                    "agent_turns": "0",
                    "nano_aiu": "0",
                }
                | row,
            ]
        if "policy_id" in sql:
            return [{"team": "team-platform", "policy_id": "universal", "decision": "deny", "decisions": "3"}]
        return [{"team": "team-platform", "week": "2026-10-12", "active_developers": "1", "sessions": "5"}]


@pytest.fixture
def clickhouse(app: FastAPI) -> FakeClickHouse:
    fake = FakeClickHouse()
    app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: fake)
    return fake


def login(
    client: TestClient,
    db: Session,
    email: str,
    groups: list[str],
    version: str | None,
    seen_days: float,
    account: str | None = None,
    attested: bool = False,
) -> None:
    me = client.get("/v1/me", headers=auth(entra_token(email, groups))).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    db.add(
        Device(
            user_id=user.id,
            profile_version=version,
            last_seen_at=datetime.now(UTC) - timedelta(days=seen_days),
            account_kind=account,
            training_attested_at=datetime.now(UTC) if attested else None,
        )
    )
    db.commit()


@pytest.fixture
def fleet(client: TestClient, db: Session, published: ConfigVersion) -> None:
    login(client, db, "a@example.com", ["grp-platform"], "fixture1", 0.1, "team_or_enterprise")  # in sync
    login(client, db, "b@example.com", ["grp-platform"], "old", 1, "unknown", attested=True)  # out of date
    login(client, db, "c@example.com", ["grp-platform"], "fixture1", 10, "unknown")  # stale: not enrolled
    login(client, db, "d@example.com", ["grp-data"], "fixture1", 0.1)  # an older CLI: no kind
    client.get("/v1/me", headers=auth(entra_token("e@example.com", ["grp-data"])))  # no device


def kpi(client: TestClient, token: str, name: str, **params: str) -> Any:
    return client.get(f"/v1/kpis/{name}", headers=auth(token), params=params)


# --- scoping logic --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("viewer", "requested", "expected"),
    [
        ([("t",)], ("t", "a"), [("t", "a")]),
        ([("t", "a")], ("t", "a", "x"), [("t", "a", "x")]),
        ([("t", "a", "x"), ("t", "b")], ("t",), [("t", "a", "x"), ("t", "b")]),
        ([("t", "a")], ("t", "a"), [("t", "a")]),
    ],
)
def test_kpi_scopes(
    viewer: list[tuple[str, ...]], requested: tuple[str, ...], expected: list[tuple[str, ...]]
) -> None:
    assert kpis.kpi_scopes(viewer, requested) == expected


def test_kpi_scopes_never_leave_the_viewer() -> None:
    with pytest.raises(kpis.OutOfScope):
        kpis.kpi_scopes([("t", "a")], ("t", "b"))


def test_sql_is_versioned_in_api_kpis() -> None:
    assert set(kpis.kpi_defs()) == {
        "enrolment",
        "account_kinds",
        "active_use",
        "policy_decisions",
        "harness_use",
    }
    assert {d.engine for d in kpis.kpi_defs().values()} == {"postgres", "telemetry"}


def test_clickhouse_parameters() -> None:
    assert ch.ch_array(["a.b", "it's"]) == "['a.b','it\\'s']"
    assert ch.ch_datetime(datetime(2026, 10, 17, 12, 30, tzinfo=UTC)) == "2026-10-17 12:30:00"


# --- enrolment (Postgres) ---------------------------------------------------------------------------------


def test_enrolment_and_compliance(client: TestClient, fleet: None) -> None:
    body = kpi(client, OWNER, "enrolment").json()
    assert body["grain"] == "team" and body["live_version"] == "fixture1"
    assert body["rows"] == [
        {
            "team": "team-data",
            "developers": 2,
            "enrolled": 1,
            "in_sync": 1,
            "enrolment_rate": 0.5,
            "compliance_rate": 1.0,
        },
        {
            "team": "team-platform",
            "developers": 3,
            "enrolled": 2,
            "in_sync": 1,
            "enrolment_rate": 0.6667,
            "compliance_rate": 0.5,
        },
    ]


def test_team_lead_only_sees_their_team(client: TestClient, fleet: None) -> None:
    body = kpi(client, LEAD, "enrolment").json()  # asks for the tenant, gets their own subtree
    assert body["scopes"] == ["devleaps.opco-nl.dept-delivery.team-platform"]
    assert [r["team"] for r in body["rows"]] == ["team-platform"]
    assert kpi(client, LEAD, "enrolment", node="team-data").status_code == 403
    assert kpi(client, LEAD, "enrolment", node="opco-sr").status_code == 403


def test_node_filter(client: TestClient, fleet: None) -> None:
    rows = kpi(client, NL_ADMIN, "enrolment", node="team-data").json()["rows"]
    assert [r["team"] for r in rows] == ["team-data"]


def test_account_kinds_counts_enrolled_devices_per_team_and_kind(client: TestClient, fleet: None) -> None:
    body = kpi(client, OWNER, "account_kinds").json()
    assert body["title"] == "Claude account kinds" and body["grain"] == "team"
    assert body["rows"] == [
        {"team": "team-data", "account_kind": "unreported", "devices": 1, "attested": 0},
        {"team": "team-platform", "account_kind": "team_or_enterprise", "devices": 1, "attested": 0},
        {"team": "team-platform", "account_kind": "unknown", "devices": 1, "attested": 1},
    ]


def test_account_kinds_stay_in_the_viewers_subtree(client: TestClient, fleet: None) -> None:
    body = kpi(client, LEAD, "account_kinds").json()
    assert {r["team"] for r in body["rows"]} == {"team-platform"}
    assert kpi(client, LEAD, "account_kinds", node="team-data").status_code == 403
    assert kpi(client, DEV, "account_kinds").status_code == 403


def test_rows_never_identify_individuals(client: TestClient, fleet: None, clickhouse: FakeClickHouse) -> None:
    for name in ("enrolment", "account_kinds", "active_use", "policy_decisions", "harness_use"):
        for row in kpi(client, OWNER, name).json()["rows"]:
            assert not {"user", "email", "user_id", "user_hash", "device"} & set(row)


def test_developers_have_no_kpi_access(client: TestClient, fleet: None) -> None:
    assert kpi(client, DEV, "enrolment").status_code == 403


# --- ClickHouse KPIs --------------------------------------------------------------------------------------


def test_active_use_adds_the_viewers_subtree(
    client: TestClient, fleet: None, clickhouse: FakeClickHouse
) -> None:
    body = kpi(
        client, LEAD, "active_use", **{"from": "2026-10-01T00:00:00Z", "to": "2026-10-15T00:00:00Z"}
    ).json()
    sql, params = clickhouse.calls[-1]
    assert "FROM sessions_rollup_since(since = {from:DateTime} - INTERVAL 1 DAY)" in sql
    assert params["paths"] == "['devleaps.opco-nl.dept-delivery.team-platform']"
    assert (params["tenant"], params["from"], params["to"]) == (
        "devleaps",
        "2026-10-01 00:00:00",
        "2026-10-15 00:00:00",
    )
    assert body["rows"] == [
        {
            "team": "team-platform",
            "week": "2026-10-12",
            "active_developers": 1,
            "developers": 3,
            "active_rate": 0.3333,
            "sessions": 5,
        }
    ]


def test_policy_decisions(client: TestClient, fleet: None, clickhouse: FakeClickHouse) -> None:
    body = kpi(client, OWNER, "policy_decisions", node="opco-nl").json()
    assert clickhouse.calls[-1][1]["paths"] == "['devleaps.opco-nl']"
    assert body["rows"] == [
        {"team": "team-platform", "policy": "universal", "decision": "deny", "decisions": 3}
    ]


def test_the_same_days_again_are_answered_from_the_cache(
    client: TestClient, fleet: None, clickhouse: FakeClickHouse
) -> None:
    days = {"from": "2026-10-01T00:00:00Z", "to": "2026-10-15T00:00:00Z"}
    first = kpi(client, OWNER, "active_use", **days).json()
    assert kpi(client, LEAD, "active_use", **days).status_code == 200  # another subtree: its own query
    assert kpi(client, OWNER, "active_use", **days).json()["rows"] == first["rows"]
    assert len(clickhouse.calls) == 2
    kpi(client, OWNER, "active_use", **days | {"to": "2026-10-16T00:00:00Z"})
    assert len(clickhouse.calls) == 3


# --- per harness (TEMPA-136) --------------------------------------------------------------------------------


def test_harness_use_compares_harnesses_and_leaves_unreported_cost_empty(
    client: TestClient, fleet: None, clickhouse: FakeClickHouse
) -> None:
    body = kpi(client, OWNER, "harness_use").json()
    assert body["title"] == "Use per harness" and body["grain"] == "team"
    assert "FROM sessions" in clickhouse.calls[-1][0]
    common = {"active_developers": 2, "sessions": 4, "prompts": 9, "tokens": 1500}
    assert body["rows"] == [
        {
            "team": "team-platform",
            "harness": "claude-code",
            "cost_usd": 1.2346,
            "ai_units": None,
            "policy_denials": 1,
            "decisions": {"allow": 7, "ask": 1, "deny": 1},
        }
        | common,
        # Copilot reports no cost in USD (the capability matrix's telemetry is not native): null, not 0. It
        # reports AI units instead (TEMPA-165), 10^9 nano AIU each (TEMPA-127).
        {
            "team": "team-platform",
            "harness": "copilot",
            "cost_usd": None,
            "ai_units": 7.5,
            "policy_denials": 2,
            "decisions": {"allow": 7, "ask": 1, "deny": 2},
        }
        | common,
        {
            "team": "team-data",
            "harness": "copilot",
            "cost_usd": None,
            "ai_units": None,
            "policy_denials": 0,
            "decisions": {"allow": 7, "ask": 1, "deny": 0},
        }
        | common,
    ]


class AntigravityClickHouse:
    """One Antigravity row per harness_use query: its sessions come from Tempa's hook only."""

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        return [
            {
                "team": "team-platform",
                "harness": "antigravity",
                "active_developers": "1",
                "sessions": "2",
                "prompts": "5",
                "tokens": "0",
                "cost_usd": "0",
                "policy_denials": "1",
                "decisions_allow": "4",
                "decisions_ask": "0",
                "decisions_deny": "1",
                "agent_turns": "0",
                "nano_aiu": "0",
            }
        ]


def test_harness_use_leaves_tokens_empty_where_the_hook_is_the_only_telemetry() -> None:
    """TEMPA-182: Antigravity's sessions and prompts come from Tempa's hook (`telemetry-from-hook`), whose
    payloads carry no tokens: tokens and cost are null, never 0, while sessions and prompts count."""
    start, end = datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 5, tzinfo=UTC)
    [row] = kpis.harness_use(
        ClickHouseStore(lambda _: AntigravityClickHouse()), "devleaps", [("devleaps",)], start, end
    )
    assert (row["harness"], row["sessions"], row["prompts"]) == ("antigravity", 2, 5)
    assert row["tokens"] is None and row["cost_usd"] is None and row["ai_units"] is None
    assert kpis.reports_tokens("codex") and kpis.reports_tokens("unknown")
    assert not kpis.reports_tokens("antigravity")


def test_harness_use_reads_decisions_and_ai_units_from_the_rollups_and_spans(
    client: TestClient, fleet: None, clickhouse: FakeClickHouse
) -> None:
    """TEMPA-127: sessions and Tempa's own decisions (not the harness's permission prompts) from the rollups
    (#674), Copilot's AI units from its spans."""
    kpi(client, OWNER, "harness_use", harness="copilot")
    sql, params = clickhouse.calls[-1]
    assert params["harness"] == "copilot"
    for source in ("FROM sessions_rollup_since", "FROM tempa_decisions_between", "FROM genai_spans"):
        assert source in sql
    assert "decision_events" in sql  # each decision once, not once per policy
    assert "operation = 'invoke_agent'" in sql  # AI units are on the root span and the model call: count once


def test_the_answer_names_the_harness_it_was_filtered_on(
    client: TestClient, fleet: None, clickhouse: FakeClickHouse
) -> None:
    assert kpi(client, OWNER, "harness_use", harness="codex").json()["harness"] == "codex"
    assert kpi(client, OWNER, "active_use").json()["harness"] is None
    assert kpi(client, OWNER, "enrolment").json()["harness"] is None


def test_telemetry_kpis_filter_on_one_harness(
    client: TestClient, fleet: None, clickhouse: FakeClickHouse
) -> None:
    assert kpi(client, OWNER, "active_use", harness="copilot").status_code == 200
    sql, params = clickhouse.calls[-1]
    assert params["harness"] == "copilot" and "{harness:String}" in sql
    assert kpi(client, OWNER, "policy_decisions").status_code == 200
    sql, params = clickhouse.calls[-1]
    assert params["harness"] == "" and "{harness:String}" in sql


def test_the_harness_filter_is_validated(client: TestClient, fleet: None, clickhouse: FakeClickHouse) -> None:
    assert kpi(client, OWNER, "active_use", harness="emacs").status_code == 422
    response = kpi(client, OWNER, "enrolment", harness="copilot")
    assert response.status_code == 422
    assert "telemetry KPIs" in response.json()["detail"]


# --- tenant binding for the row policies (TEMPA-054) --------------------------------------------------------


class Captured:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append(kwargs)
        return httpx.Response(200, json={"data": []}, request=httpx.Request("POST", url))


def test_every_clickhouse_query_carries_the_bound_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = Captured()
    monkeypatch.setattr(ch.HTTP, "post", captured)
    client = ch.ClickHouse("http://ch:8123", "tempa_reader", "pw", "tempa", tenant="acme")
    assert client.query("SELECT 1", {"tenant": "acme"}) == []
    params = captured.calls[0]["params"]
    assert params[ch.TENANT_SETTING] == "acme"
    assert params["param_tenant"] == "acme"  # the SQL filter stays as well
    assert captured.calls[0]["headers"]["X-ClickHouse-User"] == "tempa_reader"


def test_a_reader_without_a_tenant_cannot_exist() -> None:
    with pytest.raises(ValueError):
        ch.ClickHouse("http://ch:8123", "tempa_reader", "pw", "tempa", tenant="")


def test_kpi_reader_is_bound_to_the_callers_tenant(
    client: TestClient, settings: Settings, fleet: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured = Captured()
    monkeypatch.setattr(ch.HTTP, "post", captured)
    settings.clickhouse_url = "http://ch:8123"
    assert kpi(client, LEAD, "active_use").status_code == 200
    assert kpi(client, OWNER, "policy_decisions").status_code == 200
    assert [c["params"][ch.TENANT_SETTING] for c in captured.calls] == ["devleaps", "devleaps"]


def test_a_clickhouse_failure_is_a_generic_503(
    client: TestClient,
    settings: Settings,
    fleet: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEMPA-232: httpx's message names the internal URL and the query parameters; the caller gets neither."""
    url = "http://clickhouse.tempa.svc.cluster.local:8123"

    def refused(*_: Any, **__: Any) -> httpx.Response:
        request = httpx.Request("POST", f"{url}/?param_scopes=secret-scope")
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setattr(ch.HTTP, "post", refused)
    settings.clickhouse_url = url
    for name in ("active_use", "policy_decisions"):
        response = kpi(client, OWNER, name)
        assert response.status_code == 503
        assert response.json() == {"detail": kpis.STORE_UNAVAILABLE}
    assert "ConnectError" in caplog.text and "devleaps" in caplog.text
    work = client.get("/v1/work/now", headers=auth(OWNER))
    assert work.status_code == 503 and "clickhouse" not in work.text and "8123" not in work.text


def test_errors(client: TestClient, fleet: None) -> None:
    assert kpi(client, OWNER, "nope").status_code == 404
    assert kpi(client, OWNER, "enrolment", node="nope").status_code == 404
    assert kpi(client, OWNER, "active_use").status_code == 503  # no ClickHouse configured
    bad = kpi(client, OWNER, "enrolment", **{"from": "2026-10-10T00:00:00Z", "to": "2026-10-01T00:00:00Z"})
    assert bad.status_code == 422
    assert [k["name"] for k in client.get("/v1/kpis", headers=auth(OWNER)).json()["kpis"]] == [
        "account_kinds",
        "active_use",
        "enrolment",
        "harness_use",
        "policy_decisions",
    ]
