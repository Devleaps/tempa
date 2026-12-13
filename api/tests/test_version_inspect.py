"""Config versions you can inspect (TEMPA-271): where each came from, who published it, the draft behind it,
and what changed between any two."""

from typing import Any, cast

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import ConfigVersion
from tempa_api.services import drafts, publish
from tempa_api.services.versions import origin_of
from tests.auth_helpers import auth, entra_token
from tests.test_config_store import fixture_bundle, upload
from tests.test_drafts import NEW_TEAM, OWNER, OWNER_TOKEN, managed, new_draft, put
from tests.test_lifecycle import ACME_OWNER
from tests.test_lifecycle import world as world  # noqa: F401 (the two-tenant fixture)
from tests.test_mcp_server import call

AUDITOR = auth(entra_token("audit@example.com", ["grp-auditors"]))
DEV = auth(entra_token("dev@example.com", ["grp-platform"]))
NEW_TEAM_YAML = "kind: team\nid: team-web\nname: Web\n"


def version(client: TestClient, ref: str, headers: dict[str, str] = OWNER) -> dict[str, Any]:
    response = client.get(f"/v1/config/versions/{ref}", headers=headers)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def diff(client: TestClient, ref: str, headers: dict[str, str] = OWNER, **query: str) -> Any:
    return client.get(f"/v1/config/versions/{ref}/diff", params=query, headers=headers)


def published_draft(client: TestClient, title: str = "Add team web") -> tuple[str, str]:
    """A draft that adds team-web, published: (draft id, version id)."""
    managed(client)
    draft = new_draft(client, title)
    put(client, draft["id"], NEW_TEAM, NEW_TEAM_YAML)
    response = client.post(f"/v1/config/drafts/{draft['id']}/publish", json={}, headers=OWNER)
    assert response.status_code == 200, response.text
    return draft["id"], response.json()["version"]["id"]


# --- origin: pure -------------------------------------------------------------------------------------------


def test_the_origin_is_derived_from_the_source_and_the_draft() -> None:
    assert origin_of("github", None) == "git"
    assert origin_of("git", None) == "git"
    assert origin_of("ui", None) == "draft"
    assert origin_of("mcp", {"source": "upload"}) == "draft"
    assert (
        origin_of("ui", {"source": "pack", "kind": "update", "pack": "python", "version": "1.2.0"}) == "pack"
    )
    assert origin_of("upload", {"source": "upload"}) == "upload"
    assert origin_of("import", None) == "import"


# --- a version's provenance ---------------------------------------------------------------------------------


def test_a_version_opens_with_its_source_author_and_draft(
    client: TestClient, published: ConfigVersion
) -> None:
    draft_id, version_id = published_draft(client)
    detail = version(client, version_id, AUDITOR)
    assert detail["source"] == "ui" and detail["origin"] == "draft"
    assert detail["created_by"] == "owner@example.com"
    assert detail["draft"] == {"id": draft_id, "title": "Add team web", "status": "published", "pack": None}
    assert detail["rolled_back"] is None and detail["errors"] == []

    git = version(client, "fixture1")
    assert git["origin"] == "git" and git["draft"] is None
    listed = client.get("/v1/config/versions", headers=AUDITOR).json()["versions"]
    assert [(v["origin"], v["draft"] and v["draft"]["id"]) for v in listed] == [
        ("draft", draft_id),
        ("git", None),
    ]


def test_a_pack_draft_and_an_upload_are_told_apart(
    client: TestClient, db: Session, published: ConfigVersion
) -> None:
    managed(client)
    pack = {"source": "pack", "kind": "subscribe", "pack": "python", "version": "1.0.0"}
    draft = drafts.create(db, "devleaps", "owner@example.com", "Subscribe to python", published, origin=pack)
    db.commit()
    put(client, str(draft.id), NEW_TEAM, NEW_TEAM_YAML)
    response = client.post(f"/v1/config/drafts/{draft.id}/publish", json={}, headers=OWNER)
    assert response.status_code == 200, response.text
    detail = version(client, response.json()["version"]["id"])
    assert detail["origin"] == "pack"
    assert detail["draft"]["pack"] == {"kind": "subscribe", "pack": "python", "version": "1.0.0"}

    uploaded = publish.publish_bundle(
        db, "devleaps", fixture_bundle({"standards/x.md": "# X\n"}), upload("u9")
    )
    assert version(client, str(uploaded.version.id))["origin"] == "upload"


def test_a_rollback_shows_who_made_the_version_live_again(
    client: TestClient, published: ConfigVersion
) -> None:
    published_draft(client)
    back = client.post("/v1/config/rollback", json={"version": str(published.id)}, headers=OWNER)
    assert back.status_code == 200, back.text
    rolled = version(client, str(published.id))["rolled_back"]
    assert rolled["by"] == "owner@example.com" and rolled["at"]


# --- compare ------------------------------------------------------------------------------------------------


def test_comparing_two_versions_gives_the_file_and_structured_diff(
    client: TestClient, published: ConfigVersion
) -> None:
    _, version_id = published_draft(client)
    # The default: against the newest published version before it.
    response = diff(client, version_id, AUDITOR)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"]["id"] == version_id and body["against"]["id"] == str(published.id)
    assert body["summary"] == {"added": 1, "removed": 0, "changed": 0}
    [added] = body["files"]
    assert added["path"] == NEW_TEAM and added["status"] == "added"
    assert "+kind: team" in added["diff"]
    assert body["semantic"]["nodes"]["added"] == ["team-web"]

    # The other way round, by ref, and against live (itself: nothing changes).
    back = diff(client, "fixture1", against=version_id).json()
    assert back["summary"] == {"added": 0, "removed": 1, "changed": 0}
    assert back["semantic"]["nodes"]["removed"] == ["team-web"]
    same = diff(client, version_id, against="live").json()
    assert same["files"] == [] and same["semantic"]["nodes"] == {"added": [], "removed": [], "changed": []}


def test_the_first_version_is_compared_with_nothing(client: TestClient, published: ConfigVersion) -> None:
    body = diff(client, "fixture1").json()
    assert body["against"] is None
    assert body["summary"]["added"] == len(body["files"]) > 0 and body["summary"]["removed"] == 0


def test_a_version_that_did_not_validate_has_only_the_file_diff(
    client: TestClient, db: Session, published: ConfigVersion
) -> None:
    bad = publish.publish_bundle(db, "devleaps", fixture_bundle({"tenant.yaml": "id: [\n"}), upload("bad1"))
    assert bad.version.status == "invalid"
    body = diff(client, str(bad.version.id)).json()
    assert body["semantic"] is None
    assert [f["path"] for f in body["files"]] == ["tenant.yaml"]


def test_compare_refuses_what_it_cannot_do(client: TestClient, db: Session, published: ConfigVersion) -> None:
    assert diff(client, "nope").status_code == 404
    assert diff(client, "fixture1", against="nope").status_code == 404
    db.add(ConfigVersion(tenant_id="devleaps", git_sha="old1", status="superseded"))
    db.commit()
    old = diff(client, "fixture1", against="old1")
    assert old.status_code == 409 and "config store" in old.json()["detail"]
    assert diff(client, "fixture1", DEV).status_code == 403
    assert client.get("/v1/config/versions/fixture1/diff").status_code == 401


def test_a_reader_of_another_tenant_sees_none_of_it(client: TestClient, db: Session, world: Any) -> None:
    devleaps = db.scalar(select(ConfigVersion).where(ConfigVersion.tenant_id == "devleaps"))
    acme = db.scalar(select(ConfigVersion).where(ConfigVersion.tenant_id == "acme"))
    assert devleaps is not None and acme is not None
    assert diff(client, str(acme.id), ACME_OWNER).status_code == 200
    for ref in (str(devleaps.id), devleaps.source_ref):
        assert client.get(f"/v1/config/versions/{ref}", headers=ACME_OWNER).status_code == 404
        assert diff(client, ref, ACME_OWNER).status_code == 404
        assert diff(client, str(acme.id), ACME_OWNER, against=ref).status_code == 404


def test_a_file_path_may_come_as_one_encoded_segment(client: TestClient, published: ConfigVersion) -> None:
    """tempa-web encodes the whole path as one segment (`a%2Fb`); it reads the same file."""
    path = "skills/tdd-workflow/SKILL.md"
    plain = client.get(f"/v1/config/versions/fixture1/files/{path}", headers=AUDITOR)
    encoded = client.get(f"/v1/config/versions/fixture1/files/{path.replace('/', '%2F')}", headers=AUDITOR)
    assert plain.status_code == encoded.status_code == 200
    assert encoded.content == plain.content


# --- MCP ----------------------------------------------------------------------------------------------------


def test_the_mcp_tools_open_and_compare_versions(client: TestClient, published: ConfigVersion) -> None:
    _, version_id = published_draft(client)
    ok, detail = call(client, OWNER_TOKEN, "get_config_version", version=version_id)
    assert ok, detail
    assert detail["origin"] == "draft" and NEW_TEAM in {f["path"] for f in detail["files"]}
    ok, file = call(client, OWNER_TOKEN, "read_config_version_file", version=version_id, path=NEW_TEAM)
    assert ok and file["content"] == NEW_TEAM_YAML
    ok, compared = call(client, OWNER_TOKEN, "diff_config_versions", version=version_id)
    assert ok and compared["semantic"]["nodes"]["added"] == ["team-web"]
