"""Library pack subscriptions (TEMPA-118): a pack materialised into the config through a draft, its assets in
the effective profile once published, local edits refused, update proposals as drafts (no duplicates, yanked
versions skipped), unsubscribe, visibility, Git tenants, row-level security and the MCP tools."""

import io
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import (
    AuditLog,
    ConfigDraft,
    LibraryPack,
    LibraryPackVersion,
    LibrarySubscription,
    Tenant,
)
from tempa_api.db.rls import bind_tenant
from tempa_api.services import config_store, library, subscriptions
from tempa_api.services.subscriptions import (
    add_assets,
    content_of,
    materialise,
    remove_assets,
    replace_settings,
)
from tempa_config import load_and_validate
from tests.auth_helpers import ACME_ENTRA_TENANT, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_library import seed, tar_gz
from tests.test_lifecycle import ACME_DEV, ACME_OWNER, HOME_OWNER, OPERATOR
from tests.test_lifecycle import world as world  # noqa: F401 (the two-tenant fixture, through `tenants`)
from tests.test_mcp_server import call as mcp_call

FIXTURES = Path(__file__).parent / "fixtures"
WEB_PACK = FIXTURES / "packs" / "web-basics"
PYTHON_PACK = FIXTURES / "packs" / "python-basics"
TEAM = "nodes/opco-nl/dept-delivery/team-platform/node.yaml"
VALUES = {"status-page": {"status_host": "status.acme.example"}}
ACME_OWNER_TOKEN = entra_token("owner@acme.example", ["grp-platform-owners"], tenant=ACME_ENTRA_TENANT)


def content(root: Path = WEB_PACK) -> subscriptions.PackContent:
    manifest = yaml.safe_load((root / "pack.yaml").read_text())
    return content_of(config_store.bundle_from_dir(root), manifest, "tempa")


def web_version(tmp_path: Path, version: str) -> Path:
    """web-basics at a newer version: adds the standard web-a11y and drops the command lint-web."""
    root = tmp_path / f"web-basics-{version}"
    shutil.copytree(WEB_PACK, root)
    manifest = yaml.safe_load((root / "pack.yaml").read_text())
    manifest["version"] = version
    manifest["changelog"].insert(0, {"version": version, "changes": [f"Add web-a11y ({version})"]})
    manifest["contents"]["standards"] = ["web-a11y", "web-style"]
    manifest["contents"]["commands"] = []
    (root / "pack.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    (root / "standards" / "web-a11y.md").write_text("---\ndescription: Accessibility\n---\n\n# A11y\n")
    (root / "commands" / "lint-web.md").unlink()
    return root


def config_with_pack(tmp_path: Path, values: dict[str, dict[str, str]] = VALUES) -> Path:
    """The fixture config with web-basics materialised and added to team-platform."""
    root = tmp_path / "config"
    shutil.copytree(CONFIG_FIXTURE, root)
    pack = content()
    for item in materialise(pack, "team-platform", values):
        target = root / item.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(item.data)
    node = root / TEAM
    names = subscriptions.filled(pack, values)
    text = node.read_text()
    node.write_text(replace_settings(text, add_assets(subscriptions.settings_of(text), names)))
    return root


def errors(root: Path) -> list[str]:
    model, issues = load_and_validate(root)
    return [str(i) for i in issues if i.level == "error"]


# --- the config side (pure) ---------------------------------------------------------------------------------


def test_a_materialised_pack_loads_with_the_config(tmp_path: Path) -> None:
    root = config_with_pack(tmp_path)
    model, issues = load_and_validate(root)
    assert model is not None, issues
    ref = model.packs["web-basics"]
    assert (ref.version, ref.publisher, ref.node) == ("1.0.0", "tempa", "team-platform")
    assert ref.bundle == config_store.bundle_from_dir(WEB_PACK).id
    assert ref.assets["standards"] == ["web-style"] and ref.assets["mcp"] == ["status-page"]
    assert model.standards["web-style"].source == "packs/web-basics/standards/web-style.md"
    assert model.policies["web_guard"].source == "packs/web-basics/policies/web_guard"
    assert model.mcp["status-page"].url == "https://status.acme.example/mcp"
    assert "python-fastapi" in model.standards  # the config's own assets stay


def test_files_under_packs_change_only_through_an_update(tmp_path: Path) -> None:
    root = config_with_pack(tmp_path)
    style = root / "packs/web-basics/standards/web-style.md"
    style.write_text(style.read_text() + "\nMy own rule.\n")
    assert any("changed by hand" in e for e in errors(root))
    shutil.copy(WEB_PACK / "standards/web-style.md", style)
    (root / "packs/web-basics/standards/extra.md").write_text("---\ndescription: x\n---\n")
    assert any("extra.md" in e and "not part of web-basics 1.0.0" in e for e in errors(root))
    (root / "packs/web-basics/standards/extra.md").unlink()
    (root / "packs/web-basics/commands/lint-web.md").unlink()
    assert any("missing" in e for e in errors(root))
    shutil.rmtree(root / "packs/web-basics")
    (root / "packs/stray").mkdir()
    (root / "packs/stray/standards").mkdir()
    (root / "packs/stray/standards/x.md").write_text("x")
    assert any("no pack.lock" in e for e in errors(root))


def test_a_forged_lock_does_not_pass(tmp_path: Path) -> None:
    root = config_with_pack(tmp_path)
    style = root / "packs/web-basics/standards/web-style.md"
    style.write_text("---\ndescription: mine\n---\n")
    lock = root / "packs/web-basics/pack.lock"
    body = yaml.safe_load(lock.read_text())
    body["files"]["standards/web-style.md"] = config_store.blob_hash(style.read_bytes())
    lock.write_text(yaml.safe_dump(body))
    assert any("are not those of web-basics 1.0.0" in e for e in errors(root))


def test_asset_names_are_one_namespace(tmp_path: Path) -> None:
    root = tmp_path / "config"
    shutil.copytree(CONFIG_FIXTURE, root)
    for item in materialise(content(PYTHON_PACK), "team-platform", {}):
        target = root / item.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(item.data)
    found = errors(root)
    assert any(
        "'tdd-workflow' of pack python-basics has the name of skills/tdd-workflow/SKILL.md" in e
        for e in found
    )
    assert any("'python_uv' of pack python-basics" in e for e in found)


def test_an_mcp_template_without_values_is_not_an_endpoint(tmp_path: Path) -> None:
    root = config_with_pack(tmp_path, values={})
    model, issues = load_and_validate(root)
    assert model is not None and "status-page" not in model.mcp
    assert any(i.level == "warning" and "no value for status_host" in i.message for i in issues)
    node = root / TEAM
    text = node.read_text()
    node.write_text(
        replace_settings(text, add_assets(subscriptions.settings_of(text), {"mcp": ["status-page"]}))
    )
    assert any("'status-page' does not exist" in e for e in errors(root))


def test_settings_edits_keep_the_rest_of_the_node_file() -> None:
    text = (
        "# The platform team\nkind: team\nid: team-platform\nsettings:\n"
        "  # standards first\n  standards: { mode: extendable, add: [python-fastapi] }\n"
        "  skills: { mode: extendable, remove: [ui-review] }\n"
        "  policies: { mode: locked, bundles: [python_uv] }\n\n# trailing\ngroups: []\n"
    )
    names = {
        "standards": ["web-style"],
        "skills": ["ui-review"],
        "policies": ["web_guard"],
        "mcp": ["status-page"],
    }
    added = add_assets(subscriptions.settings_of(text), names)
    assert added["standards"] == {"mode": "extendable", "add": ["python-fastapi", "web-style"]}
    assert added["skills"] == {"mode": "extendable", "add": ["ui-review"]}  # no longer removed
    assert added["policies"]["bundles"] == ["python_uv", "web_guard"]
    assert added["mcp"] == {"mode": "extendable", "add": ["status-page"]}
    edited = replace_settings(text, added)
    assert edited.startswith("# The platform team\nkind: team\nid: team-platform\nsettings:\n")
    assert edited.endswith("\n# trailing\ngroups: []\n")
    assert "  standards: {mode: extendable, add: [python-fastapi, web-style]}\n" in edited
    removed = remove_assets(subscriptions.settings_of(edited), names)
    assert removed == {
        "standards": {"mode": "extendable", "add": ["python-fastapi"]},
        "policies": {"mode": "locked", "bundles": ["python_uv"]},
    }
    # Adopted defaults: a key the node lacks takes the pack's mode; the node's own stay; permissions merge.
    adopted = add_assets(
        {"permissions": {"mode": "open", "deny": ["a"]}, "standards": {"mode": "open", "add": []}},
        {"standards": ["web-style"]},
        content().defaults,
    )
    assert adopted["standards"] == {"mode": "open", "add": ["web-style"]}
    assert adopted["policies"] == {"mode": "locked", "bundles": ["web_guard"]}
    assert adopted["permissions"]["deny"] == ["a", "Bash(npm publish:*)"]
    assert replace_settings("kind: team\nid: t\n", {}) == "kind: team\nid: t\n"
    assert replace_settings("kind: team\nid: t", {"mcp": {"mode": "open"}}) == (
        "kind: team\nid: t\nsettings:\n  mcp: {mode: open}\n"
    )


# --- the API ------------------------------------------------------------------------------------------------


@pytest.fixture
def tenants(world: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    """devleaps (home tenant with a config source: git mode) and acme (managed), both with a live config."""
    return world


def subscribe(client: TestClient, headers: dict[str, str] = ACME_OWNER, **body: Any) -> Any:
    payload = {"pack": "web-basics", "node": "team-platform", "mcp_values": VALUES} | body
    return client.post("/v1/library/subscriptions", json=payload, headers=headers)


def draft_file(client: TestClient, draft: str, path: str, headers: dict[str, str] = ACME_OWNER) -> str:
    response = client.get(f"/v1/config/drafts/{draft}/file", params={"path": path}, headers=headers)
    assert response.status_code == 200, response.text
    return cast(str, response.json()["content"])


def listed(client: TestClient, headers: dict[str, str] = ACME_OWNER, status: str = "current") -> Any:
    response = client.get("/v1/library/subscriptions", params={"status": status}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def publish(client: TestClient, draft: str, headers: dict[str, str] = ACME_OWNER) -> Any:
    return client.post(f"/v1/config/drafts/{draft}/publish", json={}, headers=headers)


def effective(client: TestClient, headers: dict[str, str] = ACME_OWNER) -> dict[str, Any]:
    response = client.get("/v1/nodes/team-platform/effective", headers=headers)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json()["profile"])


def names(profile: dict[str, Any], key: str) -> set[str]:
    items = profile["policies"]["bundles"] if key == "policies" else profile[key]
    return {i["name"] for i in items}


def subscribed(client: TestClient, db: Session) -> dict[str, Any]:
    """web-basics 1.0.0 seeded, subscribed by acme on team-platform and published."""
    seed(db, WEB_PACK)
    response = subscribe(client)
    assert response.status_code == 201, response.text
    body = cast(dict[str, Any], response.json())
    assert publish(client, body["draft"]["id"]).status_code == 200
    return body


def test_subscribing_makes_a_draft_and_publishing_it_makes_the_pack_live(
    client: TestClient, tenants: dict[str, Any], db: Session
) -> None:
    seed(db, WEB_PACK)
    assert subscribe(client, headers=ACME_DEV).status_code == 403  # config.edit: platform owners
    before = effective(client)
    response = subscribe(client)
    assert response.status_code == 201, response.text
    body = response.json()
    sub, draft = body["subscription"], body["draft"]
    assert (sub["pack"], sub["node"], sub["version"], sub["status"]) == (
        "web-basics",
        "team-platform",
        "1.0.0",
        "pending",
    )
    assert sub["draft"]["id"] == draft["id"] and sub["latest"] == "1.0.0" and sub["publisher"] == "tempa"
    assert draft["title"] == "Subscribe to web-basics 1.0.0 on team-platform"
    assert draft["origin"] == {
        "source": "pack",
        "kind": "subscribe",
        "pack": "web-basics",
        "version": "1.0.0",
    }
    assert "First release" in draft["description"]
    assert draft["valid"] is True, draft["issues"]
    assert draft["publish"]["allowed"] is True and body["git"] is None  # acme is managed
    paths = {f["path"] for f in draft["files"]}
    assert {"packs/web-basics/pack.lock", "packs/web-basics/standards/web-style.md"} <= paths
    lock = yaml.safe_load(draft_file(client, draft["id"], "packs/web-basics/pack.lock"))
    assert lock["bundle"] == config_store.bundle_from_dir(WEB_PACK).id and lock["node"] == "team-platform"
    assert lock["mcp_values"] == VALUES
    node = draft_file(client, draft["id"], TEAM)
    assert node.startswith("kind: team\nid: team-platform\n")
    assert "standards: {mode: extendable, add: [python-fastapi, web-style]}" in node
    diff = client.get(f"/v1/config/drafts/{draft['id']}/diff", headers=ACME_OWNER).json()
    assert diff["semantic"]["packs"] == {"added": ["web-basics"], "removed": [], "changed": []}
    assert diff["semantic"]["assets"]["standard"]["added"] == ["web-style"]
    # Nothing is live until the draft is published.
    assert names(effective(client), "standards") == names(before, "standards")
    assert "web-style" not in names(before, "standards")
    assert publish(client, draft["id"]).status_code == 200
    profile = effective(client)
    assert {"web-style", "python-fastapi"} <= names(profile, "standards")
    assert "ui-review" in names(profile, "skills") and "lint-web" in names(profile, "commands")
    assert "web-reviewer" in names(profile, "agents") and "web_guard" in names(profile, "policies")
    [mcp] = [m for m in profile["mcp"] if m["name"] == "status-page"]
    assert mcp["url"] == "https://status.acme.example/mcp"
    [current] = listed(client)["subscriptions"]
    assert current["status"] == "active" and current["draft"] is None and current["update_available"] is False
    [entry] = db.scalars(
        select(AuditLog).where(AuditLog.tenant_id == "acme", AuditLog.action == "library.subscribe")
    )
    assert entry.target == "web-basics@1.0.0" and entry.details["node"] == "team-platform"
    # One subscription per pack.
    again = subscribe(client)
    assert again.status_code == 409 and "already" in again.json()["detail"]


def test_subscribe_refusals(client: TestClient, tenants: dict[str, Any], db: Session) -> None:
    seed(db, WEB_PACK)
    assert subscribe(client, pack="nope").status_code == 404
    assert subscribe(client, version="9.9.9").status_code == 404
    assert subscribe(client, node="team-nope").status_code == 404
    bad = subscribe(client, mcp_values={"status-page": {"status_host": "evil.example/x?y"}})
    assert bad.status_code == 422
    private = subscribe(client, mcp_values={"status-page": {"status_host": "localhost"}})
    assert private.status_code == 422 and "not a public host" in private.json()["detail"]
    assert subscribe(client, mcp_values={"other": {}}).status_code == 422
    # Adopting the defaults needs the values of the MCP templates they name.
    needs = subscribe(client, adopt_defaults=True, mcp_values={})
    assert needs.status_code == 422 and "status-page" in needs.json()["detail"]
    # A pack whose assets have the names of the config's own.
    seed(db, PYTHON_PACK)
    clash = subscribe(client, pack="python-basics", mcp_values={})
    assert clash.status_code == 409 and "skills: tdd-workflow" in clash.json()["clashes"]
    assert db.scalar(select(func.count()).select_from(LibrarySubscription)) == 0
    assert db.scalar(select(func.count()).select_from(ConfigDraft)) == 0


def test_adopting_the_pack_defaults(client: TestClient, tenants: dict[str, Any], db: Session) -> None:
    seed(db, WEB_PACK)
    response = subscribe(client, node="opco-nl", adopt_defaults=True)
    assert response.status_code == 201, response.text
    draft = response.json()["draft"]
    assert draft["valid"] is True, draft["issues"]
    node = yaml.safe_load(draft_file(client, draft["id"], "nodes/opco-nl/node.yaml"))
    assert node["settings"]["standards"] == {"mode": "extendable", "add": ["security-basics", "web-style"]}
    assert node["settings"]["policies"] == {"mode": "locked", "bundles": ["web_guard"]}
    assert node["settings"]["permissions"] == {"mode": "extendable", "deny": ["Bash(npm publish:*)"]}
    assert node["settings"]["mcp"] == {"mode": "open", "add": ["status-page"]}


def test_local_edits_to_pack_files_are_refused(
    client: TestClient, tenants: dict[str, Any], db: Session
) -> None:
    subscribed(client, db)
    draft = client.post("/v1/config/drafts", json={"title": "mine"}, headers=ACME_OWNER).json()["id"]
    path = "packs/web-basics/standards/web-style.md"
    put = client.put(
        f"/v1/config/drafts/{draft}/file", json={"path": path, "content": "x"}, headers=ACME_OWNER
    )
    assert put.status_code == 422 and put.json()["action"] == "subscription"
    deleted = client.delete(f"/v1/config/drafts/{draft}/file", params={"path": path}, headers=ACME_OWNER)
    assert deleted.status_code == 422
    moved = client.post(
        f"/v1/config/drafts/{draft}/rename",
        json={"path": path, "to": "standards/mine.md"},
        headers=ACME_OWNER,
    )
    assert moved.status_code == 422
    into = client.post(
        f"/v1/config/drafts/{draft}/rename",
        json={"path": "standards/git-and-pr.md", "to": "packs/web-basics/standards/x.md"},
        headers=ACME_OWNER,
    )
    assert into.status_code == 422
    # Editing the node's settings (modes, dropping an item) stays the tenant's own.
    node = draft_file(client, draft, TEAM).replace("add: [review, lint-web]", "add: [review]")
    ok = client.put(
        f"/v1/config/drafts/{draft}/file", json={"path": TEAM, "content": node}, headers=ACME_OWNER
    )
    assert ok.status_code == 200 and ok.json()["valid"] is True


def test_update_proposals(client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path) -> None:
    subscribed(client, db)
    nothing = client.post("/v1/library/subscriptions/proposals", json={}, headers=ACME_OWNER).json()
    assert [p["outcome"] for p in nothing["proposals"]] == ["up_to_date"]
    seed(db, web_version(tmp_path, "1.1.0"))
    seed(db, web_version(tmp_path, "1.2.0"))
    library.yank(db, "web-basics", "1.2.0", actor="ops", reason="broken", audit_tenant="devleaps")
    db.commit()
    live = db.get(Tenant, "acme")
    assert live is not None
    live_before = live.live_config_version_id
    made = client.post("/v1/library/subscriptions/proposals", json={}, headers=ACME_OWNER).json()["proposals"]
    assert [(p["outcome"], p["version"]) for p in made] == [("proposed", "1.1.0")]  # 1.2.0 is yanked
    proposal = client.get(f"/v1/config/drafts/{made[0]['draft']}", headers=ACME_OWNER).json()
    assert proposal["title"] == "Update web-basics to 1.1.0" and proposal["valid"] is True, proposal["issues"]
    assert "## 1.1.0" in proposal["description"] and "Add web-a11y (1.1.0)" in proposal["description"]
    assert "First release" not in proposal["description"]  # only what is new since the pinned version
    node = draft_file(client, proposal["id"], TEAM)
    assert "add: [python-fastapi, web-style, web-a11y]" in node and "lint-web" not in node
    lock = yaml.safe_load(draft_file(client, proposal["id"], "packs/web-basics/pack.lock"))
    assert lock["version"] == "1.1.0" and lock["mcp_values"] == VALUES  # the values carry over
    # Never published by Tempa, and never a second one while it is open.
    db.expire_all()
    assert db.get(Tenant, "acme").live_config_version_id == live_before  # type: ignore[union-attr]
    again = client.post("/v1/library/subscriptions/proposals", json={}, headers=ACME_OWNER).json()[
        "proposals"
    ]
    assert [p["outcome"] for p in again] == ["open_proposal"]
    [sub] = listed(client)["subscriptions"]
    assert (
        sub["proposal"]["version"] == "1.1.0" and sub["update_available"] is True and sub["latest"] == "1.1.0"
    )
    # Publishing the proposal moves the pin.
    assert publish(client, proposal["id"]).status_code == 200
    [sub] = listed(client)["subscriptions"]
    assert (sub["version"], sub["proposal"], sub["update_available"]) == ("1.1.0", None, False)
    assert "web-a11y" in names(effective(client), "standards")
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "library.propose")).all()
    assert [e.details["to"] for e in entries] == ["1.1.0"]


def test_a_discarded_proposal_comes_again_and_a_yanked_pin_warns(
    client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path
) -> None:
    subscribed(client, db)
    seed(db, web_version(tmp_path, "1.1.0"))
    [made] = client.post("/v1/library/subscriptions/proposals", json={}, headers=ACME_OWNER).json()[
        "proposals"
    ]
    client.post(f"/v1/config/drafts/{made['draft']}/discard", json={}, headers=ACME_OWNER)
    [again] = client.post("/v1/library/subscriptions/proposals", json={}, headers=ACME_OWNER).json()[
        "proposals"
    ]
    assert again["outcome"] == "proposed" and again["draft"] != made["draft"]
    library.yank(db, "web-basics", "1.0.0", actor="ops", reason="leaks tokens", audit_tenant="devleaps")
    db.commit()
    [sub] = listed(client)["subscriptions"]
    assert sub["yanked"]["reason"] == "leaks tokens"
    assert sub["warning"] == "web-basics 1.0.0 was yanked (leaks tokens): update to 1.1.0"
    # Opting out of proposals.
    sid = sub["id"]
    off = client.patch(f"/v1/library/subscriptions/{sid}", json={"proposals": False}, headers=ACME_OWNER)
    assert off.status_code == 200 and off.json()["proposals"] is False
    client.post(f"/v1/config/drafts/{again['draft']}/discard", json={}, headers=ACME_OWNER)
    none = client.post("/v1/library/subscriptions/proposals", json={}, headers=ACME_OWNER).json()["proposals"]
    assert none == []


def test_publishing_a_new_version_proposes_it(
    client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path, settings: Settings
) -> None:
    subscribed(client, db)
    response = client.post(
        "/v1/operator/library/packs",
        content=tar_gz(web_version(tmp_path, "1.1.0"), top="web-basics"),
        headers=OPERATOR | {"Content-Type": "application/gzip"},
    )
    assert response.status_code == 201, response.text
    db.expire_all()
    [draft] = db.scalars(
        select(ConfigDraft).where(ConfigDraft.tenant_id == "acme", ConfigDraft.status == "open")
    ).all()
    assert draft.title == "Update web-basics to 1.1.0" and draft.created_by == subscriptions.PROPOSER
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "library.propose"))
    assert entry.tenant_id == "acme" and entry.actor == subscriptions.PROPOSER and entry.channel == "library"
    # The periodic job finds the open proposal and makes no second one.
    outcome = subscriptions.propose_everywhere(settings)
    assert outcome == {"tenants": 1, "proposed": 0, "failed": 0}


def test_unsubscribe(client: TestClient, tenants: dict[str, Any], db: Session) -> None:
    subscribed(client, db)
    [sub] = listed(client)["subscriptions"]
    response = client.delete(f"/v1/library/subscriptions/{sub['id']}", headers=ACME_OWNER)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["subscription"]["status"] == "unsubscribing"
    draft = body["draft"]
    assert draft["title"] == "Unsubscribe from web-basics" and draft["valid"] is True, draft["issues"]
    assert not any(f["path"].startswith("packs/") for f in draft["files"])
    assert "web-style" not in draft_file(client, draft["id"], TEAM)
    assert client.delete(f"/v1/library/subscriptions/{sub['id']}", headers=ACME_OWNER).status_code == 409
    assert publish(client, draft["id"]).status_code == 200
    assert listed(client)["subscriptions"] == []
    [ended] = listed(client, status="all")["subscriptions"]
    assert ended["status"] == "ended"
    assert "web-style" not in names(effective(client), "standards")
    # Subscribing again after it ended is fine.
    assert subscribe(client).status_code == 201


def test_unsubscribing_a_pending_subscription_discards_its_draft(
    client: TestClient, tenants: dict[str, Any], db: Session
) -> None:
    seed(db, WEB_PACK)
    body = subscribe(client).json()
    response = client.delete(f"/v1/library/subscriptions/{body['subscription']['id']}", headers=ACME_OWNER)
    assert response.status_code == 200 and response.json()["subscription"]["status"] == "ended"
    db.expire_all()
    discarded = db.get(ConfigDraft, uuid.UUID(body["draft"]["id"]))
    assert discarded is not None and discarded.status == "discarded"
    # A discarded subscribing draft ends its subscription too.
    second = subscribe(client).json()
    client.post(f"/v1/config/drafts/{second['draft']['id']}/discard", json={}, headers=ACME_OWNER)
    assert listed(client)["subscriptions"] == []


def partner_web_pack(db: Session, partner: str) -> None:
    """web-basics published by a partner for its clients (TEMPA-169's model)."""
    db.add(
        LibraryPack(
            id="web-basics",
            publisher=partner,
            name="Web",
            description="",
            visibility="partner_clients",
            created_by="x",
        )
    )
    db.flush()
    bundle = config_store.bundle_from_dir(WEB_PACK)
    library._save_blobs(db, "web-basics", bundle)
    db.add(
        LibraryPackVersion(
            pack_id="web-basics",
            version="1.0.0",
            bundle_id=bundle.id,
            manifest=bundle.manifest,
            file_count=len(bundle.files),
            total_size=bundle.total_size,
            pack=yaml.safe_load((WEB_PACK / "pack.yaml").read_text()) | {"changelog": []},
            changelog=[],
            published_by="x",
        )
    )
    db.commit()


def test_only_visible_packs_can_be_subscribed(
    client: TestClient, tenants: dict[str, Any], db: Session
) -> None:
    seed(db, WEB_PACK, visibility="private")  # the operators' own
    assert subscribe(client).status_code == 404
    assert subscribe(client, headers=HOME_OWNER).status_code == 404


def test_partner_clients_subscribe_to_their_partners_packs(
    client: TestClient, tenants: dict[str, Any], db: Session
) -> None:
    db.add(Tenant(id="initech", name="Initech", kind="partner"))
    db.flush()
    acme = db.get(Tenant, "acme")
    assert acme is not None
    acme.partner_id = "initech"
    db.commit()
    partner_web_pack(db, "initech")
    response = subscribe(client)
    assert response.status_code == 201, response.text
    assert response.json()["subscription"]["publisher"] == "initech"
    lock = yaml.safe_load(draft_file(client, response.json()["draft"]["id"], "packs/web-basics/pack.lock"))
    assert lock["publisher"] == "initech"
    assert subscribe(client, headers=HOME_OWNER).status_code == 404  # not a client of initech


def test_a_git_tenant_gets_the_files_to_commit(
    client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path
) -> None:
    seed(db, WEB_PACK)
    response = subscribe(client, headers=HOME_OWNER, mcp_values={})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["draft"]["publish"]["action"] == "pull_request"
    git = body["git"]
    assert git["archive"] == f"/v1/config/drafts/{body['draft']['id']}/archive"
    assert {"packs/web-basics/pack.lock", TEAM} <= set(git["changed"]) and git["removed"] == []
    assert publish(client, body["draft"]["id"], HOME_OWNER).json()["action"] == "pull_request"
    archive = client.get(git["archive"], headers=HOME_OWNER)
    assert archive.status_code == 200 and archive.headers["content-type"] == "application/zip"
    tree = tmp_path / "repo"
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        zipped.extractall(tree)
    assert (tree / "packs/web-basics/pack.lock").is_file()
    # The commit of those files goes live through Git: the subscription becomes active.
    publish_config(db, tree, sha="devleaps-2")
    [sub] = listed(client, HOME_OWNER)["subscriptions"]
    assert sub["status"] == "active"


def test_subscriptions_are_the_tenants_own(
    client: TestClient, tenants: dict[str, Any], db: Session, owner_engine: Engine
) -> None:
    seed(db, WEB_PACK)
    sid = subscribe(client).json()["subscription"]["id"]
    assert listed(client, HOME_OWNER)["subscriptions"] == []
    assert client.delete(f"/v1/library/subscriptions/{sid}", headers=HOME_OWNER).status_code == 404
    with Session(owner_engine) as session:
        bind_tenant(session, "devleaps")
        assert session.scalar(select(func.count()).select_from(LibrarySubscription)) == 0
    with Session(owner_engine) as session:
        assert session.scalar(select(func.count()).select_from(LibrarySubscription)) == 0  # no tenant: none
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        assert session.scalar(select(func.count()).select_from(LibrarySubscription)) == 1


def test_mcp_tools(client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path) -> None:
    seed(db, WEB_PACK)
    ok, body = mcp_call(
        client, ACME_OWNER_TOKEN, "subscribe_pack", pack="web-basics", node="team-platform", mcp_values=VALUES
    )
    assert ok, body
    assert publish(client, body["draft"]["id"]).status_code == 200
    ok, listing = mcp_call(client, ACME_OWNER_TOKEN, "list_subscriptions")
    assert ok and listing["subscriptions"][0]["status"] == "active"
    seed(db, web_version(tmp_path, "1.1.0"))
    ok, made = mcp_call(client, ACME_OWNER_TOKEN, "propose_pack_updates")
    assert ok and made["proposals"][0]["outcome"] == "proposed"
    ok, files = mcp_call(
        client, ACME_OWNER_TOKEN, "get_draft_archive", draft_id=made["proposals"][0]["draft"]
    )
    assert ok and "packs/web-basics/standards/web-a11y.md" in {f["path"] for f in files["files"]}
    sid = listing["subscriptions"][0]["id"]
    ok, switched = mcp_call(
        client, ACME_OWNER_TOKEN, "set_pack_proposals", subscription_id=sid, proposals=False
    )
    assert ok and switched["proposals"] is False
    ok, ended = mcp_call(client, ACME_OWNER_TOKEN, "unsubscribe_pack", subscription_id=sid)
    assert ok and ended["subscription"]["status"] == "unsubscribing"
    channels = {r.action: r.channel for r in db.scalars(select(AuditLog).where(AuditLog.tenant_id == "acme"))}
    assert channels["library.subscribe"] == "mcp" and channels["library.unsubscribe"] == "mcp"
