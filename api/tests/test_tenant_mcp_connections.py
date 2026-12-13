"""Connected apps of the whole tenant: a platform owner sees every member's MCP connections and ends one.

Ann and Bob (Google, acme) each connect an MCP client with Tempa's sign-in (the flow of
tests/test_mcp_oauth.py). Ann is made platform owner of acme; Bob stays a member without roles.
"""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from tempa_api.db.models import AuditLog, Member, Node, User
from tests.auth_helpers import auth, entra_token
from tests.test_google_github_login import DOMAIN, google_login, member
from tests.test_mcp_connections import call_tool
from tests.test_mcp_oauth import Fakes, acme, ann, connect, fakes, https, mcp, refresh

__all__ = ["acme", "ann", "fakes", "https"]  # fixtures

BOB = google_login(f"bob@{DOMAIN}", subject="g-bob")


def make_owner(db: Session, email: str) -> None:
    user = db.scalars(select(User).where(User.tenant_id == "acme", User.email == email)).one()
    root = db.scalars(select(Node).where(Node.tenant_id == "acme", Node.kind == "tenant")).one()
    db.add(Member(user_id=user.id, node_id=root.id, role="platform_owner", source="manual"))
    db.commit()


def test_a_platform_owner_sees_and_ends_everyones_connections(
    https: TestClient, ann: None, fakes: Fakes, owner_engine: Engine, db: Session
) -> None:
    mine = connect(https)
    member(owner_engine, BOB, "acme")
    fakes.google.identity = BOB
    bobs = connect(https)

    # Without a role, Ann gets no one's connections.
    ok, text = call_tool(https, mine["access_token"], "list_tenant_mcp_connections")
    assert not ok and "403" in text

    make_owner(db, google_login().email)
    ok, listed = call_tool(https, mine["access_token"], "list_tenant_mcp_connections")
    assert ok and listed["tenant"] == "acme"
    people = {c["person"]["email"]: c for c in listed["connections"]}
    assert set(people) == {google_login().email, BOB.email}
    assert people[BOB.email]["person"]["name"] == "Ann"  # the fake Google names everyone Ann
    assert "access_token" not in str(listed) and "refresh" not in str(people[BOB.email])

    ok, ended = call_tool(
        https, mine["access_token"], "disconnect_tenant_mcp_connection", connection_id=people[BOB.email]["id"]
    )
    assert ok and ended["connection"]["status"] == "revoked"
    assert ended["connection"]["person"]["email"] == BOB.email
    assert mcp(https, bobs["access_token"]).status_code == 401
    assert refresh(https, bobs["client"], bobs["refresh_token"]).json()["error"] == "invalid_grant"
    assert mcp(https, mine["access_token"]).status_code == 200  # Ann's own stays

    db.expire_all()
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "mcp.token_revoke")).one()
    assert (entry.tenant_id, entry.actor, entry.details["reason"]) == (
        "acme",
        google_login().email,
        "disconnected by a platform owner",
    )


def test_a_connection_of_another_tenant_or_an_unknown_id_is_404(https: TestClient, ann: None) -> None:
    tokens = connect(https)
    ok, listed = call_tool(https, tokens["access_token"], "list_mcp_connections")
    assert ok
    anns = listed["connections"][0]["id"]
    # The home tenant's platform owner sees only the home tenant's connections and cannot end Ann's.
    owner = entra_token("owner@example.com", ["grp-platform-owners"])
    answer = https.get("/v1/tenant/mcp-connections", headers=auth(owner))
    assert answer.status_code == 200 and answer.json()["connections"] == []
    for unknown in (anns, str(uuid.uuid4()), "not-an-id"):
        response = https.post(f"/v1/tenant/mcp-connections/{unknown}/revoke", headers=auth(owner))
        assert response.status_code == 404
    assert mcp(https, tokens["access_token"]).status_code == 200


def test_a_member_without_the_role_cannot_end_someone_elses_connection(
    https: TestClient, ann: None, fakes: Fakes, owner_engine: Engine
) -> None:
    mine = connect(https)
    member(owner_engine, BOB, "acme")
    fakes.google.identity = BOB
    bobs = connect(https)
    ok, listed = call_tool(https, bobs["access_token"], "list_mcp_connections")
    assert ok
    ok, text = call_tool(
        https,
        mine["access_token"],
        "disconnect_tenant_mcp_connection",
        connection_id=listed["connections"][0]["id"],
    )
    assert not ok and "403" in text
    assert mcp(https, bobs["access_token"]).status_code == 200
