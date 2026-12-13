"""Browsing the library in tempa-web (TEMPA-121): what a pack holds, a version's assets by kind, a file as
JSON and a dry run of a subscription."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api.db.models import ConfigDraft, LibrarySubscription
from tempa_api.services import library
from tests.test_library import seed
from tests.test_lifecycle import ACME_DEV, ACME_OWNER
from tests.test_lifecycle import world as world  # noqa: F401 (the two-tenant fixture, through `tenants`)
from tests.test_mcp_server import call as mcp_call
from tests.test_subscriptions import ACME_OWNER_TOKEN, VALUES, WEB_PACK

BASE = "/v1/library/packs/web-basics/versions"


@pytest.fixture
def tenants(world: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    """devleaps (git mode) and acme (managed), both with a live config."""
    return world


def preview(client: TestClient, headers: dict[str, str] = ACME_OWNER, **body: Any) -> Any:
    payload = {"pack": "web-basics", "node": "team-platform", "mcp_values": VALUES} | body
    return client.post("/v1/library/subscriptions/preview", json=payload, headers=headers)


# --- pure ---------------------------------------------------------------------------------------------------


def test_assets_by_kind_from_a_versions_files() -> None:
    contents = {"standards": ["a"], "skills": ["s"], "policies": ["p"], "mcp": ["m"]}
    paths = [
        "pack.yaml",
        "standards/a.md",
        "skills/s/SKILL.md",
        "skills/s/ref/notes.md",
        "policies/p/b.rego",
        "policies/p/a.rego",
        "mcp/m.yaml",
    ]
    texts = {
        "standards/a.md": "---\ndescription: The A standard\n---\n# A\n",
        "skills/s/SKILL.md": "---\nname: s\ndescription: Does S\n---\n",
        "mcp/m.yaml": (
            "name: m\ndescription: An endpoint\nurl: 'https://{{host}}/mcp'\nauth: none\n"
            "placeholders:\n  host: {description: Your host, example: m.example.com}\n"
            "credential: {description: A token}\n"
        ),
    }
    assets = library.assets_of(contents, paths, texts)
    assert list(assets) == ["standards", "skills", "commands", "agents", "policies", "mcp"]
    assert assets["standards"] == [
        {
            "name": "a",
            "description": "The A standard",
            "path": "standards/a.md",
            "files": ["standards/a.md"],
            "format": "markdown",
        }
    ]
    [skill] = assets["skills"]
    assert skill["path"] == "skills/s/SKILL.md" and skill["files"] == [
        "skills/s/SKILL.md",
        "skills/s/ref/notes.md",
    ]
    [bundle] = assets["policies"]
    assert bundle["description"] is None and bundle["format"] == "rego"
    assert (
        bundle["files"] == ["policies/p/a.rego", "policies/p/b.rego"]
        and bundle["path"] == "policies/p/a.rego"
    )
    [mcp] = assets["mcp"]
    assert mcp["format"] == "yaml" and mcp["url"] == "https://{{host}}/mcp" and mcp["auth"] == "none"
    assert mcp["placeholders"] == [
        {"name": "host", "description": "Your host", "example": "m.example.com", "required": True}
    ]
    assert mcp["credential"] == {"description": "A token"}
    assert assets["commands"] == [] and assets["agents"] == []


def test_an_unreadable_front_matter_leaves_the_description_out() -> None:
    assets = library.assets_of({"standards": ["a"]}, ["standards/a.md"], {"standards/a.md": "---\n: [\n"})
    assert assets["standards"][0]["description"] is None


# --- the API ------------------------------------------------------------------------------------------------


def test_the_catalogue_lists_what_each_pack_holds(
    client: TestClient, tenants: dict[str, Any], db: Session
) -> None:
    seed(db, WEB_PACK)
    [pack] = client.get("/v1/library/packs", headers=ACME_DEV).json()["packs"]
    assert pack["contents"] == {
        "standards": ["web-style"],
        "skills": ["ui-review"],
        "commands": ["lint-web"],
        "agents": ["web-reviewer"],
        "policies": ["web_guard"],
        "mcp": ["status-page"],
    }


def test_a_versions_assets_by_kind(client: TestClient, tenants: dict[str, Any], db: Session) -> None:
    seed(db, WEB_PACK)
    response = client.get(f"{BASE}/latest/assets", headers=ACME_DEV)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["pack"], body["version"]) == ("web-basics", "1.0.0")
    assets = body["assets"]
    [standard] = assets["standards"]
    assert standard["description"] == "How we write web front ends"
    assert standard["path"] == "standards/web-style.md"
    [agent] = assets["agents"]
    assert agent["name"] == "web-reviewer" and agent["description"]
    [bundle] = assets["policies"]
    assert bundle["files"] == ["policies/web_guard/guard.rego"]
    [mcp] = assets["mcp"]
    assert mcp["placeholders"] == [
        {
            "name": "status_host",
            "description": "Your status page host",
            "example": "status.example.com",
            "required": True,
        }
    ]
    # Which templates the pack's default settings use (they need values when the defaults are adopted).
    assert body["default_mcp"] == ["status-page"]
    for path in (f"{BASE}/9.9.9/assets", "/v1/library/packs/nope/versions/latest/assets"):
        assert client.get(path, headers=ACME_DEV).status_code == 404
    assert client.get(f"{BASE}/latest/assets").status_code == 401


def test_a_file_as_json(client: TestClient, tenants: dict[str, Any], db: Session) -> None:
    seed(db, WEB_PACK)
    response = client.get(f"{BASE}/1.0.0/file", params={"path": "standards/web-style.md"}, headers=ACME_DEV)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["content"] == (WEB_PACK / "standards/web-style.md").read_text()
    assert body["binary"] is False and body["path"] == "standards/web-style.md"
    assert body["blob"].startswith("sha256:") and body["size"] == len(body["content"].encode())
    missing = client.get(f"{BASE}/1.0.0/file", params={"path": "nope.md"}, headers=ACME_DEV)
    assert missing.status_code == 404
    assert client.get(f"{BASE}/1.0.0/file", headers=ACME_DEV).status_code == 422  # path is required


def test_previewing_a_subscription_changes_nothing(
    client: TestClient, tenants: dict[str, Any], db: Session
) -> None:
    seed(db, WEB_PACK)
    assert preview(client, headers=ACME_DEV).status_code == 403  # config.edit, as subscribing
    response = preview(client, node="opco-nl", adopt_defaults=True)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["pack"], body["version"], body["node"]) == ("web-basics", "1.0.0", "opco-nl")
    assert body["node_file"] == "nodes/opco-nl/node.yaml"
    assert body["settings"]["before"] == {"standards": {"mode": "extendable", "add": ["security-basics"]}}
    after = body["settings"]["after"]
    assert after["standards"] == {"mode": "extendable", "add": ["security-basics", "web-style"]}
    assert after["policies"] == {"mode": "locked", "bundles": ["web_guard"]}
    # Adopted: the defaults for keys the node does not set; kept: the node's own.
    assert body["adopted"] == ["mcp", "permissions", "policies"] and body["kept"] == ["standards"]
    assert body["changed"] == [
        "agents",
        "commands",
        "mcp",
        "permissions",
        "policies",
        "skills",
        "standards",
    ]
    assert body["assets"]["mcp"] == ["status-page"] and body["skipped_mcp"] == []
    assert "packs/web-basics/pack.lock" in body["files"]["changed"] and body["files"]["removed"] == []
    assert db.scalar(select(func.count()).select_from(LibrarySubscription)) == 0
    assert db.scalar(select(func.count()).select_from(ConfigDraft)) == 0


def test_a_preview_without_mcp_values_skips_the_template(
    client: TestClient, tenants: dict[str, Any], db: Session
) -> None:
    seed(db, WEB_PACK)
    body = preview(client, mcp_values={}).json()
    assert body["assets"]["mcp"] == [] and body["skipped_mcp"] == ["status-page"]
    assert body["adopted"] == [] and body["kept"] == []
    # The same refusals as subscribing.
    bad = preview(client, mcp_values={"status-page": {"status_host": "localhost"}})
    assert bad.status_code == 422 and "not a public host" in bad.json()["detail"]
    needs = preview(client, adopt_defaults=True, mcp_values={})
    assert needs.status_code == 422 and "status-page" in needs.json()["detail"]
    assert preview(client, pack="nope").status_code == 404


def test_mcp_tools(client: TestClient, tenants: dict[str, Any], db: Session) -> None:
    seed(db, WEB_PACK)
    ok, version = mcp_call(client, ACME_OWNER_TOKEN, "get_library_pack", pack="web-basics", version="latest")
    assert ok and version["assets"]["mcp"][0]["placeholders"][0]["name"] == "status_host"
    ok, dry = mcp_call(
        client,
        ACME_OWNER_TOKEN,
        "preview_subscription",
        pack="web-basics",
        node="team-platform",
        mcp_values=VALUES,
    )
    assert ok and dry["assets"]["standards"] == ["web-style"], dry
    assert db.scalar(select(func.count()).select_from(ConfigDraft)) == 0
