"""Fail mode as a tenant setting (TEMPA-294): set through the tree editor and its MCP tools with the same role
checks, locked at the tenant node so no level below can loosen it, and served in the effective profile as the
offline rules the CLI applies when it cannot get a decision."""

from typing import Any

from fastapi.testclient import TestClient

from tempa_api.db.models import ConfigVersion
from tests.auth_helpers import entra_token
from tests.test_draft_tree import ADD_WEB, edited
from tests.test_drafts import AUDITOR, DEV, LEAD, OWNER, OWNER_TOKEN, managed, new_draft, publish
from tests.test_mcp_server import call

LEAD_TOKEN = entra_token("lead@example.com", ["grp-platform-leads"])
CLOSED_AT_TENANT = {
    "op": "set_setting",
    "node": "devleaps",
    "key": "fail_mode",
    "mode": "locked",
    "value": "closed",
}


def effective(client: TestClient, node: str) -> dict[str, Any]:
    response = client.get(f"/v1/nodes/{node}/effective", headers=OWNER)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_the_catalogue_describes_fail_mode(client: TestClient, published: ConfigVersion) -> None:
    body = client.get("/v1/config/settings-catalogue", headers=AUDITOR).json()
    keys = [s["key"] for s in body["settings"]]
    # Next to the other guardrail setting.
    assert keys.index("fail_mode") == keys.index("default_decision") + 1
    spec = next(s for s in body["settings"] if s["key"] == "fail_mode")
    assert spec["value_schema"] == {"enum": ["ask", "closed"]} and spec["default"] == "ask"
    assert spec["modes"] == ["locked", "open"] and spec["widget"] == "select"
    assert "Codex" in spec["description"] and "Copilot" in spec["description"]


def test_closed_at_the_tenant_publishes_an_offline_deny_everywhere(
    client: TestClient, published: ConfigVersion
) -> None:
    managed(client)
    did = new_draft(client)["id"]
    body = edited(client, did, CLOSED_AT_TENANT)
    assert body["valid"] is True, body
    response = publish(client, did)
    assert response.status_code == 200, response.text
    for node in ("devleaps", "team-platform"):
        profile = effective(client, node)["profile"]
        assert profile["settings"]["fail_mode"]["value"] == "closed"
        assert profile["settings"]["fail_mode"]["why"] == {
            "node": "devleaps",
            "mode": "locked",
            "version": profile["version"],
        }
        assert profile["offline"]["default_decision"] == "deny"
        assert "Read" in profile["offline"]["allow_tools"]
    coverage = effective(client, "team-platform")["coverage"]
    assert coverage["fail_mode"] == {"setting": "closed", "fails_open": ["codex", "gemini-cli", "copilot"]}


def test_a_lock_at_the_tenant_cannot_be_overridden_below(
    client: TestClient, published: ConfigVersion
) -> None:
    managed(client)
    did = new_draft(client)["id"]
    loosen = {"op": "set_setting", "node": "team-web", "key": "fail_mode", "value": "ask"}
    body = edited(client, did, CLOSED_AT_TENANT, ADD_WEB, loosen)
    assert body["valid"] is False
    messages = [issue["message"] for issue in body["issues"]]
    assert "fail_mode is locked at 'devleaps'; 'team-web' cannot change it" in messages, messages
    assert publish(client, did).status_code == 422


def test_the_mcp_draft_tools_set_it_for_platform_owners_only(
    client: TestClient, published: ConfigVersion
) -> None:
    ok, draft = call(client, OWNER_TOKEN, "create_draft", title="Fail closed")
    assert ok, draft
    did = draft["id"]
    ok, body = call(
        client,
        OWNER_TOKEN,
        "draft_set_setting",
        draft_id=did,
        node="devleaps",
        key="fail_mode",
        mode="locked",
        value="closed",
    )
    assert ok and body["valid"] is True, body
    ok, text = call(
        client, OWNER_TOKEN, "draft_set_setting", draft_id=did, node="devleaps", key="fail_mode", value="open"
    )
    assert not ok and "fail_mode must be ask or closed" in text
    ok, text = call(
        client,
        LEAD_TOKEN,
        "draft_set_setting",
        draft_id=did,
        node="devleaps",
        key="fail_mode",
        value="ask",
    )
    assert not ok and "403" in text


def test_the_tree_editor_refuses_roles_below_platform_owner(
    client: TestClient, published: ConfigVersion
) -> None:
    did = new_draft(client)["id"]
    for headers in (LEAD, AUDITOR, DEV):
        response = client.post(
            f"/v1/config/drafts/{did}/tree", json={"operations": [CLOSED_AT_TENANT]}, headers=headers
        )
        assert response.status_code == 403
