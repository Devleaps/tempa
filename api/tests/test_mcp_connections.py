"""Connected apps (TEMPA-099): a person sees the MCP clients connected as them and disconnects one.

Ann (Google, acme) connects two MCP clients with Tempa's sign-in (the flow of tests/test_mcp_oauth.py).
"""

import json
import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import AuditLog
from tests.auth_helpers import auth, entra_token
from tests.test_google_github_login import google_login
from tests.test_mcp_oauth import (
    LOOPBACK,
    MCP_HOST,
    acme,
    ann,
    connect,
    fakes,
    https,
    mcp,
    new_client,
    refresh,
)
from tests.test_mcp_server import HEADERS

__all__ = ["acme", "ann", "fakes", "https"]  # fixtures


def call_tool(client: TestClient, token: str, name: str, **arguments: Any) -> tuple[bool, Any]:
    params = {"name": name, "arguments": arguments}
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
        headers=HEADERS | MCP_HOST | auth(token),
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    text = result["content"][0]["text"] if result.get("content") else ""
    if result.get("isError"):
        return False, text
    return True, result.get("structuredContent", {}).get("result", json.loads(text) if text else None)


def test_a_person_lists_and_disconnects_their_connections(https: TestClient, ann: None, db: Session) -> None:
    claude = connect(https)
    cli = connect(https, new_client(https, LOOPBACK, client_name="Claude Code"))
    ok, listed = call_tool(https, claude["access_token"], "list_mcp_connections")
    assert ok and listed["tenant"] == "acme"
    connections = {c["client_name"]: c for c in listed["connections"]}
    assert set(connections) == {"Claude", "Claude Code"}
    first = connections["Claude"]
    assert (first["redirect_host"], first["provider"], first["scopes"]) == (
        "claude.ai",
        "google",
        ["mcp", "offline_access"],
    )
    assert connections["Claude Code"]["redirect_host"] == "localhost:33418"
    assert set(first) == {  # no token, code or PKCE challenge in the answer
        "id",
        "client_id",
        "client_name",
        "redirect_host",
        "scopes",
        "provider",
        "connected_at",
        "last_used_at",
        "ends_at",
        "status",
    }

    ok, ended = call_tool(
        https,
        claude["access_token"],
        "disconnect_mcp_connection",
        connection_id=connections["Claude Code"]["id"],
    )
    assert ok and ended["connection"]["status"] == "revoked"
    assert mcp(https, cli["access_token"]).status_code == 401
    assert refresh(https, cli["client"], cli["refresh_token"]).json()["error"] == "invalid_grant"
    assert mcp(https, claude["access_token"]).status_code == 200  # the other one stays
    ok, listed = call_tool(https, claude["access_token"], "list_mcp_connections")
    assert ok and [c["client_name"] for c in listed["connections"]] == ["Claude"]

    db.expire_all()
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "mcp.token_revoke")).one()
    assert (entry.tenant_id, entry.actor, entry.channel, entry.details["reason"]) == (
        "acme",
        google_login().email,
        "mcp",
        "disconnected by the person",
    )


def test_only_your_own_live_connections(https: TestClient, ann: None) -> None:
    tokens = connect(https)
    ok, listed = call_tool(https, tokens["access_token"], "list_mcp_connections")
    assert ok
    mine = listed["connections"][0]["id"]
    for unknown in (str(uuid.uuid4()), "not-an-id"):
        ok, text = call_tool(
            https, tokens["access_token"], "disconnect_mcp_connection", connection_id=unknown
        )
        assert not ok and "404" in text
    # Someone else, in another tenant, has no connections and cannot end Ann's.
    owner = entra_token("owner@example.com", ["grp-platform-owners"])
    assert https.get("/v1/me/mcp-connections", headers=auth(owner)).json()["connections"] == []
    response = https.post(f"/v1/me/mcp-connections/{mine}/revoke", headers=auth(owner))
    assert response.status_code == 404
    # Disconnecting the connection itself works, and then it is gone.
    ok, _ = call_tool(https, tokens["access_token"], "disconnect_mcp_connection", connection_id=mine)
    assert ok
    assert mcp(https, tokens["access_token"]).status_code == 401
