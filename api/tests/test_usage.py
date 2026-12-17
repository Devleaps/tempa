"""Usage metering per tenant (TEMPA-072): decide calls counted per pseudonym, telemetry from ClickHouse, the
daily rows, idempotent re-runs, and who may read them."""

import json
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, Base, DecideTally, UsageDaily, User
from tempa_api.db.rls import bind_tenant
from tempa_api.routes.kpis import get_telemetry_store
from tempa_api.services import usage
from tempa_api.services.usage import DayActivity, UsageError
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tests import telemetry_samples as s
from tests.auth_helpers import ACME_ENTRA_TENANT, auth, entra_token
from tests.test_lifecycle import ACME_DEV, ACME_OWNER, HOME_OWNER, OPERATOR
from tests.test_lifecycle import world as world  # noqa: F401 (devleaps and acme, the operator configured)
from tests.test_mcp_server import call as mcp_call
from tests.test_policy_engine import event

D1, D2, D3 = date(2026, 10, 30), date(2026, 10, 31), date(2026, 11, 1)


def day(events: int = 0, calls: int = 0, people: tuple[str, ...] = ()) -> DayActivity:
    return DayActivity(events=events, calls=calls, people=frozenset(people))


# --- pure: what a day counts --------------------------------------------------------------------------------


def test_a_person_with_telemetry_and_decide_calls_counts_once() -> None:
    merged = usage.merge({D1: day(events=10, people=("ann", "bob"))}, {D1: day(calls=3, people=("ann",))})
    assert merged == {D1: day(events=10, calls=3, people=("ann", "bob"))}
    assert usage.daily_usage(merged, D1, D1)[D1] == {
        "active_developers": 2,
        "active_developers_month": 2,
        "telemetry_events": 10,
        "decide_calls": 3,
    }


def test_the_month_counts_distinct_people_since_the_first_and_starts_again_next_month() -> None:
    activity = {
        date(2026, 10, 1): day(people=("ann",)),
        D1: day(people=("ann", "bob")),
        D2: day(people=("cid",)),
        D3: day(people=("ann",)),
    }
    result = usage.daily_usage(activity, D1, D3)
    assert [result[d]["active_developers"] for d in (D1, D2, D3)] == [2, 1, 1]
    # From the 1st of October (before the range) up to each day; November starts again.
    assert [result[d]["active_developers_month"] for d in (D1, D2, D3)] == [2, 3, 1]


def test_a_day_without_activity_is_metered_as_zero() -> None:
    assert usage.daily_usage({}, D2, D2) == {
        D2: {"active_developers": 0, "active_developers_month": 0, "telemetry_events": 0, "decide_calls": 0}
    }


def test_the_range_defaults_to_this_month_and_is_limited() -> None:
    assert usage.check_range(None, None, now=date(2026, 11, 17)) == (date(2026, 11, 1), date(2026, 11, 17))
    assert usage.check_range(None, D2) == (date(2026, 10, 1), D2)
    with pytest.raises(UsageError, match="after"):
        usage.check_range(D3, D2)
    with pytest.raises(UsageError, match="400 days"):
        usage.check_range(D3 - timedelta(days=400), D3)


def test_without_the_telemetry_secret_a_person_is_still_a_hash_never_the_id() -> None:
    settings = Settings(telemetry_pseudonym_secret=None)
    user = str(uuid.uuid4())
    pseudonym = usage.usage_pseudonym(settings, "acme", user)
    assert len(pseudonym) == 32 and user not in pseudonym
    assert pseudonym != usage.usage_pseudonym(settings, "devleaps", user)


# --- decide calls -------------------------------------------------------------------------------------------


def decide(client: TestClient, token: str) -> None:
    body = event("Bash", {"command": "git status"}).model_dump(mode="json")
    response = client.post("/v1/decide", json=body, headers=auth(token))
    assert response.status_code == 200, response.text


def acme_dev_pseudonym(db: Session) -> str:
    user = db.scalar(select(User).where(User.tenant_id == "acme", User.email == "dev@acme.example"))
    assert user is not None
    return pseudonymise(tenant_salt(s.PSEUDONYM_SECRET, "acme"), str(user.id))


def test_decide_calls_are_counted_per_day_under_the_telemetry_pseudonym(
    client: TestClient, world: dict[str, Any], db: Session
) -> None:
    for _ in range(3):
        decide(client, world["devices"]["acme"])
    db.expire_all()
    [tally] = db.scalars(select(DecideTally)).all()
    assert (tally.tenant_id, tally.day, tally.calls) == ("acme", datetime.now(UTC).date(), 3)
    # The same pseudonym telemetry stamps as `tempa.user`, so a person with both counts once.
    assert tally.user_hash == acme_dev_pseudonym(db)
    assert "acme.example" not in tally.user_hash


def test_a_decide_call_keeps_no_trace_of_the_tool_input_or_cwd(
    client: TestClient, world: dict[str, Any], db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """#590: /decide needs the full tool input and cwd to evaluate policies, whatever `log_tool_details` says.
    It evaluates them in memory and stores only a call count: no table and no log line holds them."""
    secret_command, secret_dir = "cat zz-test-usage-secret-plan.txt", "/home/dev/zz-test-usage-private-repo"
    body = event("Bash", {"command": secret_command}).model_dump(mode="json") | {"cwd": secret_dir}
    with caplog.at_level(logging.DEBUG):
        response = client.post("/v1/decide", json=body, headers=auth(world["devices"]["acme"]))
    assert response.status_code == 200, response.text
    assert "zz-test-usage" not in caplog.text
    db.expire_all()
    for table in Base.metadata.sorted_tables:
        for row in db.execute(select(table)).all():
            assert "zz-test-usage" not in str(row), table.name
    assert db.scalars(select(DecideTally.calls)).all() == [1]


def test_a_decide_call_is_answered_when_it_cannot_be_counted(
    client: TestClient, world: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise SQLAlchemyError("the database is down")

    monkeypatch.setattr(usage, "insert", broken)
    decide(client, world["devices"]["acme"])
    assert db.scalars(select(DecideTally)).all() == []


# --- the job ------------------------------------------------------------------------------------------------


class FakeClickHouse:
    """A tenant-bound reader answering the usage query with fixed rows."""

    def __init__(self, tenant: str, rows: dict[str, list[dict[str, Any]]], fail: bool = False) -> None:
        self.tenant, self.rows, self.fail = tenant, rows, fail
        self.queries: list[dict[str, str]] = []

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        if self.fail:
            raise httpx.ConnectError("clickhouse is down")
        assert params["tenant"] == self.tenant
        self.queries.append(params)
        return [
            r for r in self.rows.get(self.tenant, []) if params["first"] <= str(r["day"]) <= params["last"]
        ]


def factory(rows: dict[str, list[dict[str, Any]]], fail: bool = False) -> ClickHouseStore:
    return ClickHouseStore(lambda tenant: FakeClickHouse(tenant, rows, fail))


def stored(db: Session, tenant: str = "acme") -> dict[tuple[str, str], int]:
    db.expire_all()
    rows = db.scalars(select(UsageDaily).where(UsageDaily.tenant_id == tenant)).all()
    return {(r.day.isoformat(), r.metric): r.value for r in rows}


def tally(db: Session, tenant: str, on: date, user_hash: str, calls: int) -> None:
    db.add(DecideTally(tenant_id=tenant, day=on, user_hash=user_hash, calls=calls))
    db.commit()


TELEMETRY = {
    # ClickHouse quotes 64-bit integers in JSON.
    "acme": [
        {"day": "2026-10-31", "records": "120", "people": ["p-ann", "p-bob"]},
        {"day": "2026-11-01", "records": "7", "people": ["p-ann"]},
    ],
    "devleaps": [{"day": "2026-11-01", "records": "5", "people": ["p-zed"]}],
}


def test_metering_combines_telemetry_and_decide_calls_per_tenant(
    world: dict[str, Any], db: Session, settings: Settings
) -> None:
    tally(db, "acme", D2, "p-ann", 4)
    tally(db, "acme", D2, "p-cid", 1)
    outcomes = usage.meter_everywhere(settings, D2, D3, factory(TELEMETRY))
    assert {o.tenant: (o.days, o.telemetry, o.error) for o in outcomes} == {
        "acme": (2, True, None),
        "devleaps": (2, True, None),
    }
    assert stored(db) == {
        ("2026-10-31", "active_developers"): 3,  # ann (both), bob (telemetry), cid (decide)
        ("2026-10-31", "active_developers_month"): 3,
        ("2026-10-31", "telemetry_events"): 120,
        ("2026-10-31", "decide_calls"): 5,
        ("2026-11-01", "active_developers"): 1,
        ("2026-11-01", "active_developers_month"): 1,
        ("2026-11-01", "telemetry_events"): 7,
        ("2026-11-01", "decide_calls"): 0,
    }
    assert stored(db, "devleaps")[("2026-11-01", "active_developers")] == 1


def test_metering_a_day_again_replaces_it_and_never_counts_twice(
    world: dict[str, Any], db: Session, settings: Settings
) -> None:
    tally(db, "acme", D2, "p-ann", 4)
    usage.meter_everywhere(settings, D2, D2, factory(TELEMETRY), only="acme")
    first = stored(db)
    usage.meter_everywhere(settings, D2, D2, factory(TELEMETRY), only="acme")
    assert stored(db) == first
    # More calls arrived: the day is recomputed from its source, not added to.
    db.execute(update(DecideTally).values(calls=6))
    db.commit()
    usage.meter_everywhere(settings, D2, D2, factory(TELEMETRY), only="acme")
    assert stored(db)[("2026-10-31", "decide_calls")] == 6


def test_the_month_reads_telemetry_from_the_first_of_the_month(
    world: dict[str, Any], owner_engine: Engine
) -> None:
    fake = FakeClickHouse("acme", TELEMETRY)
    with Session(owner_engine, expire_on_commit=False) as session:
        bind_tenant(session, "acme")
        usage.meter_tenant(session, "acme", D2, D2, ClickHouseStore(lambda _: fake))
    assert fake.queries == [{"tenant": "acme", "first": "2026-10-01", "last": "2026-10-31"}]


def test_a_clickhouse_failure_keeps_the_stored_days(
    world: dict[str, Any], db: Session, settings: Settings
) -> None:
    usage.meter_everywhere(settings, D2, D2, factory(TELEMETRY), only="acme")
    before = stored(db)
    [outcome] = usage.meter_everywhere(settings, D2, D2, factory(TELEMETRY, fail=True), only="acme")
    assert outcome.error == "telemetry store: ConnectError" and outcome.days == 0
    assert stored(db) == before


def test_without_clickhouse_the_decide_calls_are_metered_alone(
    world: dict[str, Any], db: Session, settings: Settings
) -> None:
    tally(db, "acme", D2, "p-ann", 2)
    [outcome] = usage.meter_everywhere(settings, D2, D2, None, only="acme")
    assert (outcome.telemetry, outcome.error) == (False, None)
    assert stored(db)[("2026-10-31", "active_developers")] == 1
    assert stored(db)[("2026-10-31", "telemetry_events")] == 0


def test_old_decide_calls_are_deleted_after_the_retention(
    world: dict[str, Any], db: Session, settings: Settings
) -> None:
    old = usage.today() - timedelta(days=usage.TALLY_RETENTION_DAYS + 1)
    tally(db, "acme", old, "p-old", 1)
    tally(db, "acme", usage.today(), "p-new", 1)
    usage.meter_everywhere(settings, usage.today(), usage.today(), None, only="acme")
    db.expire_all()
    assert [t.user_hash for t in db.scalars(select(DecideTally))] == ["p-new"]


def test_the_billing_read_is_the_months_last_metered_day(
    world: dict[str, Any], db: Session, settings: Settings
) -> None:
    assert usage.month_active_developers(db, "acme", D2) is None
    tally(db, "acme", date(2026, 10, 2), "p-ann", 1)
    tally(db, "acme", D2, "p-bob", 1)
    usage.meter_everywhere(settings, date(2026, 10, 1), D3, None, only="acme")
    assert usage.month_active_developers(db, "acme", date(2026, 10, 15)) == 2
    assert usage.month_active_developers(db, "acme", D3) == 0


# --- the API ------------------------------------------------------------------------------------------------


def metered(db: Session, settings: Settings) -> None:
    tally(db, "acme", D2, "p-ann", 4)
    usage.meter_everywhere(settings, D2, D3, factory(TELEMETRY))


def test_a_platform_owner_reads_their_own_tenants_usage(
    client: TestClient, world: dict[str, Any], db: Session, settings: Settings
) -> None:
    metered(db, settings)
    response = client.get("/v1/tenant/usage?from=2026-10-31&to=2026-11-01", headers=ACME_OWNER)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tenant"] == "acme" and body["timezone"] == "UTC"
    assert [
        (d["day"], d["active_developers"], d["telemetry_events"], d["decide_calls"]) for d in body["days"]
    ] == [
        ("2026-10-31", 2, 120, 4),
        ("2026-11-01", 1, 7, 0),
    ]
    assert body["totals"] == {
        "telemetry_events": 127,
        "decide_calls": 4,
        "active_developers_peak": 2,
        "metered_days": 2,
    }
    assert body["months"] == [
        {"month": "2026-10", "active_developers": 2, "since": "2026-10-01", "through": "2026-10-31"},
        {"month": "2026-11", "active_developers": 1, "since": "2026-11-01", "through": "2026-11-01"},
    ]
    # Counts only: no pseudonym, no address.
    assert "p-ann" not in response.text and "@" not in response.text
    home = client.get("/v1/tenant/usage?from=2026-10-31&to=2026-11-01", headers=HOME_OWNER).json()
    assert home["tenant"] == "devleaps" and [d["telemetry_events"] for d in home["days"]] == [0, 5]


@pytest.mark.parametrize(
    "query, status",
    [("from=2026-11-02&to=2026-11-01", 400), ("from=2025-01-01&to=2026-11-01", 400), ("from=nope", 422)],
)
def test_a_bad_range_is_refused(client: TestClient, world: dict[str, Any], query: str, status: int) -> None:
    assert client.get(f"/v1/tenant/usage?{query}", headers=ACME_OWNER).status_code == status
    assert client.get(f"/v1/operator/usage?{query}", headers=OPERATOR).status_code == status


def test_only_platform_owners_read_a_tenants_usage(client: TestClient, world: dict[str, Any]) -> None:
    assert client.get("/v1/tenant/usage").status_code == 401
    assert client.get("/v1/tenant/usage", headers=ACME_DEV).status_code == 403
    device = {"Authorization": f"Bearer {world['devices']['acme']}"}
    assert client.get("/v1/tenant/usage", headers=device).status_code == 403


def test_the_operators_see_every_tenant(
    client: TestClient, world: dict[str, Any], db: Session, settings: Settings
) -> None:
    metered(db, settings)
    response = client.get("/v1/operator/usage?from=2026-10-31&to=2026-11-01", headers=OPERATOR)
    assert response.status_code == 200, response.text
    tenants = {t["tenant"]: t for t in response.json()["tenants"]}
    assert set(tenants) == {"acme", "devleaps"}
    assert tenants["acme"]["totals"]["telemetry_events"] == 127
    assert tenants["devleaps"]["months"][-1]["active_developers"] == 1
    assert "p-ann" not in response.text


@pytest.mark.parametrize("headers", [ACME_OWNER, HOME_OWNER, ACME_DEV])
def test_everyone_else_is_refused_the_operators_usage(
    client: TestClient, world: dict[str, Any], db: Session, headers: dict[str, str]
) -> None:
    assert client.get("/v1/operator/usage", headers=headers).status_code == 403
    assert client.post("/v1/operator/usage/run", headers=headers).status_code == 403
    assert db.scalars(select(UsageDaily)).all() == []


def test_an_operator_meters_a_range_again_and_it_is_audited(
    client: TestClient, app: FastAPI, world: dict[str, Any], db: Session
) -> None:
    app.dependency_overrides[get_telemetry_store] = lambda: factory(TELEMETRY)
    response = client.post(
        "/v1/operator/usage/run?from=2026-10-31&to=2026-11-01&tenant=acme", headers=OPERATOR
    )
    assert response.status_code == 200, response.text
    assert response.json()["tenants"] == [{"tenant": "acme", "days": 2, "telemetry": True, "error": None}]
    assert stored(db)[("2026-10-31", "telemetry_events")] == 120
    assert stored(db, "devleaps") == {}
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "usage.meter")).all()
    assert entry.tenant_id == "devleaps" and entry.target == "acme"
    assert entry.details == {"from": "2026-10-31", "to": "2026-11-01", "tenants": 1, "failed": []}
    unknown = client.post("/v1/operator/usage/run?tenant=nope", headers=OPERATOR)
    assert unknown.status_code == 404


def test_mcp_usage_tools(client: TestClient, world: dict[str, Any], db: Session, settings: Settings) -> None:
    metered(db, settings)
    owner = entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT)
    ok, body = mcp_call(client, owner, "get_tenant_usage", start="2026-10-31", end="2026-11-01")
    assert ok and body["totals"]["decide_calls"] == 4
    ok, text = mcp_call(client, owner, "list_usage")
    assert not ok and "403" in text
    ok, body = mcp_call(client, entra_token("ops@example.com", []), "list_usage", start="2026-11-01")
    assert ok and {t["tenant"] for t in body["tenants"]} == {"acme", "devleaps"}
    assert json.dumps(body).count("p-ann") == 0
