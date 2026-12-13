"""Staged rollouts and kill switches (TEMPA-091): a version on canary nodes first, promoted or aborted; a kill
switch per tenant or node that serves the last known good version or the minimal profile; per node which
version it gets; audited; the same through MCP; and every profile signed, whatever serves it."""

import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigKillSwitch, ConfigRollout, ConfigVersion, Profile, Tenant
from tempa_api.profile import UserContext, minimal, resolve
from tempa_api.profile.signing import verify_profile
from tempa_api.services import rollout_state
from tempa_api.services.config import model_of
from tests.auth_helpers import auth, entra_token
from tests.test_drafts import AUDITOR, LEAD, NL_ADMIN, OWNER, OWNER_TOKEN, managed, new_draft, put
from tests.test_mcp_server import call
from tests.test_signed_profiles import DATA_DEV, PUBLIC, device_token, get
from tests.test_signed_profiles import signing as signing  # noqa: F401 (the signing key fixture)

DATA = "nodes/opco-nl/team-data/node.yaml"
DATA_YAML = """kind: team
id: team-data
name: Data
repos: [github.com/Devleaps/analytics]
groups:
  - { id: grp-data, role: developer, default: true }
settings:
  standards: { mode: extendable, add: [python-fastapi] }
"""
PLATFORM_DEV = entra_token("plat@example.com", ["grp-platform"])


def staged_draft(client: TestClient) -> str:
    managed(client)
    draft = new_draft(client, "Data standards")
    put(client, draft["id"], DATA, DATA_YAML)
    return str(draft["id"])


def publish(client: TestClient, draft: str, headers: dict[str, str] = OWNER, **body: Any) -> Any:
    return client.post(f"/v1/config/drafts/{draft}/publish", json=body, headers=headers)


def stage(client: TestClient, nodes: list[str] | None = None) -> dict[str, Any]:
    response = publish(client, staged_draft(client), canary=nodes or ["team-data"])
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def overview(client: TestClient, headers: dict[str, str] = OWNER) -> dict[str, Any]:
    response = client.get("/v1/config/rollout", headers=headers)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def by_node(view: dict[str, Any]) -> dict[str, tuple[str, str]]:
    return {n["node"]: (n["via"], n["version"]) for n in view["nodes"]}


def standards(client: TestClient, node: str) -> list[str]:
    body = client.get(f"/v1/nodes/{node}/effective", headers=OWNER).json()
    return [s["name"] for s in body["profile"]["standards"]]


def actions(db: Session) -> list[str]:
    db.expire_all()
    return list(db.scalars(select(AuditLog.action).order_by(AuditLog.id)))


def publish_fully(client: TestClient, path: str = "standards/extra.md") -> str:
    """A second published version (a draft published to everyone): its ref."""
    managed(client)
    draft = new_draft(client, "Second")
    put(client, draft["id"], path, "# Extra\n")
    response = publish(client, draft["id"])
    assert response.status_code == 200, response.text
    return str(response.json()["version"]["ref"])


# --- the selection (pure) -----------------------------------------------------------------------------------


def switch(node: str | None, mode: str) -> ConfigKillSwitch:
    return ConfigKillSwitch(id=uuid.uuid4(), tenant_id="t", node=node, mode=mode, reason="r", created_by="me")


def test_the_strictest_kill_switch_covers_a_node() -> None:
    path = ["devleaps", "opco-nl", "team-data"]
    team, opco, tenant = (
        switch("team-data", "last_good"),
        switch("opco-nl", "minimal"),
        switch(None, "last_good"),
    )
    state = rollout_state.State(switches=(team, opco, tenant))
    assert state.switch_for(path) is opco  # minimal before last_good
    assert rollout_state.State(switches=(team, tenant)).switch_for(path) is tenant  # then nearest the tenant
    assert rollout_state.State(switches=(team,)).switch_for(["devleaps", "opco-sr"]) is None


def test_the_minimal_profile_keeps_the_node_and_drops_everything_the_config_gives(
    published: ConfigVersion,
) -> None:
    profile = resolve(
        model_of(published),
        version="fixture1",
        user=UserContext(),
        repo=None,
        now=datetime.now(UTC),
        node_id="team-platform",
    ).profile
    assert profile.standards and profile.policies.bundles and profile.permissions.deny
    stripped = minimal(profile, "kill-switch:x")
    assert stripped.version == "kill-switch:x"
    assert (stripped.node, stripped.tenant, stripped.expires_at) == (
        profile.node,
        profile.tenant,
        profile.expires_at,
    )
    assert stripped.standards == stripped.skills == stripped.commands == stripped.agents == []
    assert stripped.mcp == []
    assert stripped.policies.bundles == [] and stripped.policies.default_decision == "ask"
    assert (stripped.permissions.allow, stripped.permissions.ask, stripped.permissions.deny) == ([], [], [])
    assert stripped.settings["default_decision"].value == "ask"
    assert stripped.telemetry.log_prompts is False and stripped.telemetry.log_tool_details is False


# --- staged rollouts ----------------------------------------------------------------------------------------


def test_a_staged_version_reaches_the_canary_nodes_only(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    platform_before = standards(client, "team-platform")
    staged = stage(client)
    assert staged["status"] == "published" and staged["version"]["status"] == "valid"
    assert staged["rollout"]["status"] == "active" and staged["rollout"]["nodes"] == ["team-data"]
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None and tenant.live_config_version_id == published.id  # live did not move
    view = overview(client)
    ref = staged["version"]["ref"]
    assert view["live"]["ref"] == "fixture1" and view["rollout"]["version"]["ref"] == ref
    nodes = by_node(view)
    assert nodes["team-data"] == ("canary", ref)
    assert nodes["team-platform"] == ("live", "fixture1") and nodes["devleaps"] == ("live", "fixture1")
    assert standards(client, "team-data") == ["git-and-pr", "security-basics", "python-fastapi"]
    assert standards(client, "team-platform") == platform_before
    stage_entry = db.scalars(select(AuditLog).where(AuditLog.action == "config.stage")).one()
    assert stage_entry.details["nodes"] == ["team-data"] and stage_entry.details["draft"] == staged["id"]
    assert "config.publish" not in actions(db)[-3:]


def test_canary_profiles_are_signed_and_cached_per_version(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    data = device_token(client, db, signing, DATA_DEV)
    platform = device_token(client, db, signing, PLATFORM_DEV)
    assert get(client, data).json()["version"] == "fixture1"
    staged = stage(client)
    canary = get(client, data).json()
    assert canary["version"] == staged["version"]["ref"] and verify_profile(canary, PUBLIC)
    assert "python-fastapi" in [s["name"] for s in canary["standards"]]
    other = get(client, platform).json()
    assert other["version"] == "fixture1" and verify_profile(other, PUBLIC)
    db.expire_all()
    cached = {str(v) for v in db.scalars(select(Profile.config_version_id))}
    assert cached == {str(published.id), staged["version"]["id"]}
    assert get(client, data).json()["version"] == staged["version"]["ref"]  # from the cache


def test_promote_makes_the_staged_version_live_everywhere(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    staged = stage(client)
    promoted = client.post("/v1/config/rollout/promote", headers=OWNER)
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["rollout"]["status"] == "promoted"
    assert promoted.json()["live"]["ref"] == staged["version"]["ref"]
    view = overview(client)
    assert view["rollout"] is None and view["live"]["ref"] == staged["version"]["ref"]
    assert {via for via, _ in by_node(view).values()} == {"live"}
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "config.publish")).all()[-1]
    assert entry.details["rollout"] == staged["rollout"]["id"] and entry.details["previous"] == "fixture1"
    assert client.post("/v1/config/rollout/promote", headers=OWNER).status_code == 404


def test_abort_sends_the_canary_nodes_back_to_live(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    stage(client)
    aborted = client.post("/v1/config/rollout/abort", json={"reason": "too noisy"}, headers=OWNER)
    assert aborted.status_code == 200 and aborted.json()["rollout"]["status"] == "aborted"
    assert by_node(overview(client))["team-data"] == ("live", "fixture1")
    assert standards(client, "team-data") == ["git-and-pr", "security-basics"]
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "config.rollout_abort")).one()
    assert entry.details["reason"] == "too noisy"
    assert overview(client)["recent"][0]["end_reason"] == "too noisy"


def test_one_rollout_at_a_time(client: TestClient, published: ConfigVersion) -> None:
    stage(client)
    second = new_draft(client, "Another")
    put(client, second["id"], "standards/extra.md", "# Extra\n")
    listed = client.get(f"/v1/config/drafts/{second['id']}", headers=OWNER).json()
    assert listed["publish"]["action"] == "rollout"
    refused = publish(client, second["id"])
    assert refused.status_code == 409 and refused.json()["action"] == "rollout"
    assert publish(client, second["id"], canary=["team-platform"]).status_code == 409


@pytest.mark.parametrize(
    ("nodes", "message"),
    [
        (["team-nowhere"], "no such node in the draft: team-nowhere"),
        (["devleaps"], "the tenant is every node"),
        ([" "], "name at least one canary node"),
    ],
)
def test_canary_nodes_are_checked(
    client: TestClient, published: ConfigVersion, db: Session, nodes: list[str], message: str
) -> None:
    draft = staged_draft(client)
    refused = publish(client, draft, canary=nodes)
    assert refused.status_code == 422 and message in refused.json()["detail"]
    db.expire_all()
    assert db.scalar(select(ConfigRollout)) is None
    assert client.get(f"/v1/config/drafts/{draft}", headers=OWNER).json()["status"] == "open"


def test_a_rollback_ends_the_rollout(client: TestClient, published: ConfigVersion, db: Session) -> None:
    stage(client)
    response = client.post("/v1/config/rollback", json={"sha": "fixture1"}, headers=OWNER)
    assert response.status_code == 200, response.text
    db.expire_all()
    rollout = db.scalars(select(ConfigRollout)).one()
    assert rollout.status == "aborted" and rollout.end_reason == "superseded: version fixture1 went live"
    assert by_node(overview(client))["team-data"] == ("live", "fixture1")


def test_only_publishers_stage_promote_and_abort(client: TestClient, published: ConfigVersion) -> None:
    draft = staged_draft(client)
    assert publish(client, draft, headers=NL_ADMIN, canary=["team-data"]).status_code == 403
    assert publish(client, draft, canary=["team-data"]).status_code == 200
    for headers in (NL_ADMIN, LEAD, AUDITOR):
        assert client.post("/v1/config/rollout/promote", headers=headers).status_code == 403
        assert client.post("/v1/config/rollout/abort", json={}, headers=headers).status_code == 403
    # Readers see the nodes of their scope only.
    nodes = by_node(overview(client, LEAD))
    assert set(nodes) == {"team-platform"}


# --- kill switches ------------------------------------------------------------------------------------------


def engage(client: TestClient, headers: dict[str, str] = OWNER, **body: Any) -> Any:
    return client.post("/v1/config/kill-switches", json={"reason": "bad release"} | body, headers=headers)


def test_a_tenant_kill_switch_falls_back_to_the_last_good_version(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    second = publish_fully(client)
    token = device_token(client, db, signing, DATA_DEV)
    assert get(client, token).json()["version"] == second
    engaged = engage(client, mode="last_good")
    assert engaged.status_code == 201, engaged.text
    assert engaged.json()["kill_switch"]["fallback"]["ref"] == "fixture1"
    served = get(client, token).json()
    assert served["version"] == "fixture1" and verify_profile(served, PUBLIC)
    assert {via for via, _ in by_node(overview(client)).values()} == {"last_good"}
    released = client.post("/v1/config/kill-switches/release", json={}, headers=OWNER)
    assert (
        released.status_code == 200 and released.json()["kill_switch"]["released_by"] == "owner@example.com"
    )
    assert get(client, token).json()["version"] == second
    done = actions(db)
    assert done.index("kill_switch.engage") < done.index("kill_switch.release")


def test_last_good_needs_an_earlier_version(client: TestClient, published: ConfigVersion) -> None:
    refused = engage(client, mode="last_good")
    assert refused.status_code == 409 and "minimal" in refused.json()["detail"]
    explicit = engage(client, mode="last_good", version="fixture1")
    assert explicit.status_code == 201  # the live version itself, named on purpose


def test_a_node_kill_switch_serves_the_minimal_profile_to_its_subtree(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    platform = device_token(client, db, signing, PLATFORM_DEV)
    data = device_token(client, db, signing, DATA_DEV)
    engaged = engage(client, NL_ADMIN, node="dept-delivery", mode="minimal")
    assert engaged.status_code == 201, engaged.text
    switch_id = engaged.json()["kill_switch"]["id"]
    served = get(client, platform).json()
    assert verify_profile(served, PUBLIC) and served["version"] == f"kill-switch:{switch_id}"
    assert served["node"]["id"] == "team-platform"
    assert served["standards"] == served["skills"] == [] and served["policies"]["bundles"] == []
    assert served["policies"]["default_decision"] == "ask"
    assert served["policies"].get("wasm") is None  # nothing to evaluate locally
    assert get(client, data).json()["version"] == "fixture1"  # outside the switch's subtree
    nodes = by_node(overview(client))
    assert nodes["team-platform"][0] == nodes["dept-delivery"][0] == "minimal"
    assert nodes["team-data"] == ("live", "fixture1")
    decided = client.post(
        "/v1/decide",
        headers=auth(platform),
        json={
            "type": "tool.pre",
            "harness": "claude-code",
            "harness_version": "1",
            "session_id": "s",
            "cwd": "/w",
            "tool": {"name": "Bash", "input": {"command": "ls"}},
        },
    )
    assert decided.status_code == 200 and decided.json()["decision"] == "ask"
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "kill_switch.engage")).one()
    assert entry.node_path == "devleaps.opco_nl.dept_delivery" and entry.details["mode"] == "minimal"
    released = client.post(
        "/v1/config/kill-switches/release", json={"node": "dept-delivery"}, headers=NL_ADMIN
    )
    assert released.status_code == 200
    assert get(client, platform).json()["version"] == "fixture1"


def test_kill_switch_scope_and_conflicts(client: TestClient, published: ConfigVersion) -> None:
    assert engage(client, NL_ADMIN, mode="minimal").status_code == 403  # the tenant is above opco-nl
    assert engage(client, NL_ADMIN, node="opco-sr", mode="minimal").status_code == 403
    assert engage(client, LEAD, node="team-platform", mode="minimal").status_code == 403
    assert engage(client, node="team-nowhere", mode="minimal").status_code == 404
    assert engage(client, node="team-data", mode="minimal", version="fixture1").status_code == 422
    assert engage(client, node="team-data", mode="minimal").status_code == 201
    again = engage(client, node="team-data", mode="minimal")
    assert again.status_code == 409 and "engaged already" in again.json()["detail"]
    release = client.post("/v1/config/kill-switches/release", json={"node": "team-platform"}, headers=OWNER)
    assert release.status_code == 404


def test_there_is_no_unsigned_profile_even_with_a_kill_switch(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, signing, DATA_DEV)
    assert engage(client, mode="minimal").status_code == 201
    assert verify_profile(get(client, token).json(), PUBLIC)
    signing.signing_private_key = None
    refused = get(client, token)
    assert refused.status_code == 503 and "SIGNING" in refused.json()["detail"]


# --- MCP ----------------------------------------------------------------------------------------------------


def test_mcp_stages_promotes_and_switches(client: TestClient, published: ConfigVersion, db: Session) -> None:
    draft = staged_draft(client)
    ok, body = call(client, OWNER_TOKEN, "publish_draft", draft_id=draft, canary=["team-data"])
    assert ok, body
    assert body["rollout"]["nodes"] == ["team-data"]
    ok, view = call(client, OWNER_TOKEN, "get_rollout")
    assert ok and {n["node"]: n["via"] for n in view["nodes"]}["team-data"] == "canary"
    ok, body = call(client, OWNER_TOKEN, "abort_rollout", reason="by an agent")
    assert ok and body["rollout"]["status"] == "aborted"
    ok, body = call(
        client, OWNER_TOKEN, "engage_kill_switch", mode="minimal", reason="agent", node="team-data"
    )
    assert ok and body["kill_switch"]["node"] == "team-data"
    ok, body = call(client, OWNER_TOKEN, "release_kill_switch", node="team-data")
    assert ok and body["kill_switch"]["released_at"]
    db.expire_all()
    channels = {
        a: c
        for a, c in db.execute(
            select(AuditLog.action, AuditLog.channel).where(
                AuditLog.action.in_(("config.stage", "config.rollout_abort", "kill_switch.engage"))
            )
        )
    }
    assert channels == {"config.stage": "mcp", "config.rollout_abort": "mcp", "kill_switch.engage": "mcp"}
