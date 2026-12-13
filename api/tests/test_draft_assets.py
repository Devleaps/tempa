"""The asset editors on drafts (TEMPA-086): structured asset operations through the API and MCP, the assets
of a draft with who uses them and their issues, library packs read-only, permissions and publishing what the
editors wrote."""

from typing import Any, cast

from fastapi.testclient import TestClient

from tempa_api.db.models import ConfigVersion
from tests.test_config_upload import config_files, upload, zip_of
from tests.test_drafts import AUDITOR, DEV, LEAD, OWNER, OWNER_TOKEN, managed, new_draft, publish, put, read
from tests.test_mcp_server import call

TEAM = "nodes/opco-nl/dept-delivery/team-platform/node.yaml"
NEXTJS = {
    "op": "put_asset",
    "kind": "standard",
    "name": "nextjs",
    "create": True,
    "frontmatter": {"description": "Next.js"},
    "body": "# Next.js\n",
}


def edit(client: TestClient, draft: str, *operations: dict[str, Any], **body: Any) -> Any:
    return client.post(
        f"/v1/config/drafts/{draft}/assets", json={"operations": list(operations), **body}, headers=OWNER
    )


def edited(client: TestClient, draft: str, *operations: dict[str, Any], **body: Any) -> dict[str, Any]:
    response = edit(client, draft, *operations, **body)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def by_name(assets: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(a["kind"], a["name"]): a for a in assets["assets"]}


def test_the_assets_of_a_draft(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    body = client.get(f"/v1/config/drafts/{did}/assets", headers=LEAD).json()
    assert body["revision"] == 1 and body["references"] is True
    assert [k["kind"] for k in body["kinds"]] == ["standard", "skill", "command", "agent", "mcp"]
    assert body["kinds"][4]["schema"]["properties"]["auth"]["enum"] == ["tempa-device", "per-user", "none"]
    assets = by_name(body)
    assert assets[("skill", "tdd-workflow")]["used_by"] == [
        {"node": "devleaps", "list": "add"},
        {"node": "team-platform", "list": "remove"},
    ]
    assert assets[("mcp", "company-docs")]["issues"] == []
    only = client.get(f"/v1/config/drafts/{did}/assets", params={"kind": "agent"}, headers=AUDITOR).json()
    assert [a["name"] for a in only["assets"]] == ["reviewer"]
    # An issue in an asset's file shows on that asset.
    put(client, did, "agents/reviewer.md", "---\nname: reviewer\n---\nNo description.\n")
    assets = by_name(client.get(f"/v1/config/drafts/{did}/assets", headers=OWNER).json())
    [issue] = assets[("agent", "reviewer")]["issues"]
    assert issue["message"] == "frontmatter needs a description"
    one = client.get(f"/v1/config/drafts/{did}/assets/skill/tdd-workflow", headers=LEAD).json()
    assert one["frontmatter"]["name"] == "tdd-workflow" and one["body"].startswith("# Test-driven workflow")
    assert one["files"][0]["path"] == "checklist.md" and one["files"][0]["content"].startswith("- [ ] red")
    missing = client.get(f"/v1/config/drafts/{did}/assets/skill/nope", headers=OWNER)
    assert missing.status_code == 404 and missing.json()["detail"] == "no skill 'nope' in this draft"
    assert client.get(f"/v1/config/drafts/{did}/assets/bundle/x", headers=OWNER).status_code == 422


def test_operations_change_the_draft_as_one_validated_revision(
    client: TestClient, published: ConfigVersion
) -> None:
    did = new_draft(client)["id"]
    body = edited(
        client,
        did,
        NEXTJS,
        {"op": "rename_asset", "kind": "standard", "name": "python-fastapi", "to": "fastapi"},
        revision=1,
    )
    assert body["revision"] == 2 and body["valid"] is True
    assert body["applied"] == [
        "added standard nextjs (standards/nextjs.md)",
        "renamed standard python-fastapi to fastapi (standards/fastapi.md); "
        "updated the settings of team-platform",
    ]
    assert "standards: {mode: extendable, add: [fastapi]}" in read(client, did, TEAM)["content"]
    assert ("standard", "fastapi") in by_name(body["assets"])
    # The same put again changes nothing, not even the revision.
    again = edited(client, did, NEXTJS | {"create": False})
    assert again["revision"] == 2 and again["applied"] == ["standard nextjs is unchanged"]
    # A stale revision is refused, as for files.
    stale = edit(client, did, {"op": "delete_asset", "kind": "standard", "name": "nextjs"}, revision=1)
    assert stale.status_code == 409 and stale.json()["action"] == "reload"


def test_refusals_change_nothing(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    referenced = edit(client, did, {"op": "delete_asset", "kind": "agent", "name": "reviewer"})
    assert referenced.status_code == 409
    assert referenced.json()["detail"].startswith("subagent reviewer is used by team-platform (add)")
    bad = edit(client, did, NEXTJS, {"op": "put_asset", "kind": "mcp", "name": "x", "endpoint": {"url": "x"}})
    assert bad.status_code == 422
    assert bad.json()["detail"].startswith("operation 2 (put_asset): endpoint.url: String should match")
    assert edit(client, did, {"op": "rename_everything"}).status_code == 422
    assert client.get(f"/v1/config/drafts/{did}", headers=OWNER).json()["revision"] == 1
    forced = edited(client, did, {"op": "delete_asset", "kind": "agent", "name": "reviewer", "force": True})
    assert forced["valid"] is True and "  agents: {mode: open}\n" in read(client, did, TEAM)["content"]


def test_pack_assets_are_read_only(client: TestClient, published: ConfigVersion) -> None:
    files = config_files() | {"packs/web-basics/standards/web-style.md": b"# Web\n"}
    response = upload(client, zip_of(files), filename="with-pack.zip")
    assert response.status_code == 201, response.text
    did = response.json()["id"]
    asset = client.get(f"/v1/config/drafts/{did}/assets/standard/web-style", headers=OWNER).json()
    assert asset["read_only"] is True and asset["pack"] == "web-basics"
    refused = edit(client, did, {"op": "put_asset", "kind": "standard", "name": "web-style", "body": "x"})
    assert refused.status_code == 422 and refused.json()["action"] == "subscription"


def test_who_may_edit_assets(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    for reader in (LEAD, AUDITOR):
        assert client.get(f"/v1/config/drafts/{did}/assets", headers=reader).status_code == 200
        response = client.post(
            f"/v1/config/drafts/{did}/assets", json={"operations": [NEXTJS]}, headers=reader
        )
        assert response.status_code == 403
    assert client.get(f"/v1/config/drafts/{did}/assets", headers=DEV).status_code == 403
    assert client.get(f"/v1/config/drafts/{did}/assets").status_code == 401


def test_what_the_editors_wrote_publishes(client: TestClient, published: ConfigVersion) -> None:
    managed(client)
    did = new_draft(client)["id"]
    edited(
        client,
        did,
        {"op": "rename_asset", "kind": "skill", "name": "tdd-workflow", "to": "tdd"},
        {
            "op": "put_asset",
            "kind": "skill",
            "name": "tdd",
            "files": {"checklist.md": None, "refs/cycle.md": "red, green, refactor\n"},
        },
    )
    response = publish(client, did)
    assert response.status_code == 200, response.text
    effective = client.get("/v1/nodes/opco-sr/effective", headers=OWNER).json()
    [skill] = effective["profile"]["skills"]
    assert skill["name"] == "tdd"


def test_the_mcp_tools_edit_assets(client: TestClient, published: ConfigVersion) -> None:
    ok, draft = call(client, OWNER_TOKEN, "create_draft", title="Assets by an agent")
    assert ok, draft
    did = draft["id"]
    ok, body = call(client, OWNER_TOKEN, "draft_list_assets", draft_id=did, kind="mcp")
    assert ok and [a["name"] for a in body["assets"]] == ["company-docs"]
    ok, asset = call(client, OWNER_TOKEN, "draft_get_asset", draft_id=did, kind="mcp", name="company-docs")
    assert ok and asset["endpoint"]["tools"] == ["search", "fetch"]
    ok, body = call(
        client,
        OWNER_TOKEN,
        "draft_put_asset",
        draft_id=did,
        kind="mcp",
        name="atlas",
        create=True,
        endpoint={"url": "https://atlas.example.com/mcp", "auth": "none"},
    )
    assert ok and body["applied"] == ["added MCP endpoint atlas (mcp/atlas.yaml)"]
    ok, text = call(
        client, OWNER_TOKEN, "draft_put_asset", draft_id=did, kind="mcp", name="x", endpoint={"auth": "x"}
    )
    assert not ok and "422: endpoint.url: Field required" in text
    ok, body = call(
        client, OWNER_TOKEN, "draft_rename_asset", draft_id=did, kind="mcp", name="company-docs", to="brain"
    )
    assert ok and body["valid"] is True
    ok, text = call(client, OWNER_TOKEN, "draft_delete_asset", draft_id=did, kind="mcp", name="brain")
    assert not ok and "409: MCP endpoint brain is used by devleaps (add)" in text
    ok, body = call(
        client, OWNER_TOKEN, "draft_delete_asset", draft_id=did, kind="mcp", name="brain", force=True
    )
    assert ok and ("mcp", "brain") not in by_name(body["assets"])
