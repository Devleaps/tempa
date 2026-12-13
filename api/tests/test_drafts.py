"""Config drafts (TEMPA-084): managed vs git mode, drafts with file operations and validation, concurrency and
rebase, text and semantic diff, preview against live, publish as a ui/mcp version, permissions, isolation."""

import base64
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from tempa_api.db.models import AuditLog, ConfigBundle, ConfigDraft, ConfigVersion, Node, Profile, Tenant
from tempa_api.services import config_store, drafts, tenant_settings
from tempa_api.services.config_store import bundle_from_files
from tempa_api.services.drafts import merge3
from tests.auth_helpers import auth, entra_token
from tests.conftest import CONFIG_FIXTURE
from tests.test_lifecycle import ACME_OWNER, HOME_OWNER
from tests.test_lifecycle import world as world  # noqa: F401 (the two-tenant fixture, through `two_tenants`)
from tests.test_mcp_server import call

OWNER = auth(entra_token("owner@example.com", ["grp-platform-owners"]))
LEAD = auth(entra_token("lead@example.com", ["grp-platform-leads"]))
NL_ADMIN = auth(entra_token("nl@example.com", ["grp-nl-admins"]))
AUDITOR = auth(entra_token("audit@example.com", ["grp-auditors"]))
DEV = auth(entra_token("dev@example.com", ["grp-platform"]))
OWNER_TOKEN = entra_token("owner@example.com", ["grp-platform-owners"])

TEAM = "nodes/opco-nl/dept-delivery/team-platform/node.yaml"
TEAM_YAML = """kind: team
id: team-platform
name: Platform
repos: [github.com/Devleaps/shop, github.com/Devleaps/billing-api]
groups:
  - { id: grp-platform, role: developer, default: true }
  - { id: grp-platform-leads, role: team_lead }
settings:
  standards: { mode: extendable, add: [python-fastapi] }
  skills: { mode: extendable, remove: [tdd-workflow] }
  policies: { mode: locked, bundles: [] }
  commands: { mode: open, add: [review] }
  agents: { mode: open, add: [reviewer] }
  permissions: { mode: open, ask: ["Bash(git push:*)"] }
  sync_interval: { mode: open, value: 15m }
"""
"""The fixture's team-platform without its own policy bundle (python_uv)."""
NEW_TEAM = "nodes/opco-nl/team-web/node.yaml"
NEW_TEAM_YAML = "kind: team\nid: team-web\nname: Web\nsettings:\n  standards: { mode: open, add: [nextjs] }\n"


def managed(client: TestClient) -> None:
    """The home tenant has a config source from the environment (git mode); make it managed."""
    response = client.patch("/v1/tenant/settings", json={"config_mode": "managed"}, headers=OWNER)
    assert response.status_code == 200, response.text
    assert response.json()["platform"]["config_mode"] == "managed"


def new_draft(client: TestClient, title: str = "Tidy up", headers: dict[str, str] = OWNER) -> dict[str, Any]:
    response = client.post("/v1/config/drafts", json={"title": title}, headers=headers)
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def put(
    client: TestClient, draft: str, path: str, content: str, revision: int | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"path": path, "content": content}
    if revision is not None:
        body["revision"] = revision
    response = client.put(f"/v1/config/drafts/{draft}/file", json=body, headers=OWNER)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def read(client: TestClient, draft: str, path: str) -> dict[str, Any]:
    response = client.get(f"/v1/config/drafts/{draft}/file", params={"path": path}, headers=OWNER)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def publish(client: TestClient, draft: str, **body: Any) -> Any:
    return client.post(f"/v1/config/drafts/{draft}/publish", json=body, headers=OWNER)


# --- mode ---------------------------------------------------------------------------------------------------


def test_the_config_mode_defaults_to_git_with_a_source_and_managed_without(settings: Any) -> None:
    with_source = tenant_settings.of_row("devleaps", None, None, settings)
    assert with_source.config_source is not None and with_source.config_mode == "git"
    assert tenant_settings.of_row("acme", None, None, settings).config_mode == "managed"
    explicit = tenant_settings.of_row("devleaps", None, {"config_mode": "managed"}, settings)
    assert explicit.config_mode == "managed" and explicit.sources["config_mode"] == "tenant"
    # A managed tenant is not synced from Git: its source stays stored, for switching back.
    assert tenant_settings.syncable_source(with_source, settings, ()) is not None
    assert tenant_settings.syncable_source(explicit, settings, ()) is None
    assert explicit.platform_json()["config_mode"] == "managed"


def test_git_mode_drafts_and_previews_but_refuses_publishing(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    draft = new_draft(client)
    assert draft["mode"] == "git" and draft["publish"]["allowed"] is False
    assert draft["publish"]["action"] == "pull_request"
    put(client, draft["id"], TEAM, TEAM_YAML)
    preview = client.post(
        f"/v1/config/drafts/{draft['id']}/preview", json={"node": "team-platform"}, headers=OWNER
    )
    assert preview.status_code == 200 and preview.json()["changed"] is True
    refused = publish(client, draft["id"])
    assert refused.status_code == 409
    assert refused.json()["detail"].endswith(
        "publish through a pull request on Devleaps/tempa-config-example"
    )
    assert refused.json()["action"] == "pull_request"
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None and tenant.live_config_version_id == published.id
    listing = client.get("/v1/config/drafts", headers=OWNER).json()
    assert listing["mode"] == "git" and "pull request" in listing["refusal"]


# --- lifecycle, files and validation ------------------------------------------------------------------------


def test_a_draft_lifecycle(client: TestClient, published: ConfigVersion, db: Session) -> None:
    draft = new_draft(client)
    assert draft["status"] == "open" and draft["revision"] == 1 and draft["valid"] is True
    assert draft["base"]["id"] == str(published.id) and draft["base_is_live"] is True
    assert draft["bundle_id"] == published.bundle_id  # it starts as the live tree
    assert "tenant.yaml" in {f["path"] for f in draft["files"]}
    assert set(draft["files"][0]) == {"path", "blob", "mode", "size"}  # never the content
    did = draft["id"]

    changed = put(client, did, "standards/nextjs.md", "# Next.js\n\nUse the app router.\n")
    assert changed["revision"] == 2 and changed["valid"] is True
    assert read(client, did, "standards/nextjs.md")["content"] == "# Next.js\n\nUse the app router.\n"
    renamed = client.post(
        f"/v1/config/drafts/{did}/rename",
        json={"path": "standards/nextjs.md", "to": "standards/next.md"},
        headers=OWNER,
    )
    assert renamed.status_code == 200 and renamed.json()["revision"] == 3
    paths = {f["path"] for f in renamed.json()["files"]}
    assert "standards/next.md" in paths and "standards/nextjs.md" not in paths
    deleted = client.delete(
        f"/v1/config/drafts/{did}/file", params={"path": "standards/next.md"}, headers=OWNER
    )
    assert deleted.status_code == 200 and deleted.json()["revision"] == 4
    assert deleted.json()["bundle_id"] == published.bundle_id  # back to the live tree
    assert (
        client.delete(
            f"/v1/config/drafts/{did}/file", params={"path": "standards/next.md"}, headers=OWNER
        ).status_code
        == 404
    )

    # A binary file round-trips as base64; the mode can be set.
    blob = b"\x89PNG\r\n\x1a\n\xff"
    binary = client.put(
        f"/v1/config/drafts/{did}/file",
        json={
            "path": "assets/logo.png",
            "content_base64": base64.b64encode(blob).decode(),
            "executable": True,
        },
        headers=OWNER,
    )
    assert binary.status_code == 200, binary.text
    logo = read(client, did, "assets/logo.png")
    assert logo["binary"] is True and base64.b64decode(logo["content_base64"]) == blob
    assert logo["mode"] == "100755" and logo["content"] is None

    listed = client.get("/v1/config/drafts", headers=OWNER).json()
    assert [d["id"] for d in listed["drafts"]] == [did] and "files" not in listed["drafts"][0]
    discarded = client.post(f"/v1/config/drafts/{did}/discard", json={}, headers=OWNER)
    assert discarded.status_code == 200 and discarded.json()["status"] == "discarded"
    assert client.get("/v1/config/drafts", headers=OWNER).json()["drafts"] == []
    everything = client.get("/v1/config/drafts", params={"status": "all"}, headers=OWNER).json()
    assert [d["status"] for d in everything["drafts"]] == ["discarded"]
    again = put_raw(client, did, "x.md", "x")
    assert again.status_code == 409 and "discarded" in again.json()["detail"]

    actions = [(r.action, r.target) for r in db.scalars(select(AuditLog).order_by(AuditLog.id))]
    assert ("config.draft_create", did) in actions and ("config.draft_discard", did) in actions


def put_raw(client: TestClient, draft: str, path: str, content: str, **extra: Any) -> Any:
    return client.put(
        f"/v1/config/drafts/{draft}/file", json={"path": path, "content": content, **extra}, headers=OWNER
    )


def test_every_change_is_validated(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    broken = put(client, did, TEAM, "kind: team\nid: team-platform\nsettings: { nonsense_setting: 1 }\n")
    assert broken["valid"] is False and broken["errors"] >= 1
    assert any(i["file"] == TEAM for i in broken["issues"])
    assert broken["publish"]["allowed"] is False
    # Shown without publishing, and fixed by the next change.
    assert client.get(f"/v1/config/drafts/{did}", headers=OWNER).json()["valid"] is False
    fixed = put(client, did, TEAM, TEAM_YAML)
    assert fixed["valid"] is True and fixed["issues"] == []
    # Another tenant's id in tenant.yaml is an issue too.
    tenant_yaml = read(client, did, "tenant.yaml")["content"]
    other = put(client, did, "tenant.yaml", tenant_yaml.replace("id: devleaps", "id: acme"))
    assert any("tenant id must be 'devleaps'" in i["message"] for i in other["issues"])


@pytest.mark.parametrize(
    ("path", "status"),
    [("../escape.md", 422), ("/abs.md", 422), ("tenant.yaml/below", 422), ("a//b.md", 422)],
)
def test_paths_follow_the_store_rules(
    client: TestClient, published: ConfigVersion, path: str, status: int
) -> None:
    did = new_draft(client)["id"]
    assert put_raw(client, did, path, "x").status_code == status


def test_the_store_caps_apply(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    big = put_raw(client, did, "big.md", "x" * (config_store.MAX_FILE_BYTES + 1))
    assert big.status_code == 422 and "larger than" in big.json()["detail"]
    both = put_raw(client, did, "x.md", "x", content_base64="eA==")
    assert both.status_code == 422


def test_a_stale_revision_is_refused(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    put(client, did, "standards/a.md", "# A\n", revision=1)
    stale = put_raw(client, did, "standards/b.md", "# B\n", revision=1)
    assert stale.status_code == 409
    assert stale.json()["action"] == "reload" and stale.json()["revision"] == 2
    assert put(client, did, "standards/b.md", "# B\n", revision=2)["revision"] == 3
    gone = client.delete(
        f"/v1/config/drafts/{did}/file", params={"path": "standards/a.md", "revision": 1}, headers=OWNER
    )
    assert gone.status_code == 409
    assert publish(client, did, revision=1).status_code == 409


# --- diff ---------------------------------------------------------------------------------------------------


def test_the_diff_has_text_and_meaning(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    put(client, did, TEAM, TEAM_YAML)
    put(client, did, NEW_TEAM, NEW_TEAM_YAML)
    put(client, did, "standards/nextjs.md", "# Next.js\n")
    client.delete(f"/v1/config/drafts/{did}/file", params={"path": "commands/review.md"}, headers=OWNER)
    put(client, did, TEAM, TEAM_YAML.replace("  commands: { mode: open, add: [review] }\n", ""))

    diff = client.get(f"/v1/config/drafts/{did}/diff", headers=OWNER)
    assert diff.status_code == 200, diff.text
    body = diff.json()
    assert body["against"] == "live" and body["version"]["id"] == str(published.id)
    files = {f["path"]: f for f in body["files"]}
    assert body["summary"] == {"added": 2, "removed": 1, "changed": 1}
    assert files[NEW_TEAM]["status"] == "added" and files[NEW_TEAM]["old"] is None
    assert files["commands/review.md"]["status"] == "removed"
    team = files[TEAM]
    assert team["status"] == "changed" and team["binary"] is False
    assert f"--- a/{TEAM}" in team["diff"] and f"+++ b/{TEAM}" in team["diff"]
    assert "-  policies: { mode: locked, bundles: [python_uv] }\n" in team["diff"]
    assert "+  policies: { mode: locked, bundles: [] }\n" in team["diff"]
    assert "--- /dev/null" in files[NEW_TEAM]["diff"]

    semantic = body["semantic"]
    assert semantic["nodes"]["added"] == ["team-web"] and semantic["nodes"]["removed"] == []
    [platform] = [n for n in semantic["nodes"]["changed"] if n["node"] == "team-platform"]
    assert platform["settings"] == {"added": [], "removed": ["commands"], "changed": ["policies"]}
    assert semantic["assets"]["standard"]["added"] == ["nextjs"]
    assert semantic["assets"]["command"]["removed"] == ["review"]
    assert semantic["tenant"] == [] and semantic["steps_changed"] is False

    # Against the base: the same here (the base is live); an untouched draft has no differences.
    assert (
        client.get(f"/v1/config/drafts/{did}/diff?against=base", headers=OWNER).json()["files"]
        == body["files"]
    )
    fresh = new_draft(client, "nothing")["id"]
    empty = client.get(f"/v1/config/drafts/{fresh}/diff", headers=OWNER).json()
    assert empty["files"] == [] and empty["semantic"]["nodes"]["changed"] == []


def test_an_invalid_draft_has_a_text_diff_only(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    put(client, did, "tenant.yaml", "id: devleaps\nname: [unclosed\n")
    body = client.get(f"/v1/config/drafts/{did}/diff", headers=OWNER).json()
    assert body["valid"] is False and body["errors"] >= 1 and body["semantic"] is None
    assert [f["path"] for f in body["files"]] == ["tenant.yaml"]


def test_text_diffs_are_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    no_newline = drafts.file_diffs(bundle_from_files({"x": "a"}), bundle_from_files({"x": "b"}))
    missing = "\\ No newline at end of file\n"
    assert no_newline[0]["diff"] == f"--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n{missing}+b\n{missing}"
    old = bundle_from_files({"a.md": "a\n" * 10, "b.md": "b\n", "bin": b"\xff\x00"})
    new = bundle_from_files({"a.md": "z\n" * 10, "b.md": "c\n", "bin": b"\xff\x01"})
    monkeypatch.setattr(drafts, "MAX_FILE_DIFF", 40)
    diffs = {d["path"]: d for d in drafts.file_diffs(old, new)}
    assert diffs["a.md"]["truncated"] is True and len(diffs["a.md"]["diff"]) == 40
    assert diffs["b.md"]["truncated"] is False and diffs["b.md"]["diff"].endswith("+c\n")
    assert diffs["bin"]["binary"] is True and diffs["bin"]["diff"] is None
    monkeypatch.setattr(drafts, "MAX_TEXT_DIFF_INPUT", 5)
    assert drafts.file_diffs(old, new)[0]["diff"] is None


# --- preview ------------------------------------------------------------------------------------------------


def test_preview_against_live_writes_nothing(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    did = new_draft(client)["id"]
    put(client, did, TEAM, TEAM_YAML)
    put(client, did, NEW_TEAM, NEW_TEAM_YAML)
    put(client, did, "standards/nextjs.md", "# Next.js\n")
    before = (
        db.scalar(select(func.count()).select_from(Profile)),
        db.scalar(select(func.count()).select_from(Node)),
    )

    body = {"node": "team-platform", "tool": "Bash", "input": {"command": "pip install x"}}
    response = client.post(f"/v1/config/drafts/{did}/preview", json=body, headers=OWNER)
    assert response.status_code == 200, response.text
    preview = response.json()
    bundles = {
        side: [b["name"] for b in preview[side]["profile"]["policies"]["bundles"]]
        for side in ("draft", "live")
    }
    assert bundles == {"draft": ["universal"], "live": ["universal", "python_uv"]}
    assert preview["draft"]["version"] == f"draft:{did}" and preview["live"]["version"] == "fixture1"
    assert preview["changed"] is True and preview["draft_errors"] == 0
    assert preview["explain"]["live"]["decision"] == "deny"
    assert preview["explain"]["live"]["policy_ids"] == ["python_uv"]
    assert preview["explain"]["draft"]["decision"] != "deny"

    # A node only the draft has; as one user sees it.
    me = client.get("/v1/me", headers=DEV).json()
    web = client.post(
        f"/v1/config/drafts/{did}/preview",
        json={"node": "team-web", "user": "dev@example.com"},
        headers=OWNER,
    ).json()
    assert web["live"] is None and web["changed"] is True and web["explain"] is None
    assert [s["name"] for s in web["draft"]["profile"]["standards"]][-1] == "nextjs"
    assert web["draft"]["profile"]["user"] == me["user_id"]
    unchanged = client.post(f"/v1/config/drafts/{did}/preview", json={"node": "team-data"}, headers=OWNER)
    assert unchanged.json()["changed"] is False

    db.expire_all()
    after = (
        db.scalar(select(func.count()).select_from(Profile)),
        db.scalar(select(func.count()).select_from(Node)),
    )
    assert after == before  # nothing was cached or synced
    assert (
        client.post(f"/v1/config/drafts/{did}/preview", json={"node": "nope"}, headers=OWNER).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/config/drafts/{did}/preview",
            json={"node": "team-platform", "user": "no@x.y"},
            headers=OWNER,
        ).status_code
        == 404
    )


def test_preview_is_limited_to_the_viewers_part_of_the_tree(
    client: TestClient, published: ConfigVersion
) -> None:
    did = new_draft(client)["id"]
    own = client.post(f"/v1/config/drafts/{did}/preview", json={"node": "team-platform"}, headers=LEAD)
    assert own.status_code == 200
    other = client.post(f"/v1/config/drafts/{did}/preview", json={"node": "team-data"}, headers=LEAD)
    assert other.status_code == 403


# --- publish ------------------------------------------------------------------------------------------------


def test_publish_makes_a_ui_version_live(client: TestClient, published: ConfigVersion, db: Session) -> None:
    managed(client)
    draft = new_draft(client)
    did = draft["id"]
    assert draft["mode"] == "managed" and draft["publish"] == {
        "allowed": True,
        "action": None,
        "reason": None,
    }
    put(client, did, TEAM, TEAM_YAML)
    put(client, did, "standards/nextjs.md", "# Next.js\n")
    response = publish(client, did, revision=3)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "published" and body["version"]["source"] == "ui"
    assert body["version"]["ref"] == did and body["version"]["status"] == "live"
    version = db.get(ConfigVersion, cast(Any, body["published_version"]))
    assert version is not None and version.created_by == "owner@example.com"
    assert body["version"]["id"] == str(version.id)
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None and tenant.live_config_version_id == version.id
    db.refresh(published)
    assert published.status == "superseded"
    # The developer's profile follows; the version's files are the draft's.
    effective = client.get("/v1/nodes/team-platform/effective", headers=OWNER).json()
    assert [b["name"] for b in effective["profile"]["policies"]["bundles"]] == ["universal"]
    assert effective["version"] == did
    file = client.get(f"/v1/config/versions/{version.id}/files/standards/nextjs.md", headers=OWNER)
    assert file.status_code == 200 and file.text == "# Next.js\n"
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "config.publish")).all()
    assert (entry.actor, entry.target, entry.channel) == ("owner@example.com", did, "api")
    assert entry.details["source"] == "ui" and entry.details["draft"] == did
    assert entry.details["title"] == "Tidy up" and entry.details["previous"] == "fixture1"
    # A published draft is closed.
    assert publish(client, did).status_code == 409
    assert put_raw(client, did, "x.md", "x").status_code == 409


def test_an_invalid_draft_is_not_published(client: TestClient, published: ConfigVersion) -> None:
    managed(client)
    did = new_draft(client)["id"]
    put(client, did, "tenant.yaml", "id: devleaps\nname: [unclosed\n")
    refused = publish(client, did)
    assert refused.status_code == 422 and refused.json()["action"] == "fix"
    assert refused.json()["issues"][0]["file"] == "tenant.yaml"
    assert client.get("/v1/config/versions", headers=OWNER).json()["versions"][0]["sha"] == "fixture1"


def test_publish_through_mcp_is_an_mcp_version(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    managed(client)
    ok, draft = call(client, OWNER_TOKEN, "create_draft", title="From an agent")
    assert ok, draft
    did = draft["id"]
    ok, changed = call(client, OWNER_TOKEN, "put_draft_file", draft_id=did, path=TEAM, content=TEAM_YAML)
    assert ok and changed["valid"] is True
    ok, file = call(client, OWNER_TOKEN, "get_draft_file", draft_id=did, path=TEAM)
    assert ok and file["content"] == TEAM_YAML
    ok, diff = call(client, OWNER_TOKEN, "diff_draft", draft_id=did)
    assert ok and diff["summary"]["changed"] == 1
    ok, preview = call(client, OWNER_TOKEN, "preview_draft", draft_id=did, node="team-platform")
    assert ok and preview["changed"] is True
    ok, listed = call(client, OWNER_TOKEN, "list_drafts")
    assert ok and [d["id"] for d in listed["drafts"]] == [did]
    ok, done = call(client, OWNER_TOKEN, "publish_draft", draft_id=did, revision=2)
    assert ok and done["version"]["source"] == "mcp"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.publish"))
    assert entry is not None and entry.channel == "mcp" and entry.details["source"] == "mcp"
    ok, text = call(client, OWNER_TOKEN, "discard_draft", draft_id=did)
    assert not ok and "409" in text


# --- rebase -------------------------------------------------------------------------------------------------


def test_a_draft_behind_live_is_rebased(client: TestClient, published: ConfigVersion) -> None:
    managed(client)
    first, second = new_draft(client, "first")["id"], new_draft(client, "second")["id"]
    put(client, first, TEAM, TEAM_YAML)
    put(client, second, "standards/nextjs.md", "# Next.js\n")
    assert publish(client, first).status_code == 200

    behind = publish(client, second)
    assert behind.status_code == 409 and behind.json()["action"] == "rebase"
    state = client.get(f"/v1/config/drafts/{second}", headers=OWNER).json()
    assert state["base_is_live"] is False and state["publish"]["action"] == "rebase"
    rebased = client.post(f"/v1/config/drafts/{second}/rebase", json={}, headers=OWNER)
    assert rebased.status_code == 200, rebased.text
    assert rebased.json()["rebased"] is True and rebased.json()["base_is_live"] is True
    # Both changes are in: the first draft's (now live) and the second's own.
    assert read(client, second, TEAM)["content"] == TEAM_YAML
    assert read(client, second, "standards/nextjs.md")["content"] == "# Next.js\n"
    assert (
        client.post(f"/v1/config/drafts/{second}/rebase", json={}, headers=OWNER).json()["rebased"] is False
    )
    assert publish(client, second).status_code == 200


def test_a_conflict_is_reported_and_resolved_per_file(client: TestClient, published: ConfigVersion) -> None:
    managed(client)
    first, second = new_draft(client, "first")["id"], new_draft(client, "second")["id"]
    put(client, first, "standards/git-and-pr.md", "# Git, first\n")
    put(client, second, "standards/git-and-pr.md", "# Git, second\n")
    put(client, second, "standards/nextjs.md", "# Next.js\n")
    assert publish(client, first).status_code == 200

    conflict = client.post(f"/v1/config/drafts/{second}/rebase", json={}, headers=OWNER)
    assert conflict.status_code == 409 and conflict.json()["action"] == "resolve"
    assert conflict.json()["conflicts"] == [
        {"path": "standards/git-and-pr.md", "draft": "changed", "live": "changed"}
    ]
    assert "standards/git-and-pr.md" in conflict.json()["detail"]
    resolved = client.post(
        f"/v1/config/drafts/{second}/rebase",
        json={"resolutions": {"standards/git-and-pr.md": "live"}},
        headers=OWNER,
    )
    assert resolved.status_code == 200, resolved.text
    assert read(client, second, "standards/git-and-pr.md")["content"] == "# Git, first\n"
    assert read(client, second, "standards/nextjs.md")["content"] == "# Next.js\n"


def test_the_three_way_merge() -> None:
    base = bundle_from_files({"same": "s", "mine": "1", "theirs": "1", "both": "1", "gone": "g", "drop": "d"})
    draft = bundle_from_files({"same": "s", "mine": "2", "theirs": "1", "both": "2", "drop": "d", "new": "n"})
    live = bundle_from_files({"same": "s", "mine": "1", "theirs": "3", "both": "3", "gone": "g", "add": "a"})
    merged, conflicts = merge3(base, draft, live)
    assert {f.path: f.data.decode() for f in merged} == {
        "same": "s",
        "mine": "2",
        "theirs": "3",
        "new": "n",
        "add": "a",
    }
    # "gone": deleted by the draft, kept by live; "drop": deleted by live, kept by the draft.
    assert [c.json() for c in conflicts] == [{"path": "both", "draft": "changed", "live": "changed"}]
    merged, conflicts = merge3(base, draft, live, {"both": "draft"})
    assert not conflicts and {f.path: f.data for f in merged}["both"] == b"2"
    # A resolution only applies to a conflict: a file only the draft changed stays the draft's.
    merged, _ = merge3(base, draft, live, {"both": "live", "mine": "live"})
    assert {f.path: f.data for f in merged}["mine"] == b"2" and {f.path: f.data for f in merged}[
        "both"
    ] == b"3"


# --- permissions and isolation ------------------------------------------------------------------------------


def test_who_may_do_what(client: TestClient, published: ConfigVersion) -> None:
    managed(client)
    did = new_draft(client)["id"]
    for reader in (LEAD, NL_ADMIN, AUDITOR):
        assert client.get("/v1/config/drafts", headers=reader).status_code == 200
        assert client.get(f"/v1/config/drafts/{did}", headers=reader).status_code == 200
        assert client.get(f"/v1/config/drafts/{did}/diff", headers=reader).status_code == 200
        assert client.post("/v1/config/drafts", json={}, headers=reader).status_code == 403
        assert (
            client.put(
                f"/v1/config/drafts/{did}/file", json={"path": "x.md", "content": "x"}, headers=reader
            ).status_code
            == 403
        )
        assert client.post(f"/v1/config/drafts/{did}/publish", json={}, headers=reader).status_code == 403
        assert client.post(f"/v1/config/drafts/{did}/discard", json={}, headers=reader).status_code == 403
        assert client.post(f"/v1/config/drafts/{did}/rebase", json={}, headers=reader).status_code == 403
    assert client.get("/v1/config/drafts", headers=DEV).status_code == 403
    assert client.get("/v1/config/drafts").status_code == 401
    assert client.get("/v1/config/drafts/not-a-uuid", headers=OWNER).status_code == 404


def test_drafts_stay_in_their_tenant(client: TestClient, request: pytest.FixtureRequest, db: Session) -> None:
    request.getfixturevalue("world")
    mine = client.post("/v1/config/drafts", json={"title": "home"}, headers=HOME_OWNER).json()["id"]
    theirs = client.post("/v1/config/drafts", json={"title": "acme"}, headers=ACME_OWNER)
    assert theirs.status_code == 201 and theirs.json()["base"]["ref"] == "acme-1"
    assert [d["title"] for d in client.get("/v1/config/drafts", headers=ACME_OWNER).json()["drafts"]] == [
        "acme"
    ]
    for method, path in (
        ("GET", f"/v1/config/drafts/{mine}"),
        ("GET", f"/v1/config/drafts/{mine}/diff"),
        ("POST", f"/v1/config/drafts/{mine}/discard"),
        ("POST", f"/v1/config/drafts/{mine}/publish"),
    ):
        assert client.request(method, path, json={}, headers=ACME_OWNER).status_code == 404, path
    # acme cannot base a draft on the home tenant's version either.
    home = db.scalar(select(ConfigVersion).where(ConfigVersion.tenant_id == "devleaps"))
    assert home is not None
    assert (
        client.post("/v1/config/drafts", json={"base": str(home.id)}, headers=ACME_OWNER).status_code == 404
    )


def test_open_drafts_keep_their_trees_through_garbage_collection(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    kept = new_draft(client, "kept")["id"]
    dropped = new_draft(client, "dropped")["id"]
    kept_tree = put(client, kept, "standards/kept.md", "# Kept\n")["bundle_id"]
    dropped_tree = put(client, dropped, "standards/dropped.md", "# Dropped\n")["bundle_id"]
    client.post(f"/v1/config/drafts/{dropped}/discard", json={}, headers=OWNER)
    db.execute(
        update(ConfigBundle)
        .where(ConfigBundle.tenant_id == "devleaps")
        .values(created_at=datetime.now(UTC) - timedelta(days=3))
    )
    db.commit()
    config_store.collect_garbage(db, "devleaps")
    db.commit()
    trees = set(db.scalars(select(ConfigBundle.id).where(ConfigBundle.tenant_id == "devleaps")))
    assert kept_tree in trees and dropped_tree not in trees and published.bundle_id in trees
    assert read(client, kept, "standards/kept.md")["content"] == "# Kept\n"
    gone = client.get(f"/v1/config/drafts/{dropped}/diff", headers=OWNER)
    assert gone.status_code == 410
    assert client.get(f"/v1/config/drafts/{dropped}", headers=OWNER).json()["files"] is None


def test_a_tenant_without_git_builds_its_first_config_in_a_draft(db: Session, settings: Any) -> None:
    """A managed tenant that never published starts from a tree with only its tenant.yaml and publishes its
    first version."""
    db.add(Tenant(id="devleaps", name="Devleaps", platform_settings={"config_mode": "managed"}))
    db.commit()
    draft = drafts.create(db, "devleaps", "owner@example.com", "first", None)
    assert draft.base_version_id is None and draft.valid is True  # the starter tenant.yaml
    for item in config_store.bundle_from_dir(CONFIG_FIXTURE).files:
        drafts.put_file(db, "devleaps", str(draft.id), item.path, item.data, "owner@example.com")
    assert draft.valid is True and draft.revision == 1 + len(
        config_store.bundle_from_dir(CONFIG_FIXTURE).files
    )
    done, version = drafts.publish_draft(db, settings, "devleaps", str(draft.id), "owner@example.com", "ui")
    assert done.status == "published" and version.status == "live" and version.source == "ui"
    assert db.scalar(select(func.count()).select_from(ConfigDraft)) == 1
    assert {n.key for n in db.scalars(select(Node))} >= {"devleaps", "team-platform"}


def test_a_new_tenants_first_draft_has_a_tenant_yaml_the_tree_tab_can_edit(
    client: TestClient, settings: Any, db: Session
) -> None:
    """No live version: the first draft is not an empty tree (409 "no tenant.yaml" on the Tree tab) but the
    tenant's own tenant.yaml with its id and name, valid, so nodes can be added under it at once."""
    # A new tenant's first owner: no published config grants roles yet.
    settings.bootstrap_admins = ["owner@example.com"]
    db.add(Tenant(id="devleaps", name="Devleaps", settings={}))
    db.commit()
    draft = new_draft(client, "First config")
    assert draft["base"] is None and draft["valid"] is True and draft["errors"] == 0
    assert [f["path"] for f in draft["files"]] == ["tenant.yaml"]
    assert read(client, draft["id"], "tenant.yaml")["content"] == "id: devleaps\nname: Devleaps\n"
    tree = client.get(f"/v1/config/drafts/{draft['id']}/tree", headers=OWNER)
    assert tree.status_code == 200, tree.text
    assert tree.json()["tenant"] == "devleaps"
    added = client.post(
        f"/v1/config/drafts/{draft['id']}/tree",
        json={
            "revision": draft["revision"],
            "operations": [{"op": "add_node", "id": "team-web", "kind": "team", "parent": "devleaps"}],
        },
        headers=OWNER,
    )
    assert added.status_code == 200, added.text
    assert added.json()["valid"] is True


def test_the_drafts_list_says_where_the_config_lives_without_credentials(
    client: TestClient, published: ConfigVersion
) -> None:
    """A team lead (config.read, no tenant settings) learns the tenant's config repo for links."""
    listing = client.get("/v1/config/drafts", headers=LEAD)
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["source"] == {
        "kind": "github",
        "repo": "Devleaps/tempa-config-example",
        "branch": "main",
        "path": "",
    }
    assert body["source_from"] == "environment"


def test_a_source_location_names_the_repo_and_never_the_credentials() -> None:
    git = tenant_settings.GitSourceSettings.model_validate(
        {
            "kind": "git",
            "url": "https://gitlab.example.com/acme/config.git",
            "branch": "release",
            "path": "tempa",
            "auth": {"type": "https_token", "secret": "git_token"},
        }
    )
    assert tenant_settings.source_location(git) == {
        "kind": "git",
        "url": "https://gitlab.example.com/acme/config.git",
        "branch": "release",
        "path": "tempa",
    }
    assert tenant_settings.source_location(None) is None
