"""The overview per role (TEMPA-276): sections per role, counts in the viewer's scope, equal to the pages."""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.principal import Binding, Permission, Principal
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import AuditLog, ConfigVersion, Device, JoinRequest, Node, User
from tempa_api.main import create_app
from tempa_api.modules import API_VERSION, Module, OverviewContext
from tempa_api.modules.loader import registered
from tempa_api.routes.kpis import get_telemetry_store
from tempa_api.routes.overview import Period, last_days, sections_for, this_week
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tests import auth_helpers
from tests.auth_helpers import auth, entra_token

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
AUDITOR = entra_token("auditor@example.com", ["grp-auditors"])
DEV = entra_token("dev@example.com", ["grp-platform"])


def principal(*bindings: tuple[str, ...], via: str = "entra") -> Principal:
    """A caller with these (role, path...) bindings."""
    return Principal(
        user_id=uuid.uuid4(),
        tenant_id="t",
        email="x@example.com",
        bindings=tuple(Binding(tuple(b[1:]), b[0]) for b in bindings),
        via=via,  # type: ignore[arg-type]  # a test builds every kind of token
    )


# --- who sees which section --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bindings", "expected"),
    [
        ([("team_lead", "t", "a")], (True, True, False, False)),
        # A node admin may read the audit log, but reading it is the auditors' job.
        ([("node_admin", "t", "a")], (True, True, True, False)),
        ([("platform_owner", "t")], (True, True, True, True)),
        # An auditor reads KPIs but acts on no team: the audit log is theirs.
        ([("auditor", "t")], (False, False, False, True)),
        ([("standards_owner", "t")], (False, False, False, False)),
        ([("developer", "t", "a")], (False, False, False, False)),
        ([("partner_admin", "t")], (False, False, False, False)),
    ],
)
def test_each_role_gets_the_sections_it_acts_on(
    bindings: list[tuple[str, ...]], expected: tuple[bool, bool, bool, bool]
) -> None:
    s = sections_for(principal(*bindings))
    assert (s.team, s.devices, s.join_requests, s.audit) == expected


def test_a_device_token_never_gets_the_join_requests() -> None:
    s = sections_for(principal(("node_admin", "t", "a"), via="device"))
    assert (s.team, s.devices, s.join_requests, s.audit) == (True, True, False, False)


def test_the_periods_are_the_dashboards_presets() -> None:
    saturday = date(2026, 11, 7)
    assert this_week(saturday) == Period(date(2026, 11, 2), saturday)
    assert this_week(date(2026, 11, 2)) == Period(date(2026, 11, 2), date(2026, 11, 2))
    current, previous = last_days(saturday, 7)
    assert current == Period(date(2026, 11, 1), saturday)
    assert previous == Period(date(2026, 10, 25), date(2026, 10, 31))
    assert current.span() == (datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 8, tzinfo=UTC))


# --- the endpoint ------------------------------------------------------------------------------------------


class FakeClickHouse:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        self.calls.append(params)
        if "policy_id" in sql:
            deny = "3" if params["from"] >= ch_day(datetime.now(UTC).date() - timedelta(days=6)) else "1"
            return [
                {"team": "team-platform", "policy_id": "universal", "decision": "deny", "decisions": deny},
                {"team": "team-platform", "policy_id": "universal", "decision": "allow", "decisions": "7"},
            ]
        return [
            {"team": "team-platform", "week": "2026-11-02", "active_developers": "2", "sessions": "5"},
            {"team": "team-data", "week": "2026-11-02", "active_developers": "1", "sessions": "1"},
        ]


def ch_day(day: date) -> str:
    return f"{day.isoformat()} 00:00:00"


@pytest.fixture
def clickhouse(app: FastAPI) -> FakeClickHouse:
    fake = FakeClickHouse()
    app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: fake)
    return fake


def person(client: TestClient, db: Session, email: str, groups: list[str]) -> User:
    me = client.get("/v1/me", headers=auth(entra_token(email, groups))).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    return user


def device(db: Session, user: User, version: str | None, seen_days: float) -> None:
    seen = datetime.now(UTC) - timedelta(days=seen_days)
    db.add(Device(user_id=user.id, profile_version=version, last_seen_at=seen))
    db.commit()


def join_request(db: Session, user: User, node: str) -> None:
    node_id = db.scalar(select(Node.id).where(Node.tenant_id == "devleaps", Node.key == node))
    assert node_id is not None
    db.add(JoinRequest(tenant_id="devleaps", user_id=user.id, email=user.email, node_id=node_id))
    db.commit()


@pytest.fixture
def tenant(client: TestClient, db: Session, published: ConfigVersion) -> None:
    """Platform: one in sync, one behind, one stale. Data: one stale and behind, one without a device.
    Join requests on team-data (inside opco-nl) and opco-sr (outside it)."""
    device(db, person(client, db, "a@example.com", ["grp-platform"]), "fixture1", 0.1)
    device(db, person(client, db, "b@example.com", ["grp-platform"]), "old", 1)
    device(db, person(client, db, "c@example.com", ["grp-platform"]), "fixture1", 10)
    device(db, person(client, db, "d@example.com", ["grp-data"]), "old", 10)
    join_request(db, person(client, db, "e@example.com", ["grp-data"]), "team-data")
    join_request(db, person(client, db, "f@example.com", []), "opco-sr")


def overview(client: TestClient, token: str) -> Any:
    response = client.get("/v1/overview", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


def devices(client: TestClient, token: str, only: str) -> list[dict[str, Any]]:
    response = client.get("/v1/devices", headers=auth(token), params={"filter": only})
    assert response.status_code == 200, response.text
    return list(response.json()["devices"])


def test_a_team_lead_sees_their_team_and_its_devices(client: TestClient, tenant: None) -> None:
    body = overview(client, LEAD)
    team = body["team"]
    assert team["scopes"] == ["devleaps.opco-nl.dept-delivery.team-platform"]
    assert team["enrolment"] == {"developers": 3, "enrolled": 2, "rate": 0.6667}
    assert team["telemetry"] is None  # no telemetry store configured
    assert body["devices"] == {"stale": 1, "behind": 1, "can_revoke": False}
    assert body["join_requests"] is None


def test_a_node_admin_sees_join_requests_and_devices_to_revoke(client: TestClient, tenant: None) -> None:
    body = overview(client, NL_ADMIN)
    assert body["devices"] == {"stale": 2, "behind": 2, "can_revoke": True}
    # The request on opco-sr is outside opco-nl: never counted.
    assert body["join_requests"] == {"pending": 1}
    assert overview(client, OWNER)["join_requests"] == {"pending": 2}


def test_every_count_equals_the_rows_of_the_page_it_links_to(client: TestClient, tenant: None) -> None:
    for token in (LEAD, NL_ADMIN, OWNER):
        body = overview(client, token)
        assert body["devices"]["stale"] == len(devices(client, token, "stale"))
        assert body["devices"]["behind"] == len(devices(client, token, "behind"))
        enrolment = client.get("/v1/kpis/enrolment", headers=auth(token)).json()["rows"]
        assert body["team"]["enrolment"]["enrolled"] == sum(r["enrolled"] for r in enrolment)
        assert body["team"]["enrolment"]["developers"] == sum(r["developers"] for r in enrolment)
    for token in (NL_ADMIN, OWNER):
        pending = client.get("/v1/join-requests", headers=auth(token)).json()["join_requests"]
        assert overview(client, token)["join_requests"]["pending"] == len(pending)


def test_no_count_leaves_the_viewers_scope(client: TestClient, tenant: None) -> None:
    lead = overview(client, LEAD)
    stale = devices(client, LEAD, "stale")
    assert [d["user"] for d in stale] == ["c@example.com"]
    assert lead["devices"]["stale"] == 1  # d@ on team-data is stale too, outside the team


def test_roles_without_a_section_are_refused(client: TestClient, tenant: None) -> None:
    assert client.get("/v1/overview").status_code == 401
    assert client.get("/v1/overview", headers=auth(DEV)).status_code == 403


def test_an_auditor_sees_only_the_audit_log(client: TestClient, tenant: None) -> None:
    body = overview(client, AUDITOR)
    assert (body["team"], body["devices"], body["join_requests"]) == (None, None, None)
    assert body["audit"] is not None
    assert overview(client, NL_ADMIN)["audit"] is None
    assert overview(client, LEAD)["audit"] is None


def test_a_module_adds_its_section_under_its_id(
    settings: Settings, db: Session, monkeypatch: pytest.MonkeyPatch, no_installed_modules: None, tenant: None
) -> None:
    """Interface 1.4 (TEMPA-324): a module's overview section, for the callers it chooses, tenant-wide only;
    without the module there is no such key."""
    seen: list[str] = []

    def section(context: OverviewContext) -> dict[str, Any] | None:
        seen.append(context.principal.actor)
        return {"auditor": True} if context.principal.can(Permission.AUDIT_READ, ("devleaps",)) else None

    sample = Module(id="sample_tiles", version="1", api_version=API_VERSION, overview=section)
    for modules, expected in [((), None), ((sample,), {"auditor": True})]:
        with registered(*modules):
            app = create_app()
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
        with TestClient(app, base_url="https://testserver") as client:
            assert overview(client, AUDITOR).get("sample_tiles") == expected
            if modules:
                assert overview(client, LEAD)["sample_tiles"] is None
                assert node_overview(client, LEAD, "team-platform")["sample_tiles"] is None
    assert seen == ["auditor@example.com", "lead@example.com"]


def audit_rows(db: Session, n: int) -> list[AuditLog]:
    rows = [
        audit.record(
            db,
            tenant_id="devleaps",
            actor="zz-test-overview@example.com",
            action=action,
            target=f"zz-test-overview-{i}",
            node=node,
        )
        for i, (action, node) in enumerate(
            [
                (audit.Action.DEVICE_REVOKE, ("devleaps", "opco-nl", "team-data")),
                (audit.Action.CONFIG_ROLLBACK, None),
                (audit.Action.DEVICE_REVOKE, ("devleaps", "opco-sr")),
            ][:n]
        )
    ]
    db.commit()
    return rows


def test_the_audit_counts_equal_the_audit_logs_total_for_those_days(
    client: TestClient, db: Session, tenant: None
) -> None:
    audit_rows(db, 3)
    for token in (AUDITOR, OWNER):
        section = overview(client, token)["audit"]
        assert section["to"] == datetime.now(UTC).date().isoformat()
        span = {
            "from": f"{section['from']}T00:00:00Z",
            "to": f"{datetime.now(UTC).date() + timedelta(days=1)}T00:00:00Z",
        }
        page = client.get("/v1/audit", headers=auth(token), params=span).json()
        assert section["total"] == page["total"] == sum(section["actions"].values())
        assert section["actions"]["device.revoke"] == 2
        for action, count in section["actions"].items():
            one = client.get("/v1/audit", headers=auth(token), params=span | {"action": action}).json()
            assert one["total"] == count
        assert section["chain"]["ok"] is True
        assert section["chain"]["checked"] >= section["total"]


def test_a_tampered_entry_breaks_the_chain_on_the_overview(
    client: TestClient, db: Session, tenant: None, engine: Engine
) -> None:
    rows = audit_rows(db, 3)
    tamper = f"UPDATE audit_log SET actor = 'mallory@example.com' WHERE id = {rows[1].id}"
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text(tamper))
    chain = overview(client, AUDITOR)["audit"]["chain"]
    assert (chain["ok"], chain["broken_at"]) == (False, rows[1].id)


def test_telemetry_this_week_and_denials_against_the_week_before(
    client: TestClient, tenant: None, clickhouse: FakeClickHouse
) -> None:
    today = datetime.now(UTC).date()
    monday = today - timedelta(days=today.weekday())
    telemetry = overview(client, LEAD)["team"]["telemetry"]
    assert telemetry["active"] == {
        "from": monday.isoformat(),
        "to": today.isoformat(),
        "active_developers": 3,
        "developers": 3,
        "rate": 1.0,
    }
    assert telemetry["denials"] == {
        "from": (today - timedelta(days=6)).isoformat(),
        "to": today.isoformat(),
        "decisions": 10,
        "deny": 3,
        "deny_rate": 0.3,
        "previous": {
            "from": (today - timedelta(days=13)).isoformat(),
            "to": (today - timedelta(days=7)).isoformat(),
            "decisions": 8,
            "deny": 1,
            "deny_rate": 0.125,
        },
    }
    # Every query is limited to the lead's team.
    assert {c["paths"] for c in clickhouse.calls} == {"['devleaps.opco-nl.dept-delivery.team-platform']"}


def test_the_overview_stays_up_when_the_telemetry_store_is_down(
    app: FastAPI, client: TestClient, tenant: None
) -> None:
    class Down:
        def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
            raise httpx.ConnectError("refused")

    app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: Down())
    body = overview(client, OWNER)
    assert body["team"]["telemetry"] is None
    assert body["team"]["enrolment"]["developers"] == 5


def test_the_fleet_filters_on_stale_and_behind(client: TestClient, tenant: None) -> None:
    assert sorted(d["user"] for d in devices(client, NL_ADMIN, "stale")) == ["c@example.com", "d@example.com"]
    assert sorted(d["user"] for d in devices(client, NL_ADMIN, "behind")) == [
        "b@example.com",
        "d@example.com",
    ]
    assert client.get("/v1/devices", headers=auth(NL_ADMIN), params={"filter": "old"}).status_code == 422


# --- one node: the team hub (gap audit 5.4 step 6) --------------------------------------------------------


def node_overview(client: TestClient, token: str, node: str) -> Any:
    response = client.get("/v1/overview", headers=auth(token), params={"node": node})
    assert response.status_code == 200, response.text
    return response.json()


def test_a_node_scopes_the_sections_to_its_subtree() -> None:
    lead = principal(("team_lead", "t", "a"))
    assert sections_for(lead, ("t", "a", "b")).team is True
    # Above the lead's team: the lead may not read the whole subtree, so nothing is counted there.
    assert not sections_for(lead, ("t",)).any()
    assert not sections_for(lead, ("t", "c")).any()
    # The tenant-wide sections are not per node.
    owner = sections_for(principal(("platform_owner", "t")), ("t", "a"))
    assert (owner.team, owner.devices) == (True, True)
    assert (owner.join_requests, owner.audit) == (False, False)


def test_a_team_lead_sees_their_own_team_on_its_hub(client: TestClient, tenant: None) -> None:
    body = node_overview(client, LEAD, "team-platform")
    assert body["node"] == "team-platform"
    assert body["team"]["scopes"] == ["devleaps.opco-nl.dept-delivery.team-platform"]
    assert body["team"]["enrolment"] == overview(client, LEAD)["team"]["enrolment"]
    assert body["devices"] == {"stale": 1, "behind": 1, "can_revoke": False}
    assert (body["join_requests"], body["audit"], body.get("evidence")) == (None, None, None)


def test_a_node_counts_only_its_subtree_as_the_filtered_devices(client: TestClient, tenant: None) -> None:
    for token in (NL_ADMIN, OWNER):
        body = node_overview(client, token, "team-data")
        assert body["team"]["scopes"] == ["devleaps.opco-nl.team-data"]
        assert body["team"]["enrolment"]["developers"] == 2
        assert body["devices"]["stale"] == 1  # only d@, not c@ on team-platform
        for only in ("stale", "behind"):
            listed = client.get(
                "/v1/devices", headers=auth(token), params={"node": "team-data", "filter": only}
            ).json()["devices"]
            assert body["devices"][only] == len(listed)
        assert (body["join_requests"], body["audit"], body.get("evidence")) == (None, None, None)
    assert node_overview(client, NL_ADMIN, "team-data")["devices"]["can_revoke"] is True


def test_a_node_outside_the_callers_scope_is_refused(client: TestClient, tenant: None) -> None:
    for token, node in [(LEAD, "team-data"), (LEAD, "opco-nl"), (AUDITOR, "team-data"), (DEV, "team-data")]:
        response = client.get("/v1/overview", headers=auth(token), params={"node": node})
        assert response.status_code == 403, (node, response.text)
    assert client.get("/v1/overview", params={"node": "team-data"}).status_code == 401


def test_an_unknown_node_is_not_found(client: TestClient, tenant: None) -> None:
    response = client.get("/v1/overview", headers=auth(OWNER), params={"node": "zz-test-overview-none"})
    assert response.status_code == 404


def test_the_telemetry_of_a_node_is_limited_to_it(
    client: TestClient, tenant: None, clickhouse: FakeClickHouse
) -> None:
    node_overview(client, OWNER, "team-data")
    assert {c["paths"] for c in clickhouse.calls} == {"['devleaps.opco-nl.team-data']"}
