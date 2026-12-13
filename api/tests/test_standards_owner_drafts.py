"""Standards owners write content in drafts (TEMPA-280): with `config.edit_content` on the tenant node they
start a draft and change its standards, skills, commands and subagents; the tree, settings, policies, MCP
endpoints, publishing and approving their own draft are refused with 403 and a message that says why."""

from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from tempa_api.auth.principal import ROLE_PERMISSIONS, Permission
from tempa_api.db.models import ConfigVersion
from tempa_config.asset_edit import content_path
from tests.auth_helpers import auth, entra_token
from tests.test_approvals import OWNER2, require
from tests.test_drafts import LEAD, NL_ADMIN, OWNER, managed, new_draft
from tests.test_mcp_server import call

SO_TOKEN = entra_token("standards@example.com")
SO = auth(SO_TOKEN)
SO2 = auth(entra_token("standards2@example.com"))
NL_SO = auth(entra_token("nl-standards@example.com"))
STANDARD = {
    "op": "put_asset",
    "kind": "standard",
    "name": "nextjs",
    "create": True,
    "frontmatter": {"description": "Next.js"},
    "body": "# Next.js\n",
}
TEAM = "nodes/opco-nl/dept-delivery/team-platform/node.yaml"
REFUSED = "You may change only standards, skills, commands and subagents in a draft"


def grant(client: TestClient, headers: dict[str, str], node: str) -> None:
    """The person signs in once, then a platform owner makes them standards owner on `node`."""
    email = client.get("/v1/me", headers=headers).json()["email"]
    response = client.post(
        f"/v1/nodes/{node}/members", json={"email": email, "role": "standards_owner"}, headers=OWNER
    )
    assert response.status_code == 200, response.text


@pytest.fixture
def owners(client: TestClient, published: ConfigVersion) -> None:
    """Two standards owners on the tenant node, one on opco-nl only; the tenant is managed."""
    managed(client)
    grant(client, SO, "devleaps")
    grant(client, SO2, "devleaps")
    grant(client, NL_SO, "opco-nl")


def assets(client: TestClient, draft: str, *operations: dict[str, Any], headers: dict[str, str] = SO) -> Any:
    return client.post(
        f"/v1/config/drafts/{draft}/assets", json={"operations": list(operations)}, headers=headers
    )


def put_file(client: TestClient, draft: str, path: str, headers: dict[str, str] = SO) -> Any:
    return client.put(
        f"/v1/config/drafts/{draft}/file", json={"path": path, "content": "x\n"}, headers=headers
    )


def refused(response: Any, what: str = REFUSED) -> None:
    assert response.status_code == 403, response.text
    assert what in response.json()["detail"]


def revision(client: TestClient, draft: str) -> int:
    return cast(int, client.get(f"/v1/config/drafts/{draft}", headers=SO).json()["revision"])


# --- the permission ---


def test_who_holds_config_edit_content() -> None:
    holders = {r for r, perms in ROLE_PERMISSIONS.items() if Permission.CONFIG_EDIT_CONTENT in perms}
    assert holders == {"platform_owner", "standards_owner"}
    assert Permission.CONFIG_EDIT not in ROLE_PERMISSIONS["standards_owner"]
    assert Permission.CONFIG_PUBLISH not in ROLE_PERMISSIONS["standards_owner"]


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("standards/nextjs.md", True),
        ("skills/tdd/SKILL.md", True),
        ("skills/tdd/scripts/run.sh", True),
        ("commands/review.md", True),
        ("agents/reviewer.md", True),
        ("mcp/company-docs.yaml", False),
        ("policies/universal/main.rego", False),
        (TEAM, False),
        ("tenant.yaml", False),
        ("steps.yaml", False),
        ("packs/web-basics/standards/web.md", False),
        ("standards", False),
        ("CODEOWNERS", False),
    ],
)
def test_the_content_folders(path: str, content: bool) -> None:
    assert content_path(path) is content


# --- what a standards owner may do ---


def test_a_standards_owner_writes_content_in_a_draft(client: TestClient, owners: None) -> None:
    created = client.post("/v1/config/drafts", json={"title": "Next.js standard"}, headers=SO)
    assert created.status_code == 201, created.text
    did = created.json()["id"]
    assert created.json()["created_by"] == "standards@example.com"

    body = assets(
        client,
        did,
        STANDARD,
        {
            "op": "put_asset",
            "kind": "skill",
            "name": "release",
            "create": True,
            "frontmatter": {"description": "Release a service"},
            "body": "# Release\n",
        },
        {"op": "put_asset", "kind": "command", "name": "ship", "create": True, "body": "Ship it.\n"},
        {
            "op": "put_asset",
            "kind": "agent",
            "name": "writer",
            "create": True,
            "frontmatter": {"description": "Writes docs"},
            "body": "You write docs.\n",
        },
    )
    assert body.status_code == 200, body.text
    assert body.json()["valid"] is True
    # An existing standard, and the raw file of one, are content too.
    changed = assets(
        client, did, {"op": "put_asset", "kind": "standard", "name": "git-and-pr", "body": "# Git\n"}
    )
    assert changed.status_code == 200, changed.text
    assert put_file(client, did, "skills/release/checklist.md").status_code == 200
    moved = client.post(
        f"/v1/config/drafts/{did}/rename",
        json={"path": "skills/release/checklist.md", "to": "skills/release/steps.md"},
        headers=SO,
    )
    assert moved.status_code == 200, moved.text
    gone = client.delete(
        f"/v1/config/drafts/{did}/file", params={"path": "skills/release/steps.md"}, headers=SO
    )
    assert gone.status_code == 200, gone.text
    # An asset no node names can be renamed and deleted: no node setting changes.
    renamed = assets(client, did, {"op": "rename_asset", "kind": "command", "name": "ship", "to": "deploy"})
    assert renamed.status_code == 200, renamed.text
    deleted = assets(client, did, {"op": "delete_asset", "kind": "command", "name": "deploy"})
    assert deleted.status_code == 200, deleted.text

    assert client.post(f"/v1/config/drafts/{did}/rebase", json={}, headers=SO).status_code == 200
    diff = client.get(f"/v1/config/drafts/{did}/diff", headers=SO).json()
    assert diff["semantic"]["assets"]["standard"]["added"] == ["nextjs"]
    discarded = client.post(f"/v1/config/drafts/{did}/discard", json={}, headers=SO)
    assert discarded.status_code == 200 and discarded.json()["status"] == "discarded"


def test_a_standards_owner_edits_a_platform_owners_draft_too(client: TestClient, owners: None) -> None:
    did = new_draft(client, "Owner's draft")["id"]
    assert assets(client, did, STANDARD).status_code == 200


# --- what they may not do ---


def test_the_tree_settings_and_policies_are_refused(client: TestClient, owners: None) -> None:
    did = client.post("/v1/config/drafts", json={}, headers=SO).json()["id"]
    before = revision(client, did)
    tree = client.post(
        f"/v1/config/drafts/{did}/tree",
        json={"operations": [{"op": "update_node", "node": "team-platform", "name": "Platform team"}]},
        headers=SO,
    )
    refused(tree, "config.edit")
    setting = client.post(
        f"/v1/config/drafts/{did}/tree",
        json={
            "operations": [
                {
                    "op": "set_setting",
                    "node": "team-platform",
                    "key": "standards",
                    "mode": "open",
                    "add": ["git-and-pr"],
                }
            ]
        },
        headers=SO,
    )
    refused(setting, "config.edit")
    policy = client.post(
        f"/v1/config/drafts/{did}/policies",
        json={"operations": [{"op": "create_bundle", "name": "mine"}]},
        headers=SO,
    )
    refused(policy, "config.edit")
    tenant = client.patch("/v1/tenant/settings", json={"config_mode": "git"}, headers=SO)
    assert tenant.status_code == 403
    # The same through the files: a node, tenant.yaml, a policy, an MCP endpoint, a library pack.
    for path in (
        TEAM,
        "tenant.yaml",
        "policies/universal/extra.rego",
        "mcp/new.yaml",
        "packs/x/standards/a.md",
    ):
        refused(put_file(client, did, path))
        refused(client.delete(f"/v1/config/drafts/{did}/file", params={"path": path}, headers=SO))
    refused(
        client.post(
            f"/v1/config/drafts/{did}/rename",
            json={"path": "standards/git-and-pr.md", "to": "steps.yaml"},
            headers=SO,
        )
    )
    assert revision(client, did) == before


def test_mcp_endpoints_are_refused(client: TestClient, owners: None) -> None:
    did = client.post("/v1/config/drafts", json={}, headers=SO).json()["id"]
    endpoint = {"url": "https://mcp.example.com/mcp", "auth": "none"}
    response = assets(
        client, did, STANDARD, {"op": "put_asset", "kind": "mcp", "name": "docs", "endpoint": endpoint}
    )
    refused(response, "not an MCP endpoint")
    refused(assets(client, did, {"op": "delete_asset", "kind": "mcp", "name": "company-docs", "force": True}))
    assert revision(client, did) == 1  # nothing of the refused change was stored, the standard neither


def test_changes_to_node_settings_through_an_asset_are_refused(client: TestClient, owners: None) -> None:
    """Renaming or force-deleting an asset a node names rewrites that node's settings: not theirs to change.
    "Add to a node" is a tree operation, refused above."""
    did = client.post("/v1/config/drafts", json={}, headers=SO).json()["id"]
    before = revision(client, did)
    rename = assets(
        client, did, {"op": "rename_asset", "kind": "standard", "name": "python-fastapi", "to": "py"}
    )
    refused(rename, "node settings")
    delete = assets(
        client, did, {"op": "delete_asset", "kind": "standard", "name": "python-fastapi", "force": True}
    )
    refused(delete, "node settings")
    unforced = assets(client, did, {"op": "delete_asset", "kind": "standard", "name": "python-fastapi"})
    assert unforced.status_code == 409  # as for anyone: a node still names it
    assert revision(client, did) == before


def test_publishing_and_packages_are_refused(client: TestClient, owners: None) -> None:
    did = client.post("/v1/config/drafts", json={}, headers=SO).json()["id"]
    assert assets(client, did, STANDARD).status_code == 200
    assert client.post(f"/v1/config/drafts/{did}/publish", json={}, headers=SO).status_code == 403
    assert client.post(f"/v1/config/drafts/{did}/pull-request", json={}, headers=SO).status_code == 403
    upload = client.post(
        "/v1/config/uploads", content=b"PK", headers={**SO, "content-type": "application/zip"}
    )
    assert upload.status_code == 403
    subscribe = client.post(
        "/v1/library/subscriptions",
        json={"pack": "web-basics", "node": "devleaps", "version": "1.0.0"},
        headers=SO,
    )
    assert subscribe.status_code == 403


def test_they_discard_only_their_own_drafts(client: TestClient, owners: None) -> None:
    owners_draft = new_draft(client, "Owner's draft")["id"]
    refused(
        client.post(f"/v1/config/drafts/{owners_draft}/discard", json={}, headers=SO), "someone else started"
    )
    theirs = client.post("/v1/config/drafts", json={}, headers=SO2).json()["id"]
    refused(client.post(f"/v1/config/drafts/{theirs}/discard", json={}, headers=SO))
    # A platform owner discards anyone's.
    assert client.post(f"/v1/config/drafts/{theirs}/discard", json={}, headers=OWNER).status_code == 200


def test_they_cannot_approve_their_own_draft(client: TestClient, owners: None) -> None:
    require(client, {"required": 1})
    did = client.post("/v1/config/drafts", json={}, headers=SO).json()["id"]
    assert assets(client, did, STANDARD).status_code == 200
    own = client.post(f"/v1/config/drafts/{did}/approve", json={}, headers=SO)
    assert own.status_code == 403 and "you changed this draft" in own.json()["detail"]
    # Another standards owner on the tenant approves it; a platform owner publishes it.
    assert client.post(f"/v1/config/drafts/{did}/approve", json={}, headers=SO2).status_code == 200
    published = client.post(f"/v1/config/drafts/{did}/publish", json={}, headers=OWNER2)
    assert published.status_code == 200, published.text


def test_only_on_the_tenant_node(client: TestClient, owners: None) -> None:
    """The content assets are tenant-wide: a standards owner of one opco neither writes nor approves them."""
    refused(client.post("/v1/config/drafts", json={}, headers=NL_SO), "outside your part of the tree")
    did = new_draft(client)["id"]
    assert assets(client, did, STANDARD, headers=NL_SO).status_code == 403
    assert put_file(client, did, "standards/x.md", headers=NL_SO).status_code == 403


def test_other_roles_are_unchanged(client: TestClient, owners: None) -> None:
    did = new_draft(client)["id"]
    for other in (LEAD, NL_ADMIN):
        assert client.post("/v1/config/drafts", json={}, headers=other).status_code == 403
        assert assets(client, did, STANDARD, headers=other).status_code == 403
        assert put_file(client, did, "standards/x.md", headers=other).status_code == 403
    # A platform owner still changes everything.
    assert put_file(client, did, "mcp/new.yaml", headers=OWNER).status_code == 200


def test_the_mcp_tools_answer_the_same(client: TestClient, owners: None) -> None:
    ok, draft = call(client, SO_TOKEN, "create_draft", title="Through MCP")
    assert ok, draft
    ok, body = call(
        client,
        SO_TOKEN,
        "draft_put_asset",
        draft_id=draft["id"],
        kind="standard",
        name="go",
        create=True,
        body="# Go\n",
    )
    assert ok, body
    ok, text = call(
        client,
        SO_TOKEN,
        "draft_put_asset",
        draft_id=draft["id"],
        kind="mcp",
        name="docs",
        endpoint={"url": "https://mcp.example.com/mcp", "auth": "none"},
    )
    assert not ok and "403" in text and "MCP endpoint" in text
