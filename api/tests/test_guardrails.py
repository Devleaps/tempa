"""The Guardrails page (gap audit 5.4 step 7): per node of the viewer's part of the tree the policy bundles in
force with their lock and where they come from, the fail mode, the engaged kill switches and the kill list,
and how each harness carries a deny, an ask and a lock. Read-only, for whoever reads the config."""

from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tempa_api.db.models import ConfigVersion
from tempa_api.db.rls import bind_tenant
from tempa_api.services import guardrails
from tests.auth_helpers import auth, entra_token
from tests.test_mcp_server import call

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
AUDITOR = entra_token("audit@example.com", ["grp-auditors"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
DEV = entra_token("dev@example.com", ["grp-platform"])

EVERY_NODE = {"devleaps", "opco-nl", "dept-delivery", "team-platform", "team-data", "opco-sr"}
NL_SUBTREE = {"opco-nl", "dept-delivery", "team-platform", "team-data"}
PLATFORM = "devleaps.opco-nl.dept-delivery.team-platform"


def read(client: TestClient, token: str = OWNER, **params: str) -> dict[str, Any]:
    response = client.get("/v1/guardrails", params=params, headers=auth(token))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def by_node(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["node"]: n for n in body["nodes"]}


def test_a_platform_owner_sees_every_nodes_bundles_with_lock_and_source(
    client: TestClient, published: ConfigVersion
) -> None:
    body = read(client)
    assert body["live"]["ref"] == "fixture1"
    nodes = by_node(body)
    assert set(nodes) == EVERY_NODE
    assert nodes["devleaps"]["policies"] == [
        {"name": "universal", "set_at": "devleaps", "mode": "locked", "pack": None}
    ]
    platform = nodes["team-platform"]
    assert platform["path"] == PLATFORM and platform["via"] == "live"
    assert platform["policies"] == [
        {"name": "universal", "set_at": "devleaps", "mode": "locked", "pack": None},
        {"name": "python_uv", "set_at": PLATFORM, "mode": "locked", "pack": None},
    ]
    assert platform["default_decision"] == "ask"
    # Nobody set a fail mode: the resolver's default, open at the tenant.
    assert platform["fail_mode"] == {"value": "ask", "set_at": "devleaps", "mode": "open"}
    assert platform["exceptions"] == 0
    assert body["kill_switches"] == [] and body["kill_list"] == []


def test_every_harness_says_how_it_carries_a_deny_an_ask_and_a_lock(
    client: TestClient, published: ConfigVersion
) -> None:
    harnesses = {h["id"]: h for h in read(client)["harnesses"]}
    assert {"claude-code", "codex", "gemini-cli", "copilot"} <= set(harnesses)
    claude = harnesses["claude-code"]
    assert claude["fail_mode"] == "closed"
    for capability in ("deny", "ask", "lock_down"):
        assert claude["capabilities"][capability]["level"] in {"enforced", "degraded", "advisory"}
    assert harnesses["codex"]["fail_mode"] != "closed"


def test_a_node_admin_sees_their_subtree_only(client: TestClient, published: ConfigVersion) -> None:
    assert set(by_node(read(client, NL_ADMIN))) == NL_SUBTREE


def test_a_team_lead_sees_their_team_only(client: TestClient, published: ConfigVersion) -> None:
    body = read(client, LEAD)
    assert set(by_node(body)) == {"team-platform"}
    # Where a bundle comes from is a path above the team: named, but not opened.
    assert by_node(body)["team-platform"]["policies"][0]["set_at"] == "devleaps"


def test_a_node_narrows_it_to_that_subtree(client: TestClient, published: ConfigVersion) -> None:
    """The team hub links to `/guardrails?node=<id>` (gap audit 5.4 step 6)."""
    assert set(by_node(read(client, OWNER, node="opco-nl"))) == NL_SUBTREE
    assert set(by_node(read(client, NL_ADMIN, node="team-platform"))) == {"team-platform"}
    assert set(by_node(read(client, LEAD, node="team-platform"))) == {"team-platform"}


def test_a_node_outside_the_scope_is_refused_and_an_unknown_one_is_not_found(
    client: TestClient, published: ConfigVersion
) -> None:
    for token, node in ((LEAD, "team-data"), (LEAD, "devleaps"), (NL_ADMIN, "opco-sr")):
        response = client.get("/v1/guardrails", params={"node": node}, headers=auth(token))
        assert response.status_code == 403, (node, response.text)
    unknown = client.get("/v1/guardrails", params={"node": "no-such-team"}, headers=auth(OWNER))
    assert unknown.status_code == 404


def test_an_auditor_reads_it(client: TestClient, published: ConfigVersion) -> None:
    assert set(by_node(read(client, AUDITOR))) == EVERY_NODE


def test_a_developer_and_an_anonymous_caller_are_refused(
    client: TestClient, published: ConfigVersion
) -> None:
    assert client.get("/v1/guardrails", headers=auth(DEV)).status_code == 403
    assert client.get("/v1/guardrails").status_code == 401


def test_kill_switches_show_where_they_cover_the_viewers_nodes(
    client: TestClient, published: ConfigVersion
) -> None:
    engaged = client.post(
        "/v1/config/kill-switches",
        json={"node": "team-data", "mode": "minimal", "reason": "bad release"},
        headers=auth(NL_ADMIN),
    )
    assert engaged.status_code == 201, engaged.text
    body = read(client)
    assert [(s["node"], s["mode"]) for s in body["kill_switches"]] == [("team-data", "minimal")]
    data = by_node(body)["team-data"]
    # The minimal profile: no bundles, every call asked.
    assert data["via"] == "minimal" and data["policies"] == [] and data["default_decision"] == "ask"
    # A team lead of another team does not see a switch on team-data.
    assert read(client, LEAD)["kill_switches"] == []


def test_a_tenant_kill_switch_shows_to_a_team_lead(client: TestClient, published: ConfigVersion) -> None:
    body = {"mode": "minimal", "reason": "incident"}
    assert client.post("/v1/config/kill-switches", json=body, headers=auth(OWNER)).status_code == 201
    switches = read(client, LEAD)["kill_switches"]
    assert [(s["node"], s["mode"]) for s in switches] == [(None, "minimal")]


def test_withdrawn_assets_are_listed(client: TestClient, published: ConfigVersion) -> None:
    body = {"kind": "bundle", "name": "python_uv", "reason": "too strict"}
    assert client.post("/v1/kill-list", json=body, headers=auth(OWNER)).status_code == 201
    listed = read(client, AUDITOR)
    assert [(e["kind"], e["name"], e["reason"]) for e in listed["kill_list"]] == [
        ("bundle", "python_uv", "too strict")
    ]
    # Withdrawn from every profile: the team no longer gets it.
    assert [p["name"] for p in by_node(listed)["team-platform"]["policies"]] == ["universal"]


def test_without_a_live_config_there_are_no_nodes(db: Session) -> None:
    bind_tenant(db, "devleaps")
    body = guardrails.overview(db, "devleaps", datetime.now(UTC), lambda _: True)
    assert body["live"] is None and body["nodes"] == [] and body["kill_switches"] == []
    assert body["harnesses"], "the harness matrix does not depend on the config"


def test_the_mcp_tool_gives_the_same_answer(client: TestClient, published: ConfigVersion) -> None:
    ok, body = call(client, LEAD, "get_guardrails")
    assert ok, body
    assert {n["node"] for n in body["nodes"]} == {"team-platform"}
    ok, text = call(client, DEV, "get_guardrails")
    assert not ok and "403" in text
    ok, body = call(client, NL_ADMIN, "get_guardrails", node="team-data")
    assert ok, body
    assert {n["node"] for n in body["nodes"]} == {"team-data"}
    ok, text = call(client, LEAD, "get_guardrails", node="team-data")
    assert not ok and "403" in text
