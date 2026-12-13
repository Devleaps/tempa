"""Approvals for managed tenants (TEMPA-088): a draft needs N approvals from a role at or above the node its
changes lie under, nobody approves their own change, a later change makes an approval stale; audited, and the
same through MCP."""

from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import AuditLog, ConfigVersion
from tempa_api.services import approvals, drafts
from tempa_api.services.config import model_of
from tests.auth_helpers import auth, entra_token
from tests.conftest import CONFIG_FIXTURE
from tests.test_drafts import AUDITOR, DEV, LEAD, NL_ADMIN, OWNER, TEAM, TEAM_YAML, managed, new_draft, put
from tests.test_mcp_server import call

OWNER2_TOKEN = entra_token("owner2@example.com", ["grp-platform-owners"])
OWNER2 = auth(OWNER2_TOKEN)
STANDARD = "standards/extra.md"


def require(client: TestClient, policy: dict[str, Any] | None) -> None:
    response = client.patch("/v1/tenant/settings", json={"publish_approvals": policy}, headers=OWNER)
    assert response.status_code == 200, response.text


def team_draft(client: TestClient) -> dict[str, Any]:
    """A draft by the owner that changes team-platform only."""
    managed(client)
    draft = new_draft(client, "Team change")
    return put(client, draft["id"], TEAM, TEAM_YAML)


def get(client: TestClient, draft: str, headers: dict[str, str] = OWNER) -> dict[str, Any]:
    response = client.get(f"/v1/config/drafts/{draft}", headers=headers)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def approve(client: TestClient, draft: str, headers: dict[str, str], **body: Any) -> Any:
    return client.post(f"/v1/config/drafts/{draft}/approve", json=body, headers=headers)


def publish(client: TestClient, draft: str) -> Any:
    return client.post(f"/v1/config/drafts/{draft}/publish", json={}, headers=OWNER)


# --- the level (pure) ---------------------------------------------------------------------------------------


def test_the_level_is_the_deepest_node_above_every_change() -> None:
    assert approvals.level([["t", "a", "b"], ["t", "a", "c"]], "t") == ["t", "a"]
    assert approvals.level([["t", "a", "b"]], "t") == ["t", "a", "b"]
    assert approvals.level([["t", "a"], ["t", "x"]], "t") == ["t"]
    assert approvals.level([], "t") == ["t"]


def test_what_a_change_touches(published: ConfigVersion) -> None:
    old = model_of(published)
    new = old.model_copy(deep=True)
    new.nodes["team-platform"].name = "Platform team"
    semantic = drafts.semantic_diff(old, new)
    assert approvals.touched(old, new, semantic, 1) == [
        ["devleaps", "opco-nl", "dept-delivery", "team-platform"]
    ]
    # A file change the semantic diff cannot place (a README) is the tenant's.
    assert approvals.touched(old, old, drafts.semantic_diff(old, old), 1) == [["devleaps"]]
    assert approvals.touched(None, new, semantic, 1) == [["devleaps"]]


# --- the policy ---------------------------------------------------------------------------------------------


def test_without_a_policy_nothing_changes(client: TestClient, published: ConfigVersion) -> None:
    draft = team_draft(client)
    assert draft["approvals"]["required"] == 0 and draft["publish"]["allowed"] is True
    assert publish(client, draft["id"]).status_code == 200


@pytest.mark.parametrize(
    "policy",
    [{"required": 6}, {"required": -1}, {"by_kind": {"galaxy": 1}}, {"required": 1, "who": "anyone"}],
)
def test_the_policy_is_validated(
    client: TestClient, published: ConfigVersion, policy: dict[str, Any]
) -> None:
    response = client.patch("/v1/tenant/settings", json={"publish_approvals": policy}, headers=OWNER)
    assert response.status_code == 422


def test_a_team_change_needs_an_approval_from_its_lead_or_above(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    require(client, {"required": 1})
    draft = team_draft(client)
    did = draft["id"]
    state = draft["approvals"]
    assert (state["required"], state["missing"], state["level"]) == (1, 1, "team-platform")
    assert state["level_kind"] == "team" and state["authors"] == ["owner@example.com"]
    assert draft["publish"]["action"] == "approval"
    refused = publish(client, did)
    assert refused.status_code == 409 and refused.json()["action"] == "approval"

    own = approve(client, did, OWNER)
    assert own.status_code == 403 and "you changed this draft" in own.json()["detail"]
    for outsider in (AUDITOR, DEV):
        assert approve(client, did, outsider).status_code == 403
    approved = approve(client, did, LEAD, comment="looks right", revision=draft["revision"])
    assert approved.status_code == 200, approved.text
    assert approved.json()["approvals"]["approvals"][0]["approver"] == "lead@example.com"
    assert approved.json()["publish"]["allowed"] is True
    assert approve(client, did, LEAD).status_code == 200  # idempotent
    assert get(client, did)["approvals"]["given"] == 1

    published_now = publish(client, did)
    assert published_now.status_code == 200, published_now.text
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "config.publish")).all()[-1]
    assert entry.details["approvals"] == ["lead@example.com"]
    assert entry.details["level"] == "devleaps.opco-nl.dept-delivery.team-platform"
    approval = db.scalars(select(AuditLog).where(AuditLog.action == "config.approve")).one()
    assert approval.node_path == "devleaps.opco_nl.dept_delivery.team_platform"
    assert approval.details["revision"] == draft["revision"]


def test_a_tenant_wide_change_needs_an_approver_on_the_tenant(
    client: TestClient, published: ConfigVersion
) -> None:
    require(client, {"required": 1})
    managed(client)
    draft = new_draft(client, "A standard")
    did = put(client, draft["id"], STANDARD, "# Extra\n")["id"]
    assert get(client, did)["approvals"]["level"] == "devleaps"
    for below in (LEAD, NL_ADMIN):
        refused = approve(client, did, below)
        assert refused.status_code == 403 and "config.approve on devleaps" in refused.json()["detail"]
    assert approve(client, did, OWNER2).status_code == 200
    assert publish(client, did).status_code == 200


def test_approvals_per_kind_and_stale_after_a_change(client: TestClient, published: ConfigVersion) -> None:
    require(client, {"required": 1, "by_kind": {"team": 2}})
    draft = team_draft(client)
    did = draft["id"]
    assert approve(client, did, LEAD).status_code == 200
    assert get(client, did)["approvals"]["missing"] == 1
    assert approve(client, did, NL_ADMIN).status_code == 200
    assert get(client, did)["publish"]["allowed"] is True
    # A change after the approvals makes them stale: the new revision is not what they approved.
    put(client, did, TEAM, TEAM_YAML.replace("name: Platform", "name: Platform team"))
    state = get(client, did)["approvals"]
    assert state["given"] == 0 and state["missing"] == 2
    assert publish(client, did).status_code == 409


def test_someone_who_changed_the_draft_cannot_approve_it(
    client: TestClient, published: ConfigVersion
) -> None:
    require(client, {"required": 1})
    draft = team_draft(client)
    did = draft["id"]
    response = client.put(
        f"/v1/config/drafts/{did}/file", json={"path": STANDARD, "content": "# x\n"}, headers=OWNER2
    )
    assert response.status_code == 200
    assert get(client, did)["approvals"]["authors"] == ["owner@example.com", "owner2@example.com"]
    refused = approve(client, did, OWNER2)
    assert refused.status_code == 403 and "you changed this draft" in refused.json()["detail"]


def test_an_approval_can_be_withdrawn(client: TestClient, published: ConfigVersion, db: Session) -> None:
    require(client, {"required": 1})
    did = team_draft(client)["id"]
    assert approve(client, did, LEAD).status_code == 200
    withdrawn = client.post(f"/v1/config/drafts/{did}/approvals/withdraw", json={}, headers=LEAD)
    assert withdrawn.status_code == 200 and withdrawn.json()["approvals"]["given"] == 0
    again = client.post(f"/v1/config/drafts/{did}/approvals/withdraw", json={}, headers=LEAD)
    assert again.status_code == 404
    assert db.scalars(select(AuditLog.action).where(AuditLog.action == "config.approval_withdraw")).all()


def test_git_tenants_approve_their_pull_requests(client: TestClient, published: ConfigVersion) -> None:
    require(client, {"required": 1})
    draft = new_draft(client)  # the home tenant has a config source: git mode
    did = put(client, draft["id"], TEAM, TEAM_YAML)["id"]
    refused = approve(client, did, LEAD)
    assert refused.status_code == 409 and refused.json()["action"] == "pull_request"


def test_a_stale_revision_is_refused(client: TestClient, published: ConfigVersion) -> None:
    require(client, {"required": 1})
    draft = team_draft(client)
    refused = approve(client, draft["id"], LEAD, revision=draft["revision"] - 1)
    assert refused.status_code == 409 and refused.json()["action"] == "reload"


def test_mcp_approves_like_the_ui(client: TestClient, published: ConfigVersion, db: Session) -> None:
    require(client, {"required": 1})
    did = team_draft(client)["id"]
    ok, body = call(client, OWNER2_TOKEN, "approve_draft", draft_id=did, comment="via an agent")
    assert ok, body
    assert body["approvals"]["given"] == 1
    ok, body = call(client, OWNER2_TOKEN, "withdraw_draft_approval", draft_id=did)
    assert ok and body["approvals"]["given"] == 0
    channels = set(
        db.scalars(
            select(AuditLog.channel).where(
                AuditLog.action.in_(("config.approve", "config.approval_withdraw"))
            )
        )
    )
    assert channels == {"mcp"}


def test_the_fixture_has_the_nodes_these_tests_use() -> None:
    assert (CONFIG_FIXTURE / TEAM).exists()
