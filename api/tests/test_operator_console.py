"""The operator console (TEMPA-057): tenant overview, operator settings, support view, installation health.

Uses TEMPA-055's two-tenant `world` (tests/test_lifecycle.py): `devleaps` is the home tenant, `acme` a second
tenant, `ops@example.com` the installation's operator. The operator gate of every endpoint is tested there
(`test_everyone_else_is_refused`).
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, Device, Node, Tenant, User
from tempa_api.db.rls import bind_tenant
from tempa_api.modules import loader
from tempa_api.ratelimit import Limit, RateLimiter, TenantOverrides
from tempa_api.routes.operator import get_telemetry_probe
from tempa_api.services import lifecycle as tenant_lifecycle
from tempa_api.services import operator_console
from tempa_api.services.sync_status import REPLICA, TRACKER, SyncRun
from tempa_api.services.tenant_settings import LIMIT_KEYS
from tempa_api.telemetry_store import stores
from tests.auth_helpers import ACME_ENTRA_TENANT, ENTRA_TENANT, auth, entra_token
from tests.test_lifecycle import (
    ACME_OWNER,
    GLOBEX_DIRECTORY,
    HOME_OWNER,
    HOME_SECOND_DIRECTORY,
    OPERATOR,
    OPERATOR_EMAIL,
    audit_rows,
    world,  # noqa: F401 (the two-tenant fixture, used through `lifecycle`)
)
from tests.test_mcp_server import call as mcp_call

GLOBEX = auth(entra_token("boss@globex.example", [], tenant=GLOBEX_DIRECTORY))


@pytest.fixture
def lifecycle(request: pytest.FixtureRequest) -> dict[str, Any]:
    """devleaps and acme with a live config, owners, developers and a device each (test_lifecycle.py)."""
    return cast(dict[str, Any], request.getfixturevalue("world"))


@pytest.fixture(autouse=True)
def fresh_tracker() -> Iterator[None]:
    TRACKER.clear()
    yield
    TRACKER.clear()


def tenants(client: TestClient) -> dict[str, dict[str, Any]]:
    response = client.get("/v1/operator/tenants", headers=OPERATOR)
    assert response.status_code == 200, response.text
    return {t["id"]: t for t in response.json()["tenants"]}


# --- who is an operator -------------------------------------------------------------------------------------


def test_me_says_whether_the_caller_is_an_operator(client: TestClient, lifecycle: dict[str, Any]) -> None:
    assert client.get("/v1/me", headers=OPERATOR).json()["operator"] is True
    assert client.get("/v1/me", headers=HOME_OWNER).json()["operator"] is False
    assert client.get("/v1/me", headers=ACME_OWNER).json()["operator"] is False
    device = auth(lifecycle["devices"]["devleaps"])
    assert client.get("/v1/me", headers=device).json()["operator"] is False


# --- overview -----------------------------------------------------------------------------------------------


def test_list_counts_each_tenant_on_its_own(
    client: TestClient, lifecycle: dict[str, Any], db: Session, app: FastAPI
) -> None:
    now = datetime.now(UTC)
    acme_dev = db.scalar(select(User).where(User.tenant_id == "acme", User.email == "dev@acme.example"))
    assert acme_dev is not None
    for device in db.scalars(select(Device).where(Device.user_id == acme_dev.id)):
        device.last_seen_at = now - timedelta(hours=1)
    db.add(Device(user_id=acme_dev.id, name="old", last_seen_at=now - timedelta(days=40)))
    db.add(Device(user_id=acme_dev.id, name="gone", last_seen_at=now, revoked_at=now))
    db.commit()
    limiter: RateLimiter = app.state.rate_limiter
    limiter.admit([Limit("decide", "tenant", "acme", 1, "acme")])
    assert limiter.admit([Limit("decide", "tenant", "acme", 1, "acme")]) is not None

    listed = tenants(client)
    acme, home = listed["acme"], listed["devleaps"]
    assert acme["counts"] == {"users": 2, "devices_active_30d": 1, "nodes": 5}
    # The home tenant: owner, developer and the operator (who just signed in); its device never sent a beat.
    assert home["counts"] == {"users": 3, "devices_active_30d": 0, "nodes": 6}
    assert acme["live_config"]["sha"] == "acme-1" and acme["live_config"]["age_seconds"] >= 0
    assert home["live_config"]["sha"] == "devleaps-1"
    assert acme["latest_config"] == {
        "sha": "acme-1",
        "status": "live",
        "created_at": acme["latest_config"]["created_at"],
        "errors": 0,
    }
    # The plan that applies is the cloud module's (TEMPA-071): the default one, or none without plans.
    plan = (
        {"id": "free", "name": "Free", "assigned": False}
        if "plans" in loader.installed().features()
        else None
    )
    assert acme.get("plan") == plan
    assert acme["config_sync"] is None
    assert acme["rate_limits"]["replica"] == REPLICA
    assert acme["rate_limits"]["refusals"] == [{"limit": "decide", "refused": 1}]
    assert home["rate_limits"]["refusals"] == []


def new_tenant(db: Session, tenant_id: str) -> None:
    """A tenant as creating one leaves it (the cloud module's `POST /v1/operator/tenants`): row and node."""
    tenant_lifecycle.insert_tenant(db, tenant_id, tenant_id.title(), {})
    db.commit()


def test_a_tenant_without_anything_yet(client: TestClient, lifecycle: dict[str, Any], db: Session) -> None:
    new_tenant(db, "globex")
    globex = tenants(client)["globex"]
    assert globex["counts"] == {"users": 0, "devices_active_30d": 0, "nodes": 1}
    assert globex["live_config"] is None and globex["latest_config"] is None


def test_detail_has_operator_settings_and_every_limit(
    client: TestClient, lifecycle: dict[str, Any], db: Session, settings: Settings
) -> None:
    acme = db.get(Tenant, "acme")
    assert acme is not None
    acme.platform_settings = acme.platform_settings | {"limits": {"decide_per_minute": 99}}
    db.commit()
    response = client.get("/v1/operator/tenants/acme", headers=OPERATOR)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["counts"]["nodes"] == 5
    assert body["operator_settings"] == {
        "entra_tenant_ids": [ACME_ENTRA_TENANT],
        "limits": {"decide_per_minute": 99},
    }
    limits = {item["key"]: item for item in body["limits"]}
    assert set(limits) == set(LIMIT_KEYS)
    assert limits["decide_per_minute"] == {
        "key": "decide_per_minute",
        "default": settings.limit_decide_per_minute,
        "override": 99,
    }
    assert limits["ingest_per_minute"]["default"] == settings.telemetry_ingest_per_minute
    assert client.get("/v1/operator/tenants/nope", headers=OPERATOR).status_code == 404


# --- operator settings --------------------------------------------------------------------------------------


def test_assign_directories_and_limits(
    client: TestClient, lifecycle: dict[str, Any], db: Session, app: FastAPI
) -> None:
    assert client.get("/v1/me", headers=GLOBEX).status_code == 403  # nobody claims globex's directory yet
    overrides: TenantOverrides = app.state.tenant_overrides
    assert overrides.of(db, "acme") == {}  # cached for a minute

    response = client.patch(
        "/v1/operator/tenants/acme/settings",
        json={
            "entra_tenant_ids": [GLOBEX_DIRECTORY.upper(), ACME_ENTRA_TENANT, ACME_ENTRA_TENANT],
            "limits": {"decide_per_minute": 60000, "ingest_per_minute": 0},
        },
        headers=OPERATOR,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["changed"] == {"set": ["entra_tenant_ids", "limits"], "cleared": []}
    assert body["entra_tenant_ids"] == sorted([ACME_ENTRA_TENANT, GLOBEX_DIRECTORY])
    assert body["operator_settings"]["limits"] == {"decide_per_minute": 60000, "ingest_per_minute": 0}
    db.expire_all()
    acme = db.get(Tenant, "acme")
    assert acme is not None
    assert acme.platform_settings["entra_tenant_ids"] == sorted([ACME_ENTRA_TENANT, GLOBEX_DIRECTORY])
    # The new directory signs in to acme now; the rate limits apply on this replica at once.
    assert client.get("/v1/me", headers=GLOBEX).json()["tenant"] == "acme"
    assert overrides.of(db, "acme") == {"decide": 60000, "ingest": 0}
    # Audited in both tenants, with the values (no secrets among them).
    [target] = audit_rows(db, "acme", "tenant.operator_settings_change")
    [home] = audit_rows(db, "devleaps", "tenant.operator_settings_change")
    assert target.actor == home.actor == OPERATOR_EMAIL
    assert target.details["by_operator"] is True
    assert home.details["values"]["limits"] == {"decide_per_minute": 60000, "ingest_per_minute": 0}

    # Null clears a key, an absent key stays, the tenant's own keys are never touched.
    acme.platform_settings = acme.platform_settings | {"feature_flags": {"x": True}}
    db.commit()
    cleared = client.patch("/v1/operator/tenants/acme/settings", json={"limits": None}, headers=OPERATOR)
    assert cleared.json()["changed"] == {"set": [], "cleared": ["limits"]}
    db.expire_all()
    assert db.get(Tenant, "acme").platform_settings == {  # type: ignore[union-attr]
        "entra_tenant_ids": sorted([ACME_ENTRA_TENANT, GLOBEX_DIRECTORY]),
        "feature_flags": {"x": True},
    }
    # The same again changes and records nothing.
    again = client.patch("/v1/operator/tenants/acme/settings", json={"limits": None}, headers=OPERATOR)
    assert again.json()["changed"] == {"set": [], "cleared": []}
    assert len(audit_rows(db, "acme", "tenant.operator_settings_change")) == 2


@pytest.mark.parametrize(
    ("body", "status", "message"),
    [
        ({"entra_tenant_ids": [ENTRA_TENANT]}, 409, "devleaps"),
        ({"entra_tenant_ids": [HOME_SECOND_DIRECTORY]}, 409, "devleaps"),
        ({"entra_tenant_ids": ["not-a-directory"]}, 422, "Entra directory id"),
        ({"limits": {"decide_per_hour": 5}}, 422, "decide_per_minute"),
        ({"limits": {"decide_per_minute": -1}}, 422, "greater than or equal to 0"),
        ({"limits": {"decide_per_minute": "5"}}, 422, "integer"),
        ({"mcp_urls": {}}, 422, "Extra inputs"),
        ({"bootstrap_admins": ["a@b.example"]}, 422, "Extra inputs"),
    ],
)
def test_operator_settings_are_validated(
    client: TestClient,
    lifecycle: dict[str, Any],
    db: Session,
    body: dict[str, Any],
    status: int,
    message: str,
) -> None:
    response = client.patch("/v1/operator/tenants/acme/settings", json=body, headers=OPERATOR)
    assert response.status_code == status, response.text
    assert message in response.text
    db.expire_all()
    assert db.get(Tenant, "acme").platform_settings == {  # type: ignore[union-attr]
        "entra_tenant_ids": [ACME_ENTRA_TENANT]
    }
    assert not audit_rows(db, "acme", "tenant.operator_settings_change")


def test_operator_settings_of_the_home_tenant_and_missing_tenants(
    client: TestClient, lifecycle: dict[str, Any]
) -> None:
    # The home tenant may list its own directories again; another tenant's stays refused.
    home = client.patch(
        "/v1/operator/tenants/devleaps/settings",
        json={"entra_tenant_ids": [ENTRA_TENANT, HOME_SECOND_DIRECTORY]},
        headers=OPERATOR,
    )
    assert home.status_code == 200, home.text
    taken = client.patch(
        "/v1/operator/tenants/devleaps/settings",
        json={"entra_tenant_ids": [ACME_ENTRA_TENANT]},
        headers=OPERATOR,
    )
    assert taken.status_code == 409 and "acme" in taken.text
    missing = client.patch("/v1/operator/tenants/nope/settings", json={"limits": None}, headers=OPERATOR)
    assert missing.status_code == 404


def test_platform_owners_still_cannot_set_operator_keys(
    client: TestClient, lifecycle: dict[str, Any]
) -> None:
    for body in ({"limits": {"decide_per_minute": 1}}, {"entra_tenant_ids": [GLOBEX_DIRECTORY]}):
        response = client.patch("/v1/tenant/settings", json=body, headers=ACME_OWNER)
        assert response.status_code == 422


# --- support view -------------------------------------------------------------------------------------------


def test_support_view_reads_one_tenant_only(
    client: TestClient, lifecycle: dict[str, Any], db: Session
) -> None:
    response = client.get("/v1/operator/tenants/acme/support", headers=OPERATOR)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tenant"] == {"id": "acme", "name": "Acme", "status": "active"}
    assert [n["id"] for n in body["tree"]][0] == "acme"
    assert {n["id"] for n in body["tree"]} == {
        "acme",
        "opco-nl",
        "dept-delivery",
        "team-data",
        "team-platform",
    }
    assert all(r.startswith("github.com/acme/") for n in body["tree"] for r in n["repos"])
    assert [v["sha"] for v in body["config_versions"]] == ["acme-1"]
    assert body["fleet"]["devices"] == 1 and body["fleet"]["revoked"] == 0
    assert "user" not in str(body["fleet"])  # counts only, nobody's name or e-mail
    actions = {e["action"] for e in body["audit"]}
    assert "kill_list.add" in actions
    assert {e["target"] for e in body["audit"] if e["action"] == "kill_list.add"} == {"skill:acme-skill"}
    acme_ids = set(db.scalars(select(AuditLog.id).where(AuditLog.tenant_id == "acme")))
    assert {e["id"] for e in body["audit"]} <= acme_ids
    # Audited in the tenant (as by the operator) and in the home tenant.
    [target] = audit_rows(db, "acme", "tenant.support_view")
    [home] = audit_rows(db, "devleaps", "tenant.support_view")
    assert target.details == {"view": "overview", "by_operator": True}
    assert (home.actor, home.target, home.details) == (OPERATOR_EMAIL, "acme", {"view": "overview"})


def test_support_view_effective_profile(client: TestClient, lifecycle: dict[str, Any], db: Session) -> None:
    response = client.get("/v1/operator/tenants/acme/support/nodes/team-platform/effective", headers=OPERATOR)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["node"] == "team-platform" and body["version"] == "acme-1"
    assert body["profile"]["node"]["id"] == "team-platform"
    as_user = client.get(
        "/v1/operator/tenants/acme/support/nodes/team-platform/effective",
        params={"user": "dev@acme.example"},
        headers=OPERATOR,
    )
    assert as_user.status_code == 200, as_user.text
    # Another tenant's node or person is not there: the session is bound to acme.
    other_node = client.get("/v1/operator/tenants/acme/support/nodes/opco-sr/effective", headers=OPERATOR)
    assert other_node.status_code == 404
    other_user = client.get(
        "/v1/operator/tenants/acme/support/nodes/team-platform/effective",
        params={"user": "dev@example.com"},
        headers=OPERATOR,
    )
    assert other_user.status_code == 404
    views = [r.details for r in audit_rows(db, "acme", "tenant.support_view")]
    assert views[0] == {"view": "effective_profile", "node": "team-platform", "by_operator": True}
    assert views[1]["user"] == "dev@acme.example"


@pytest.mark.parametrize("tenant", ["nope", "NOT_AN_ID", "a..b"])
def test_support_view_of_a_missing_tenant(client: TestClient, lifecycle: dict[str, Any], tenant: str) -> None:
    assert client.get(f"/v1/operator/tenants/{tenant}/support", headers=OPERATOR).status_code == 404


def test_the_support_session_is_bound_and_read_only(
    lifecycle: dict[str, Any], db: Session, settings: Settings, owner_engine: Any
) -> None:
    with Session(owner_engine) as home_session:
        bind_tenant(home_session, "devleaps")  # the operator's request session
        with operator_console.support_session(
            settings, home_session, "acme", OPERATOR_EMAIL, {"view": "test"}
        ) as session:
            assert set(session.scalars(select(Node.tenant_id))) == {"acme"}
            assert set(session.scalars(select(Tenant.id))) == {"acme"}
            assert session.scalar(text("SHOW transaction_read_only")) == "on"
            session.add(Node(tenant_id="acme", key="sneaky", kind="team", name="x", path="acme.sneaky"))
            with pytest.raises(DBAPIError, match="read-only transaction"):
                session.flush()
            session.rollback()
    assert db.scalar(select(Node).where(Node.key == "sneaky")) is None


# --- health -------------------------------------------------------------------------------------------------


def test_installation_health(
    client: TestClient, lifecycle: dict[str, Any], app: FastAPI, settings: Settings
) -> None:
    app.dependency_overrides[get_telemetry_probe] = lambda: (
        lambda _: {
            "configured": True,
            "reachable": False,
            "error": "ConnectError",
        }
    )
    TRACKER.record(SyncRun("devleaps", datetime.now(UTC), "catch_up", "error", error="KeyError: 'main'"))
    TRACKER.record(SyncRun("devleaps", datetime.now(UTC), "catch_up", "up_to_date"))
    response = client.get("/v1/operator/health", headers=OPERATOR)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == settings.version and body["replica"] == REPLICA
    assert (body["database"]["rls"], body["database"]["db_role"]) == ("enforced", "app")  # TEMPA-232
    migration = body["database"]["migration"]
    assert migration["up_to_date"] is True and migration["current"] == migration["expected"]
    assert body["clickhouse"] == {"configured": True, "reachable": False, "error": "ConnectError"}
    assert body["mail"] == {"transport": "none", "configured": False}
    assert body["secret_store"]["kek_configured"] is None
    assert body["telemetry"] == {
        "ingest_configured": True,
        "deletion_writer_configured": False,
        "pending_deletions": 0,
    }
    assert body["operators"] == 1
    sync = {t["tenant"]: t for t in body["config_sync"]["tenants"]}
    # The home tenant has the env-configured config source; acme has none (no Git credentials yet).
    assert set(sync) == {"devleaps"}
    assert sync["devleaps"]["last_run"]["outcome"] == "up_to_date"
    assert sync["devleaps"]["last_error"]["error"] == "KeyError: 'main'"
    assert sync["devleaps"]["kind"] == "github"
    assert body["config_sync"]["enabled"] is True  # with or without a GitHub token (TEMPA-079)
    assert body["rate_limits"]["replica"] == REPLICA


def test_telemetry_store_probe(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.clickhouse_url = None
    assert stores.probe(settings) == {
        "configured": False,
        "reachable": None,
        "error": None,
    }
    settings.clickhouse_url = "http://127.0.0.1:9"  # nothing listens on the discard port
    result = stores.probe(settings)
    assert result["configured"] is True and result["reachable"] is False and result["error"]


# --- the device token of the other tenant never sees the operator API ---------------------------------------


def test_a_device_token_of_acme_is_refused(client: TestClient, lifecycle: dict[str, Any]) -> None:
    device = auth(lifecycle["devices"]["acme"])
    assert client.get("/v1/operator/health", headers=device).status_code == 403
    assert client.get("/v1/operator/tenants/acme/support", headers=device).status_code == 403


# --- MCP parity ---------------------------------------------------------------------------------------------

OPERATOR_TOKEN = OPERATOR["Authorization"].removeprefix("Bearer ")
OWNER_TOKEN = HOME_OWNER["Authorization"].removeprefix("Bearer ")


def test_operator_tools_are_gated(client: TestClient, lifecycle: dict[str, Any]) -> None:
    calls: list[tuple[str, dict[str, Any]]] = [
        ("list_all_tenants", {}),
        ("get_tenant", {"tenant": "acme"}),
        ("export_tenant", {"tenant": "acme"}),
        ("reactivate_tenant", {"tenant": "acme"}),
        ("installation_health", {}),
        ("tenant_support_view", {"tenant": "acme"}),
        ("tenant_effective_profile", {"tenant": "acme", "node": "team-platform"}),
        ("set_tenant_operator_settings", {"tenant": "acme", "changes": {"limits": None}}),
        ("suspend_tenant", {"tenant": "acme"}),
        ("delete_tenant", {"tenant": "acme", "confirm": "acme"}),
        ("list_telemetry_deletions", {}),
        ("run_telemetry_deletions", {}),
    ]
    for tool, arguments in calls:
        ok, text_ = mcp_call(client, OWNER_TOKEN, tool, **arguments)
        assert not ok and "403: " in text_, (tool, text_)


def test_operator_tools_do_what_the_console_does(
    client: TestClient, lifecycle: dict[str, Any], db: Session
) -> None:
    ok, listed = mcp_call(client, OPERATOR_TOKEN, "list_all_tenants")
    assert ok and {t["id"] for t in listed["tenants"]} == {"devleaps", "acme"}
    new_tenant(db, "globex")
    ok, changed = mcp_call(
        client,
        OPERATOR_TOKEN,
        "set_tenant_operator_settings",
        tenant="globex",
        changes={"entra_tenant_ids": [GLOBEX_DIRECTORY], "limits": {"mcp_per_minute": 10}},
    )
    assert ok and changed["operator_settings"]["limits"] == {"mcp_per_minute": 10}
    ok, detail = mcp_call(client, OPERATOR_TOKEN, "get_tenant", tenant="globex")
    assert ok and detail["entra_tenant_ids"] == [GLOBEX_DIRECTORY]
    ok, support = mcp_call(client, OPERATOR_TOKEN, "tenant_support_view", tenant="acme")
    assert ok and support["tenant"]["id"] == "acme"
    ok, profile = mcp_call(
        client, OPERATOR_TOKEN, "tenant_effective_profile", tenant="acme", node="team-platform"
    )
    assert ok and profile["version"] == "acme-1"
    ok, health = mcp_call(client, OPERATOR_TOKEN, "installation_health")
    assert ok and health["database"]["rls"] == "enforced"
    ok, exported = mcp_call(client, OPERATOR_TOKEN, "export_tenant", tenant="globex")
    assert ok and exported["tenant"] == "globex" and exported["format"] == "tempa.tenant-export"
    ok, _ = mcp_call(client, OPERATOR_TOKEN, "suspend_tenant", tenant="globex", reason="test")
    assert ok
    ok, text_ = mcp_call(client, OPERATOR_TOKEN, "delete_tenant", tenant="globex", confirm="nope")
    assert not ok and "400: " in text_
    ok, deleted = mcp_call(client, OPERATOR_TOKEN, "delete_tenant", tenant="globex", confirm="globex")
    assert ok and deleted["tenant"] == "globex" and deleted["telemetry"] == "pending"
    ok, pending = mcp_call(client, OPERATOR_TOKEN, "list_telemetry_deletions")
    assert ok and [d["tenant"] for d in pending["deletions"]] == ["globex"]
    ok, text_ = mcp_call(client, OPERATOR_TOKEN, "run_telemetry_deletions")
    assert not ok and "503: " in text_  # no writer configured
    # Actions through MCP are audited with channel mcp.
    rows = audit_rows(db, "devleaps", "tenant.operator_settings_change")
    assert [r.channel for r in rows] == ["mcp"]
