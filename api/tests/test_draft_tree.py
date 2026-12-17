"""The tree editor on drafts (TEMPA-085): structured operations through the API and MCP, the draft's tree with
its issues per node, the settings catalogue, permissions and publishing what the editor wrote."""

from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import ConfigDraft, ConfigVersion
from tempa_config.catalogue import CATALOGUE
from tests.test_drafts import (
    AUDITOR,
    DEV,
    LEAD,
    OWNER,
    OWNER_TOKEN,
    managed,
    new_draft,
    publish,
    put,
    read,
)
from tests.test_mcp_server import call

TEAM_DATA = "nodes/opco-nl/team-data/node.yaml"
ORDER = "kinds go tenant → opco → dept → team → project, top down"
ADD_WEB = {"op": "add_node", "id": "team-web", "kind": "team", "parent": "opco-nl", "name": "Web"}


def edit(client: TestClient, draft: str, *operations: dict[str, Any], **body: Any) -> Any:
    return client.post(
        f"/v1/config/drafts/{draft}/tree", json={"operations": list(operations), **body}, headers=OWNER
    )


def edited(client: TestClient, draft: str, *operations: dict[str, Any], **body: Any) -> dict[str, Any]:
    response = edit(client, draft, *operations, **body)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def nodes(tree: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["id"]: n for n in tree["nodes"]}


def test_the_settings_catalogue_is_served(client: TestClient, published: ConfigVersion) -> None:
    body = client.get("/v1/config/settings-catalogue", headers=AUDITOR).json()
    assert [s["key"] for s in body["settings"]] == list(CATALOGUE)
    work_board = next(s for s in body["settings"] if s["key"] == "work_board")
    assert work_board["shape"] == "value" and work_board["modes"] == ["locked", "open"]
    assert work_board["default"] == {"visibility": "team"}
    assert body["modes"]["extendable"] == "Lower levels may add to it, not remove from it."
    assert client.get("/v1/config/settings-catalogue", headers=DEV).status_code == 403
    assert client.get("/v1/config/settings-catalogue").status_code == 401


def test_the_tree_of_a_draft(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    tree = client.get(f"/v1/config/drafts/{did}/tree", headers=LEAD).json()
    assert tree["tenant"] == "devleaps" and tree["default_node"] == "team-platform" and tree["valid"] is True
    by_id = nodes(tree)
    assert list(by_id) == ["devleaps", "opco-nl", "dept-delivery", "team-platform", "team-data", "opco-sr"]
    assert by_id["team-platform"]["path"] == ["devleaps", "opco-nl", "dept-delivery", "team-platform"]
    assert by_id["team-platform"]["settings"]["policies"] == {"mode": "locked", "add": ["python_uv"]}
    assert by_id["devleaps"]["children"] == ["opco-nl", "opco-sr"]
    assert tree["assets"]["standard"] == ["git-and-pr", "python-fastapi", "security-basics"]
    assert tree["assets"]["bundle"] == ["helpers", "python_uv", "universal"]
    assert tree["broken"] == [] and tree["issues"] == []
    # An error in a node file is shown on that node; asset names then come from the files.
    put(
        client, did, TEAM_DATA, read(client, did, TEAM_DATA)["content"] + "settings:\n  bogus: {mode: open}\n"
    )
    tree = client.get(f"/v1/config/drafts/{did}/tree", headers=OWNER).json()
    [issue] = nodes(tree)["team-data"]["issues"]
    assert issue["file"] == TEAM_DATA and "unknown setting 'bogus'" in issue["message"]
    assert tree["valid"] is False and tree["assets"]["skill"] == ["tdd-workflow"]
    put(client, did, "tenant.yaml", "id: [devleaps\n")
    broken = client.get(f"/v1/config/drafts/{did}/tree", headers=OWNER)
    assert broken.status_code == 409 and broken.json()["action"] == "files"


def test_operations_change_the_draft_as_one_validated_revision(
    client: TestClient, published: ConfigVersion
) -> None:
    did = new_draft(client)["id"]
    body = edited(
        client,
        did,
        ADD_WEB,
        {"op": "update_node", "node": "team-web", "repos": ["git@github.com:Devleaps/storefront.git"]},
        {
            "op": "set_setting",
            "node": "team-web",
            "key": "standards",
            "mode": "open",
            "add": ["python-fastapi"],
        },
        revision=1,
    )
    assert body["revision"] == 2 and body["valid"] is True
    assert body["applied"] == [
        "added team team-web under opco-nl (nodes/opco-nl/team-web/node.yaml)",
        "changed repos of team-web",
        "set standards on team-web (open)",
    ]
    assert read(client, did, "nodes/opco-nl/team-web/node.yaml")["content"] == (
        "kind: team\nid: team-web\nname: Web\nrepos:\n  - github.com/Devleaps/storefront\n"
        "settings:\n  standards: {mode: open, add: [python-fastapi]}\n"
    )
    web = nodes(body["tree"])["team-web"]
    assert web["parent"] == "opco-nl" and web["repos"] == ["github.com/Devleaps/storefront"]
    # The validator judges what the editor wrote: a setting locked above is an issue on the node.
    body = edited(
        client, did, {"op": "set_setting", "node": "team-web", "key": "telemetry", "value": False}, revision=2
    )
    assert body["valid"] is False and body["revision"] == 3
    [issue] = nodes(body["tree"])["team-web"]["issues"]
    assert issue["message"] == "telemetry is locked at 'devleaps'; 'team-web' cannot change it"
    body = edited(client, did, {"op": "set_setting", "node": "team-web", "key": "telemetry", "unset": True})
    assert body["valid"] is True and body["revision"] == 4
    # A move to where the node is changes nothing, not even the revision.
    body = edited(client, did, {"op": "move_node", "node": "team-web", "parent": "opco-nl"})
    assert body["revision"] == 4 and body["applied"] == ["team-web is under opco-nl already"]


@pytest.mark.parametrize(
    ("operation", "status", "detail"),
    [
        (
            {"op": "add_node", "id": "team-x", "kind": "team", "parent": "team-data"},
            422,
            f"a team cannot sit under a team (team-data): {ORDER}",
        ),
        (
            {"op": "move_node", "node": "dept-delivery", "parent": "team-data"},
            422,
            f"a dept cannot sit under a team (team-data): {ORDER}",
        ),
        (
            {"op": "update_node", "node": "opco-sr", "repos": ["https://github.com/Devleaps/analytics"]},
            409,
            "repo github.com/Devleaps/analytics already belongs to node 'team-data': a repo has one node",
        ),
        (
            {"op": "delete_node", "node": "team-data"},
            409,
            "team-data has 0 child node(s) and 1 repo(s): move or delete those first, or delete it with "
            "force (its whole subtree goes)",
        ),
        ({"op": "update_node", "node": "nope", "name": "x"}, 404, "no node 'nope' in this draft"),
        (
            {"op": "set_setting", "node": "team-data", "key": "standards", "value": "x"},
            422,
            "standards is a list setting: it takes add and remove, not value",
        ),
    ],
)
def test_refusals_change_nothing(
    client: TestClient, published: ConfigVersion, operation: dict[str, Any], status: int, detail: str
) -> None:
    did = new_draft(client)["id"]
    response = edit(client, did, operation)
    assert response.status_code == status and response.json()["detail"] == detail
    assert client.get(f"/v1/config/drafts/{did}", headers=OWNER).json()["revision"] == 1


def test_bad_operations_and_stale_revisions(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    assert edit(client, did).status_code == 422  # no operations
    assert edit(client, did, {"op": "rename_everything"}).status_code == 422
    assert edit(client, did, ADD_WEB | {"id": "Team Web"}).status_code == 422
    edited(client, did, ADD_WEB)
    stale = edit(client, did, {"op": "delete_node", "node": "team-web"}, revision=1)
    assert stale.status_code == 409 and stale.json()["action"] == "reload" and stale.json()["revision"] == 2


def test_a_move_keeps_the_files_modes(client: TestClient, published: ConfigVersion, db: Session) -> None:
    did = new_draft(client)["id"]
    client.put(
        f"/v1/config/drafts/{did}/file",
        json={"path": "nodes/opco-nl/team-data/hook.sh", "content": "#!/bin/sh\n", "executable": True},
        headers=OWNER,
    )
    body = edited(client, did, {"op": "move_node", "node": "team-data", "parent": "opco-sr"})
    files = {f["path"]: f["mode"] for f in body["files"]}
    assert files["nodes/opco-sr/team-data/hook.sh"] == "100755"
    assert files["nodes/opco-sr/team-data/node.yaml"] == "100644"
    assert not any(p.startswith("nodes/opco-nl/team-data/") for p in files)
    assert nodes(body["tree"])["team-data"]["parent"] == "opco-sr"


def test_who_may_edit_the_tree(client: TestClient, published: ConfigVersion, db: Session) -> None:
    did = new_draft(client)["id"]
    for reader in (LEAD, AUDITOR):
        assert client.get(f"/v1/config/drafts/{did}/tree", headers=reader).status_code == 200
        response = client.post(
            f"/v1/config/drafts/{did}/tree", json={"operations": [ADD_WEB]}, headers=reader
        )
        assert response.status_code == 403
    assert client.get(f"/v1/config/drafts/{did}/tree", headers=DEV).status_code == 403
    assert client.get("/v1/config/drafts/not-a-uuid/tree", headers=OWNER).status_code == 404
    draft = db.scalar(select(ConfigDraft))
    assert draft is not None and draft.revision == 1


def test_what_the_editor_wrote_publishes(client: TestClient, published: ConfigVersion) -> None:
    managed(client)
    did = new_draft(client)["id"]
    edited(
        client,
        did,
        ADD_WEB,
        {"op": "set_setting", "node": "team-web", "key": "skills", "remove": ["tdd-workflow"]},
        {"op": "set_setting", "node": "team-web", "key": "sync_interval", "mode": "locked", "value": "1h"},
    )
    response = publish(client, did)
    assert response.status_code == 200, response.text
    effective = client.get("/v1/nodes/team-web/effective", headers=OWNER).json()
    assert effective["profile"]["node"]["path"] == "devleaps.opco-nl.team-web"
    assert effective["profile"]["skills"] == []  # removed: the tenant made it open
    assert effective["profile"]["settings"]["sync_interval"]["value"] == "1h"
    assert effective["profile"]["settings"]["sync_interval"]["why"]["node"] == "devleaps.opco-nl.team-web"


def test_the_mcp_tools_edit_the_tree(client: TestClient, published: ConfigVersion) -> None:
    ok, draft = call(client, OWNER_TOKEN, "create_draft", title="Tree by an agent")
    assert ok, draft
    did = draft["id"]
    ok, catalogue = call(client, OWNER_TOKEN, "get_settings_catalogue")
    assert ok and len(catalogue["settings"]) == len(CATALOGUE)
    ok, body = call(
        client, OWNER_TOKEN, "draft_add_node", draft_id=did, id="team-web", kind="team", parent="opco-nl"
    )
    assert (
        ok
        and body["revision"] == 2
        and body["applied"] == ["added team team-web under opco-nl (nodes/opco-nl/team-web/node.yaml)"]
    )
    ok, body = call(
        client,
        OWNER_TOKEN,
        "draft_update_node",
        draft_id=did,
        node="team-web",
        name="Web",
        repos=["github.com/Devleaps/storefront"],
        groups=[{"id": "grp-web", "role": "developer", "default": True}],
        revision=2,
    )
    assert ok and body["valid"] is True
    ok, body = call(
        client,
        OWNER_TOKEN,
        "draft_set_setting",
        draft_id=did,
        node="team-web",
        key="default_decision",
        value="deny",
    )
    assert ok and body["valid"] is False  # locked at the tenant: an issue, not a refusal
    ok, body = call(
        client,
        OWNER_TOKEN,
        "draft_set_setting",
        draft_id=did,
        node="team-web",
        key="default_decision",
        unset=True,
    )
    assert ok and body["valid"] is True
    ok, text = call(
        client, OWNER_TOKEN, "draft_set_setting", draft_id=did, node="team-web", key="colour", value="red"
    )
    assert not ok and "unknown setting 'colour'" in text and "work_board" in text
    ok, body = call(
        client, OWNER_TOKEN, "draft_move_node", draft_id=did, node="team-web", parent="dept-delivery"
    )
    assert ok and nodes(body["tree"])["team-web"]["parent"] == "dept-delivery"
    ok, text = call(client, OWNER_TOKEN, "draft_delete_node", draft_id=did, node="team-web")
    assert not ok and "409: team-web has 0 child node(s) and 1 repo(s)" in text
    ok, body = call(client, OWNER_TOKEN, "draft_delete_node", draft_id=did, node="team-web", force=True)
    assert ok and "team-web" not in nodes(body["tree"])
    ok, tree = call(client, OWNER_TOKEN, "get_draft_tree", draft_id=did)
    assert ok and tree["revision"] == body["revision"]
