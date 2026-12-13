"""The public status page and incidents (TEMPA-131): components from /readyz's checks and the open incidents,
operator-only incident API (audited), and the customer e-mail drafted, never sent."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings, get_settings
from tempa_api.db.models import AuditLog, Incident
from tempa_api.main import create_app
from tempa_api.services import incidents
from tempa_api.services.incidents import PublicStatusCache
from tests.auth_helpers import entra_token
from tests.test_lifecycle import ACME_DEV, ACME_OWNER, HOME_OWNER, OPERATOR
from tests.test_lifecycle import world as world  # noqa: F401 (devleaps and acme, the operator configured)
from tests.test_mcp_server import call as mcp_call

AT = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
NEW = {
    "title": "Policy decisions are slow",
    "severity": "sev2",
    "components": ["api", "mcp"],
    "message": "Decisions take several seconds. Developers keep working on their cached profiles.",
}


def incident(severity: str, components: list[str], status: str = "investigating") -> Incident:
    return Incident(
        id=uuid.uuid4(),
        title="t",
        severity=severity,
        status=status,
        components=components,
        updates=[{"at": AT.isoformat(), "status": status, "message": "m"}],
        started_at=AT,
        resolved_at=AT if status == "resolved" else None,
        created_by="ops@example.com",
    )


# --- pure: the page -----------------------------------------------------------------------------------------


def statuses(page: dict[str, Any]) -> dict[str, str]:
    return {c["id"]: c["status"] for c in page["components"]}


def test_without_incidents_everything_is_operational() -> None:
    page = incidents.status_page({}, [], AT)
    assert page["status"] == "operational"
    assert statuses(page) == {
        "api": "operational",
        "web": "operational",
        "telemetry": "operational",
        "mcp": "operational",
    }
    assert page["incidents"] == []


def test_an_open_incident_marks_the_components_it_names() -> None:
    page = incidents.status_page(
        {}, [incident("sev1", ["telemetry"]), incident("sev3", ["mcp"]), incident("sev4", ["web"])], AT
    )
    assert statuses(page) == {
        "api": "operational",
        "web": "operational",
        "telemetry": "outage",
        "mcp": "degraded",
    }
    assert page["status"] == "outage"


def test_a_resolved_incident_is_shown_but_marks_nothing() -> None:
    page = incidents.status_page({}, [incident("sev1", ["api"], status="resolved")], AT)
    assert page["status"] == "operational" and len(page["incidents"]) == 1


def test_the_live_check_and_incidents_take_the_worst() -> None:
    page = incidents.status_page({"api": "outage"}, [incident("sev3", ["api"])], AT)
    assert statuses(page)["api"] == "outage"


def test_the_public_incident_names_nobody_and_shows_the_newest_update_first() -> None:
    row = incident("sev2", ["api"])
    row.updates = [
        *row.updates,
        {"at": (AT + timedelta(hours=1)).isoformat(), "status": "identified", "message": "n"},
    ]
    public = incidents.public_incident(row)
    assert "created_by" not in public and "ops@" not in json.dumps(public)
    assert [u["message"] for u in public["updates"]] == ["n", "m"]


def test_the_cache_computes_once_per_interval_and_forgets_on_demand() -> None:
    cache, calls = PublicStatusCache(ttl=60), []

    def compute() -> dict[str, Any]:
        calls.append(1)
        return {"n": len(calls)}

    assert cache.get(compute) == {"n": 1} and cache.get(compute) == {"n": 1}
    cache.forget()
    assert cache.get(compute) == {"n": 2}


@pytest.mark.parametrize(
    "body",
    [
        NEW | {"components": ["api", "billing"]},
        NEW | {"severity": "sev0"},
        NEW | {"message": ""},
        NEW | {"components": []},
        NEW | {"status": "fixed"},
        NEW | {"created_by": "someone"},
    ],
    ids=["unknown-component", "severity", "empty-message", "no-component", "status", "extra-field"],
)
def test_a_bad_incident_is_refused(client: TestClient, world: dict[str, Any], body: dict[str, Any]) -> None:
    assert client.post("/v1/operator/incidents", json=body, headers=OPERATOR).status_code == 422


# --- the public status --------------------------------------------------------------------------------------


def test_the_status_is_public(client: TestClient, world: dict[str, Any]) -> None:
    response = client.get("/v1/status")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "operational" and body["incidents"] == []
    assert [c["id"] for c in body["components"]] == ["api", "web", "telemetry", "mcp"]


def test_the_status_says_outage_when_the_database_is_down() -> None:
    settings = Settings(database_url="postgresql+psycopg://nobody@127.0.0.1:1/none")
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app) as client:
        response = client.get("/v1/status")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "outage"
    assert {c["id"]: c["status"] for c in body["components"]}["api"] == "outage"


def test_readyz_lists_its_components(client: TestClient) -> None:
    assert client.get("/readyz").json()["components"] == {"database": "ok"}


# --- operators ----------------------------------------------------------------------------------------------


def audit_of(db: Session, action: str) -> list[AuditLog]:
    db.expire_all()
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


def test_an_operator_opens_updates_and_resolves_an_incident(
    client: TestClient, world: dict[str, Any], db: Session
) -> None:
    assert client.get("/v1/status").json()["status"] == "operational"  # cached now
    created = client.post("/v1/operator/incidents", json=NEW, headers=OPERATOR)
    assert created.status_code == 201, created.text
    opened = created.json()
    assert (opened["status"], opened["created_by"], opened["resolved_at"]) == (
        "investigating",
        "ops@example.com",
        None,
    )
    # On the public page at once (this replica forgets its cache), without who posted it.
    public = client.get("/v1/status").json()
    assert public["status"] == "degraded"
    assert [i["title"] for i in public["incidents"]] == ["Policy decisions are slow"]
    assert "ops@example.com" not in json.dumps(public)

    update = {"message": "A slow query; fix deployed.", "status": "monitoring", "severity": "sev3"}
    path = f"/v1/operator/incidents/{opened['id']}/updates"
    assert client.post(path, json=update, headers=OPERATOR).json()["severity"] == "sev3"
    resolved = client.post(path, json={"message": "Back to normal.", "status": "resolved"}, headers=OPERATOR)
    assert resolved.status_code == 200 and resolved.json()["resolved_at"] is not None
    assert [u["status"] for u in resolved.json()["updates"]] == ["resolved", "monitoring", "investigating"]
    assert client.post(path, json={"message": "again"}, headers=OPERATOR).status_code == 409
    assert client.get("/v1/status").json()["status"] == "operational"

    listed = client.get("/v1/operator/incidents", headers=OPERATOR).json()
    assert [i["id"] for i in listed["incidents"]] == [opened["id"]] and "api" in listed["components"]
    created_entries, updates = audit_of(db, "incident.create"), audit_of(db, "incident.update")
    assert [e.tenant_id for e in created_entries] == ["devleaps"] and len(updates) == 2
    assert created_entries[0].details["severity"] == "sev2" and created_entries[0].target == opened["id"]


def test_an_unknown_incident_is_not_found(client: TestClient, world: dict[str, Any]) -> None:
    missing = f"/v1/operator/incidents/{uuid.uuid4()}"
    assert client.post(f"{missing}/updates", json={"message": "x"}, headers=OPERATOR).status_code == 404
    assert client.post(f"{missing}/notification-draft", headers=OPERATOR).status_code == 404


def test_an_incident_resolved_a_week_ago_leaves_the_page(
    client: TestClient, world: dict[str, Any], db: Session
) -> None:
    old = incident("sev2", ["api"], status="resolved")
    old.resolved_at = datetime.now(UTC) - timedelta(days=8)
    db.add(old)
    db.commit()
    assert client.get("/v1/status").json()["incidents"] == []
    assert len(client.get("/v1/operator/incidents", headers=OPERATOR).json()["incidents"]) == 1


@pytest.mark.parametrize("headers", [ACME_OWNER, HOME_OWNER, ACME_DEV, {}])
def test_everyone_else_is_refused_the_incidents(
    client: TestClient, world: dict[str, Any], db: Session, headers: dict[str, str]
) -> None:
    expected = 401 if not headers else 403
    some = uuid.uuid4()
    assert client.get("/v1/operator/incidents", headers=headers).status_code == expected
    assert client.post("/v1/operator/incidents", json=NEW, headers=headers).status_code == expected
    update = {"message": "x"}
    assert (
        client.post(f"/v1/operator/incidents/{some}/updates", json=update, headers=headers).status_code
        == expected
    )
    assert (
        client.post(f"/v1/operator/incidents/{some}/notification-draft", headers=headers).status_code
        == expected
    )
    assert db.scalars(select(Incident)).all() == []


# --- customer notification: drafted, never sent -------------------------------------------------------------


def test_the_notification_is_a_draft_to_the_tenant_admins(
    client: TestClient, world: dict[str, Any], db: Session
) -> None:
    opened = client.post("/v1/operator/incidents", json=NEW, headers=OPERATOR).json()
    response = client.post(f"/v1/operator/incidents/{opened['id']}/notification-draft", headers=OPERATOR)
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft["sent"] is False and "never sends" in draft["note"]
    assert draft["subject"] == "[Tempa] Investigating: Policy decisions are slow"
    assert draft["to"] == ["ops@example.com"]
    assert draft["bcc"] == ["owner@acme.example", "owner@example.com"]
    assert "Decisions take several seconds." in draft["body"] and "/status" in draft["body"]
    assert "SEV2" in draft["body"] and "MCP server and proxy" in draft["body"]
    # Only the tenants asked for; a suspended tenant's admins are left out.
    only = client.post(
        f"/v1/operator/incidents/{opened['id']}/notification-draft",
        json={"tenants": ["acme"]},
        headers=OPERATOR,
    )
    assert only.json()["bcc"] == ["owner@acme.example"]
    assert client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR).status_code == 200
    suspended = client.post(f"/v1/operator/incidents/{opened['id']}/notification-draft", headers=OPERATOR)
    assert suspended.json()["bcc"] == ["owner@example.com"]
    # Audited with the number of recipients, never their addresses.
    entries = audit_of(db, "incident.notification_draft")
    assert [e.details["recipients"] for e in entries] == [2, 1, 1]
    assert all("@" not in json.dumps(e.details) for e in entries)


# --- MCP ----------------------------------------------------------------------------------------------------


def test_mcp_incident_tools(client: TestClient, world: dict[str, Any]) -> None:
    ops = entra_token("ops@example.com", [])
    ok, opened = mcp_call(client, ops, "create_incident", **NEW)
    assert ok and opened["status"] == "investigating"
    ok, updated = mcp_call(
        client, ops, "post_incident_update", incident_id=opened["id"], message="Fixed.", status="resolved"
    )
    assert ok and updated["status"] == "resolved"
    ok, status = mcp_call(client, ops, "get_status")
    assert ok and status["incidents"][0]["status"] == "resolved"
    owner = entra_token("owner@example.com", ["grp-platform-owners"])
    ok, text = mcp_call(client, owner, "create_incident", **NEW)
    assert not ok and "403" in text
