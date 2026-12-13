"""Switching an MCP connection's tenant (TEMPA-093).

Ann (Google) belongs to acme and devleaps. She connects an MCP client to acme with Tempa's sign-in, then asks
it to work in devleaps: the connection moves, the token for acme stops at once, the client's refresh gives a
token for devleaps, and no token ever works in both.
"""

import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token as issue_device_token
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, Device, McpGrant, McpRefreshToken, Tenant
from tempa_api.db.rls import bind_tenant
from tests.auth_helpers import auth, entra_token
from tests.test_google_github_login import google_login, member
from tests.test_login_policy import set_policy
from tests.test_mcp_oauth import (
    MCP_HOST,
    SAME_ORIGIN,
    McpClientApp,
    acme,
    allow,
    ann,
    back_at_client,
    exchange,
    fakes,
    https,
    mcp,
    new_client,
    refresh,
    sign_in,
)
from tests.test_mcp_server import HEADERS

__all__ = ["acme", "ann", "fakes", "https"]  # fixtures


def call_tool(client: TestClient, token: str, name: str, **arguments: Any) -> tuple[bool, Any]:
    response = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        headers=HEADERS | MCP_HOST | auth(token),
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    text = result["content"][0]["text"] if result.get("content") else ""
    if result.get("isError"):
        return False, text
    return True, result.get("structuredContent", {}).get("result", json.loads(text) if text else None)


@pytest.fixture
def two(ann: None, owner_engine: Engine) -> None:
    """Ann belongs to devleaps too."""
    member(owner_engine, google_login(), "devleaps")


def allow_also(client: TestClient, app: McpClientApp, tenants: tuple[str, ...]) -> str:
    """Allow on the consent page, ticking `tenants` as the other tenants the connection may switch to."""
    data = {"decision": "allow", "also_tenant": list(tenants)}
    response = client.post("/v1/auth/mcp/consent", data=data, headers=SAME_ORIGIN)
    return back_at_client(response, app)["code"]


def connect_to(client: TestClient, tenant: str, also: tuple[str, ...] = (), **params: Any) -> dict[str, Any]:
    """Connect a new client, choosing `tenant` on the choice page and allowing `also` on the consent page;
    the token response and the client."""
    app = new_client(client)
    choice = sign_in(client, app, **params)
    assert choice.status_code == 200 and "Choose an organisation" in choice.text, choice.text
    consent = client.post("/v1/auth/choose", data={"tenant": tenant})
    assert consent.status_code == 200 and "Allow access to Tempa" in consent.text, consent.text
    response = exchange(client, app, allow_also(client, app, also) if also else allow(client, app))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json() | {"client": app}
    return body


def grants_in(owner_engine: Engine, tenant: str) -> list[tuple[str, str | None]]:
    with Session(owner_engine) as session:
        bind_tenant(session, tenant)
        return [
            (g.status, g.revoked_reason)
            for g in session.scalars(select(McpGrant).order_by(McpGrant.created_at))
        ]


def refresh_tokens_in(owner_engine: Engine, tenant: str) -> int:
    with Session(owner_engine) as session:
        bind_tenant(session, tenant)
        return int(session.scalar(select(func.count()).select_from(McpRefreshToken)) or 0)


def test_a_connection_moves_to_another_tenant(
    https: TestClient, two: None, db: Session, owner_engine: Engine
) -> None:
    tokens = connect_to(https, "acme", also=("devleaps",))
    app: McpClientApp = tokens["client"]
    ok, listed = call_tool(https, tokens["access_token"], "list_tenants")
    assert ok and listed["current"] == "acme"
    assert {t["id"] for t in listed["tenants"]} == {"acme", "devleaps"}

    ok, switched = call_tool(https, tokens["access_token"], "switch_tenant", tenant="devleaps")
    assert ok, switched
    assert (switched["tenant"], switched["previous"], switched["switched"]) == ("devleaps", "acme", True)

    # The token for acme stops at once, telling the client to renew it.
    stopped = mcp(https, tokens["access_token"])
    assert stopped.status_code == 401 and "moved to tenant devleaps" in stopped.text
    assert 'error="invalid_token"' in stopped.headers["www-authenticate"]
    # The client's refresh token now belongs to the connection in devleaps.
    renewed = refresh(https, app, tokens["refresh_token"])
    assert renewed.status_code == 200, renewed.text
    token = renewed.json()["access_token"]
    ok, listed = call_tool(https, token, "list_tenants")
    assert ok and listed["current"] == "devleaps"
    # Never both: the new token is bound to devleaps, the old one works nowhere.
    other = mcp(https, token, **{"X-Tempa-Tenant": "acme"})
    assert other.status_code == 403 and "signed in to tenant devleaps" in other.text
    assert mcp(https, tokens["access_token"], **{"X-Tempa-Tenant": "devleaps"}).status_code == 403

    assert grants_in(owner_engine, "acme") == [("revoked", "moved to tenant devleaps")]
    assert grants_in(owner_engine, "devleaps") == [("active", None)]
    assert (refresh_tokens_in(owner_engine, "acme"), refresh_tokens_in(owner_engine, "devleaps")) == (0, 2)
    for tenant in ("acme", "devleaps"):
        [row] = db.scalars(
            select(AuditLog).where(AuditLog.tenant_id == tenant, AuditLog.action == "mcp.tenant_switch")
        ).all()
        assert (row.actor, row.channel, row.target) == (google_login().email, "mcp", app.client_id)
        assert (row.details["from"], row.details["to"]) == ("acme", "devleaps")

    # And back again, the same way.
    ok, back = call_tool(https, token, "switch_tenant", tenant="acme")
    assert ok and back["tenant"] == "acme"
    again = refresh(https, app, renewed.json()["refresh_token"])
    assert again.status_code == 200, again.text
    ok, listed = call_tool(https, again.json()["access_token"], "list_tenants")
    assert ok and listed["current"] == "acme"


def test_the_same_tenant_changes_nothing(https: TestClient, two: None) -> None:
    tokens = connect_to(https, "acme", also=("devleaps",))
    ok, body = call_tool(https, tokens["access_token"], "switch_tenant", tenant="acme")
    assert ok and body == {"tenant": "acme", "previous": "acme", "switched": False}
    assert mcp(https, tokens["access_token"]).status_code == 200


# --- consent per tenant (#579) -----------------------------------------------------------------------------


def consented(owner_engine: Engine, tenant: str) -> list[list[str] | None]:
    with Session(owner_engine) as session:
        bind_tenant(session, tenant)
        return [g.consented_tenants for g in session.scalars(select(McpGrant).order_by(McpGrant.created_at))]


def test_the_consent_page_offers_the_other_tenants_unticked(https: TestClient, two: None) -> None:
    app = new_client(https)
    sign_in(https, app)
    page = https.post("/v1/auth/choose", data={"tenant": "acme"})
    assert page.status_code == 200 and "Allow access to Tempa" in page.text
    assert '<input type="checkbox" name="also_tenant" value="devleaps">' in page.text
    assert 'value="acme"' not in page.text.split("also_tenant", 1)[1]  # not the tenant it connects to


def test_a_switch_to_a_tenant_not_allowed_at_consent_is_refused(
    https: TestClient, two: None, owner_engine: Engine
) -> None:
    """Ann allowed the client in acme only: devleaps, where she is a member too, needs her consent there."""
    tokens = connect_to(https, "acme")
    assert consented(owner_engine, "acme") == [["acme"]]
    ok, text = call_tool(https, tokens["access_token"], "switch_tenant", tenant="devleaps")
    assert not ok and "403" in text and "did not allow this connection in devleaps" in text, text
    assert "Connect again" in text
    assert grants_in(owner_engine, "acme") == [("active", None)]
    assert grants_in(owner_engine, "devleaps") == []
    assert mcp(https, tokens["access_token"]).status_code == 200  # nothing changed


def test_the_allowed_tenants_move_with_the_connection(
    https: TestClient, two: None, owner_engine: Engine
) -> None:
    tokens = connect_to(https, "acme", also=("devleaps",))
    assert consented(owner_engine, "acme") == [["acme", "devleaps"]]
    ok, _ = call_tool(https, tokens["access_token"], "switch_tenant", tenant="devleaps")
    assert ok
    assert consented(owner_engine, "devleaps") == [["acme", "devleaps"]]


def test_only_the_persons_own_tenants_can_be_allowed(
    https: TestClient, two: None, db: Session, owner_engine: Engine
) -> None:
    """A tampered consent naming a tenant Ann is not in (or none at all) allows nothing there."""
    db.add(Tenant(id="globex", name="Globex", platform_settings={}))
    db.commit()
    connect_to(https, "acme", also=("globex", "devleaps", "nowhere"))
    assert consented(owner_engine, "acme") == [["acme", "devleaps"]]


def test_a_connection_from_before_consent_per_tenant_stays_in_its_tenant(
    https: TestClient, two: None, owner_engine: Engine
) -> None:
    """A grant made before #579 holds no consented tenants: no switch until the person connects again."""
    tokens = connect_to(https, "acme", also=("devleaps",))
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        session.execute(update(McpGrant).values(consented_tenants=None))
        session.commit()
    ok, text = call_tool(https, tokens["access_token"], "switch_tenant", tenant="devleaps")
    assert not ok and "403" in text and "did not allow this connection in devleaps" in text
    assert grants_in(owner_engine, "acme") == [("active", None)]


def test_a_tenant_the_person_is_not_in_is_refused(https: TestClient, ann: None, db: Session) -> None:
    db.add(Tenant(id="globex", name="Globex", platform_settings={}))
    db.commit()
    app = new_client(https)
    consent = sign_in(https, app)
    tokens = exchange(https, app, allow(https, app)).json()
    assert "Allow access" in consent.text
    for target in ("globex", "nowhere"):
        ok, text = call_tool(https, tokens["access_token"], "switch_tenant", tenant=target)
        assert not ok and f"403: You are not a member of tenant {target}" in text
    assert mcp(https, tokens["access_token"]).status_code == 200  # nothing changed


def test_a_suspended_tenant_is_refused(
    https: TestClient, two: None, db: Session, owner_engine: Engine
) -> None:
    tokens = connect_to(https, "acme", also=("devleaps",))
    db.execute(update(Tenant).where(Tenant.id == "devleaps").values(status="suspended"))
    db.commit()
    ok, text = call_tool(https, tokens["access_token"], "switch_tenant", tenant="devleaps")
    assert not ok and "403" in text and "suspended" in text
    assert grants_in(owner_engine, "acme") == [("active", None)]


def test_the_target_tenants_login_policy_applies(
    https: TestClient, two: None, db: Session, owner_engine: Engine
) -> None:
    tokens = connect_to(https, "acme", also=("devleaps",))
    set_policy(db, "devleaps", {"allowed_providers": ["entra"]})
    ok, text = call_tool(https, tokens["access_token"], "switch_tenant", tenant="devleaps")
    assert not ok and "403" in text and "Connect again and sign in to devleaps" in text
    set_policy(db, "devleaps", {"require_mfa": True})
    ok, text = call_tool(https, tokens["access_token"], "switch_tenant", tenant="devleaps")
    assert not ok and "403" in text
    assert grants_in(owner_engine, "acme") == [("active", None)]
    assert mcp(https, tokens["access_token"]).status_code == 200


def test_without_a_refresh_token_the_client_connects_again(https: TestClient, two: None) -> None:
    tokens = connect_to(https, "acme", also=("devleaps",), scope="mcp")
    assert "refresh_token" not in tokens
    ok, text = call_tool(https, tokens["access_token"], "switch_tenant", tenant="devleaps")
    assert not ok and "409" in text and "no offline_access" in text


def test_pasted_tokens_say_what_to_do_instead(
    https: TestClient, two: None, settings: Settings, db: Session
) -> None:
    owner = entra_token("owner@example.com", ["grp-platform-owners"])
    ok, text = call_tool(https, owner, "switch_tenant", tenant="acme")
    assert not ok and "409" in text and "X-Tempa-Tenant: acme" in text
    user_id = uuid.UUID(https.get("/v1/me", headers=auth(owner)).json()["user_id"])
    device = Device(user_id=user_id, name="laptop")
    db.add(device)
    db.commit()
    token = issue_device_token(settings, user_id=user_id, device_id=device.id, tenant_id="devleaps")
    ok, text = call_tool(https, token, "switch_tenant", tenant="acme")
    assert not ok and "tempa login --tenant acme" in text
