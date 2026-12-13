"""The config store (TEMPA-078): content-addressed bundles per tenant, one publishing pipeline for every
source, history, rollback and file reads by version, lifecycle and garbage collection."""

import base64
import json
import shutil
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from tempa_api.db.models import AuditLog, ConfigBlob, ConfigBundle, ConfigVersion, Node, Tenant
from tempa_api.db.rls import bind_tenant
from tempa_api.services import config_store, lifecycle, publish
from tempa_api.services.config_store import (
    EXECUTABLE,
    MAX_FILE_BYTES,
    Bundle,
    BundleError,
    BundleFile,
    bundle_from_dir,
    bundle_from_files,
    manifest_id,
)
from tempa_api.services.publish import Origin
from tests.auth_helpers import auth
from tests.conftest import CONFIG_FIXTURE
from tests.test_config_sync import (
    OWNER,
    FakeGitHub,
    push,
)
from tests.test_config_sync import (
    github as github,  # noqa: F401 (the fake GitHub fixture, used through `gh`)
)
from tests.test_config_sync import (
    overlay as overlay,  # noqa: F401 (its overlay variant, used through getfixturevalue)
)
from tests.test_lifecycle import (
    ACME_OWNER,
    HOME_OWNER,
    OPERATOR,
    audit_rows,
)
from tests.test_lifecycle import (
    world as world,  # noqa: F401 (the two-tenant fixture, used through `two_tenants`)
)
from tests.test_tenant_isolation import acme_config

FIXTURES = Path(__file__).parent / "fixtures" / "config"


@pytest.fixture
def gh(request: pytest.FixtureRequest) -> FakeGitHub:
    """The fake GitHub of tests/test_config_sync.py: good1, good2 (with standards/nextjs.md) and bad."""
    return cast(FakeGitHub, request.getfixturevalue("github"))


@pytest.fixture
def two_tenants(request: pytest.FixtureRequest) -> dict[str, Any]:
    """devleaps and acme with a live config each, owners and the operator (tests/test_lifecycle.py)."""
    return cast(dict[str, Any], request.getfixturevalue("world"))


def upload(name: str, actor: str = "owner@example.com") -> Origin:
    return Origin(source="upload", ref=name, actor=actor, channel="api")


def fixture_bundle(changes: dict[str, str] | None = None, path: Path = CONFIG_FIXTURE) -> Bundle:
    """The valid fixture tree as a bundle, with some files replaced or added: a version without GitHub."""
    base = bundle_from_dir(path)
    files = {f.path: f.data for f in base.files} | {k: v.encode() for k, v in (changes or {}).items()}
    return bundle_from_files(files)


# --- bundles: pure ----------------------------------------------------------------------------------------


def test_the_bundle_id_is_stable_and_content_addressed(tmp_path: Path) -> None:
    first, second = bundle_from_dir(CONFIG_FIXTURE), bundle_from_dir(CONFIG_FIXTURE)
    assert first.id == second.id and first.id.startswith("sha256:") and len(first.id) == 71
    assert first.id == manifest_id(first.manifest)
    # The id is the canonical manifest's hash: independent of the order files come in.
    shuffled = Bundle.of(reversed(first.files))
    assert shuffled.id == first.id and [f.path for f in shuffled.files] == sorted(f.path for f in first.files)
    # A copy elsewhere on disk is the same bundle; one changed byte or mode is another.
    copy = tmp_path / "copy"
    shutil.copytree(CONFIG_FIXTURE, copy)
    assert bundle_from_dir(copy).id == first.id
    (copy / "standards" / "git-and-pr.md").write_text("# changed\n")
    assert bundle_from_dir(copy).id != first.id
    files = {f.path: f.data for f in first.files}
    assert bundle_from_files(files, executable=["tenant.yaml"]).id != first.id
    assert bundle_from_files(files).id == first.id
    # The manifest maps paths to blob and mode only; the blob is the file's sha256.
    entry = first.manifest["tenant.yaml"]
    assert set(entry) == {"blob", "mode"} and entry["mode"] == "100644"
    assert entry["blob"] == config_store.blob_hash((CONFIG_FIXTURE / "tenant.yaml").read_bytes())


def test_a_known_manifest_has_a_known_id() -> None:
    """Pinned so the canonical form never changes by accident (it would change every bundle id)."""
    bundle = bundle_from_files({"b.md": "b\n", "a/x.yaml": "x: 1\n"})
    assert list(bundle.manifest) == ["a/x.yaml", "b.md"]
    canonical = json.dumps(bundle.manifest, sort_keys=True, separators=(",", ":"))
    assert canonical.startswith('{"a/x.yaml":{"blob":"sha256:')
    assert bundle.id == manifest_id(json.loads(canonical))


def test_bundles_from_disk_skip_git_and_refuse_links(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / ".git" / "objects").mkdir(parents=True)
    (tree / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (tree / ".github" / "workflows").mkdir(parents=True)
    (tree / ".github" / "workflows" / "validate.yml").write_text("on: pull_request\n")
    (tree / "run.sh").write_text("#!/bin/sh\n")
    (tree / "run.sh").chmod(0o755)
    bundle = bundle_from_dir(tree)
    assert [f.path for f in bundle.files] == [".github/workflows/validate.yml", "run.sh"]
    assert bundle.manifest["run.sh"]["mode"] == EXECUTABLE
    (tree / "link").symlink_to(tree / "run.sh")
    with pytest.raises(BundleError, match="symbolic link"):
        bundle_from_dir(tree)


@pytest.mark.parametrize(
    "path", ["", "/etc/passwd", "../x", "a/../b", "a//b", "./a", "a\\b", "a\0b", "x" * 600]
)
def test_bundle_paths_are_checked(path: str) -> None:
    with pytest.raises(BundleError, match="not a valid path"):
        bundle_from_files({path: "x"})


def test_bundle_caps_and_shape() -> None:
    with pytest.raises(BundleError, match="larger than"):
        bundle_from_files({"big.md": b"x" * (MAX_FILE_BYTES + 1)})
    with pytest.raises(BundleError, match="both a file and a folder"):
        bundle_from_files({"a": "x", "a/b": "y"})
    with pytest.raises(BundleError, match="twice"):
        Bundle.of([BundleFile("a", b"1"), BundleFile("a", b"2")])
    with pytest.raises(BundleError, match="mode"):
        Bundle.of([BundleFile("a", b"1", "120000")])


def test_materialise_writes_the_tree_back(tmp_path: Path) -> None:
    bundle = bundle_from_files({"tenant.yaml": "id: x\n", "bin/run": "#!/bin/sh\n"}, executable=["bin/run"])
    config_store.materialise(bundle, tmp_path)
    assert (tmp_path / "tenant.yaml").read_text() == "id: x\n"
    assert (tmp_path / "bin" / "run").stat().st_mode & 0o111
    assert bundle_from_dir(tmp_path).id == bundle.id


# --- the store ---------------------------------------------------------------------------------------------


def count(db: Session, model: type[ConfigBlob] | type[ConfigBundle], tenant: str = "devleaps") -> int:
    return db.scalar(select(func.count()).select_from(model).where(model.tenant_id == tenant)) or 0


def test_blobs_are_stored_once_and_compressed(db: Session) -> None:
    ensure = Tenant(id="devleaps", name="Devleaps")
    db.add(ensure)
    db.flush()
    first = fixture_bundle()
    stored = config_store.save(db, "devleaps", first, "me")
    assert (stored.id, stored.file_count, stored.total_size) == (first.id, len(first.files), first.total_size)
    distinct = len({f.blob for f in first.files})
    assert count(db, ConfigBlob) == distinct and count(db, ConfigBundle) == 1
    # The same tree again: nothing new. One file changed: one new blob, one new bundle.
    assert config_store.save(db, "devleaps", fixture_bundle(), "me").id == first.id
    assert count(db, ConfigBlob) == distinct and count(db, ConfigBundle) == 1
    second = fixture_bundle({"standards/nextjs.md": "# Next.js\n"})
    config_store.save(db, "devleaps", second, "me")
    assert count(db, ConfigBlob) == distinct + 1 and count(db, ConfigBundle) == 2
    db.commit()
    # Stored zlib-compressed; the tree comes back byte for byte.
    blob = db.scalar(
        select(ConfigBlob).where(ConfigBlob.hash == second.manifest["standards/nextjs.md"]["blob"])
    )
    assert blob is not None and zlib.decompress(blob.data) == b"# Next.js\n" and blob.compression == "zlib"
    assert config_store.load(db, "devleaps", second.id) == second
    assert config_store.usage(db, "devleaps")["bundles"] == 2


def test_a_tampered_blob_is_refused_on_read(db: Session, engine: Engine) -> None:
    db.add(Tenant(id="devleaps", name="Devleaps"))
    db.flush()
    bundle = bundle_from_files({"tenant.yaml": "id: devleaps\n"})
    row = config_store.save(db, "devleaps", bundle, "me")
    db.commit()
    with engine.begin() as conn:  # the superuser, simulating a changed row
        conn.execute(update(ConfigBlob).values(data=zlib.compress(b"id: evil\n")))
    db.expire_all()
    with pytest.raises(ValueError, match="does not match"):
        config_store.read_file(db, row, "tenant.yaml")


# --- one pipeline, any source ------------------------------------------------------------------------------


def test_a_version_from_a_bundle_without_github(db: Session) -> None:
    result = publish.publish_bundle(db, "devleaps", fixture_bundle(), upload("upload-1"))
    assert result.published and not [i for i in result.issues if i.level == "error"]
    version = result.version
    assert (version.source, version.source_ref, version.git_sha, version.status) == (
        "upload",
        "upload-1",
        None,
        "live",
    )
    assert version.bundle_id == fixture_bundle().id and version.created_by == "owner@example.com"
    assert version.snapshot is not None
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None and tenant.live_config_version_id == version.id
    assert {n.key for n in db.scalars(select(Node))} >= {"devleaps", "team-platform"}
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.publish"))
    assert entry is not None and (entry.actor, entry.target, entry.channel) == (
        "owner@example.com",
        "upload-1",
        "api",
    )
    assert entry.details["source"] == "upload" and entry.details["bundle"] == version.bundle_id
    # The same upload again keeps its outcome.
    again = publish.publish_bundle(db, "devleaps", fixture_bundle(), upload("upload-1"))
    assert again.version.id == version.id and again.published
    assert len(db.scalars(select(ConfigVersion)).all()) == 1


def test_an_invalid_bundle_is_recorded_and_the_live_version_stays(db: Session) -> None:
    live = publish.publish_bundle(db, "devleaps", fixture_bundle(), upload("u1")).version
    bad = fixture_bundle({"tenant.yaml": "id: devleaps\nname: [unclosed\n"})
    result = publish.publish_bundle(db, "devleaps", bad, upload("u2"))
    assert not result.published and result.version.status == "invalid"
    assert result.version.bundle_id == bad.id  # an invalid version's files can be read too
    assert result.version.errors and result.version.errors[0]["file"] == "tenant.yaml"
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None and tenant.live_config_version_id == live.id


def test_a_config_of_another_tenant_is_refused_from_any_source(db: Session) -> None:
    result = publish.publish_bundle(db, "acme", fixture_bundle(), upload("u1", "owner@acme.example"))
    assert not result.published
    assert any("tenant id must be 'acme'" in i.message for i in result.issues)


def test_a_tree_that_cannot_be_a_bundle_is_an_invalid_version(db: Session) -> None:
    result = publish.publish_bundle(db, "devleaps", BundleError("larger than 32 MiB in all"), upload("u1"))
    assert not result.published and result.version.bundle_id is None
    assert result.version.errors[0]["file"] == "(bundle)"


def test_github_versions_go_through_the_store(client: TestClient, gh: FakeGitHub, db: Session) -> None:
    push(client, "good1")
    push(client, "good2")
    versions = {v.source_ref: v for v in db.scalars(select(ConfigVersion))}
    assert {(v.source, v.git_sha, v.created_by) for v in versions.values()} == {
        ("github", "good1", "github:joost"),
        ("github", "good2", "github:joost"),
    }
    assert versions["good1"].bundle_id == bundle_from_dir(FIXTURES / "valid").id
    assert versions["good2"].bundle_id == bundle_from_dir(gh.trees["good2"]).id
    # good2 only added a file: one blob more than good1.
    assert count(db, ConfigBlob) == len({f.blob for f in bundle_from_dir(gh.trees["good2"]).files})
    files = client.get("/v1/config/versions/good2/files", headers=auth(OWNER)).json()["files"]
    assert "standards/nextjs.md" in {f["path"] for f in files}


def test_an_overlay_version_stores_the_merged_tree(
    client: TestClient, request: pytest.FixtureRequest, db: Session
) -> None:
    fake = cast(FakeGitHub, request.getfixturevalue("overlay"))
    push(client, "good1")
    [version] = db.scalars(select(ConfigVersion)).all()
    assert version.source_ref == version.git_sha and "+" in version.source_ref
    files = client.get(f"/v1/config/versions/{version.id}/files", headers=auth(OWNER)).json()["files"]
    paths = {f["path"] for f in files}
    assert "nodes/demo/demo-dev/node.yaml" in paths and "tenant.yaml" in paths
    assert "README.md" not in paths  # the overlay's README is not merged
    assert fake.statuses  # commit statuses as before


# --- history, rollback and files by version ----------------------------------------------------------------


def test_history_and_rollback_across_sources(client: TestClient, gh: FakeGitHub, db: Session) -> None:
    push(client, "good1")
    uploaded = publish.publish_bundle(
        db, "devleaps", fixture_bundle({"standards/extra.md": "# Extra\n"}), upload("upload-7")
    ).version
    versions = client.get("/v1/config/versions", headers=auth(OWNER)).json()["versions"]
    assert [(v["source"], v["source_ref"], v["sha"], v["live"]) for v in versions] == [
        ("upload", "upload-7", "upload-7", True),
        ("github", "good1", "good1", False),
    ]
    assert versions[0]["base_sha"] is None and versions[1]["base_sha"] == "good1"
    assert versions[0]["bundle_id"] == uploaded.bundle_id and versions[0]["created_by"] == "owner@example.com"
    github_id = versions[1]["id"]

    # Back to the GitHub version by its id, then to the upload by its ref.
    back = client.post("/v1/config/rollback", json={"version": github_id}, headers=auth(OWNER))
    assert back.status_code == 200, back.text
    assert back.json()["source"] == "github" and back.json()["live"] is True
    forward = client.post("/v1/config/rollback", json={"sha": "upload-7"}, headers=auth(OWNER))
    assert forward.status_code == 200 and forward.json()["id"] == str(uploaded.id)
    rollbacks = audit_rows(db, "devleaps", "config.rollback")
    assert [(r.target, r.details["previous"], r.details["source"]) for r in rollbacks] == [
        ("good1", "upload-7", "github"),
        ("upload-7", "good1", "upload"),
    ]
    assert client.get(f"/v1/config/versions/{uploaded.id}", headers=auth(OWNER)).json()["source"] == "upload"
    assert client.post("/v1/config/rollback", json={}, headers=auth(OWNER)).status_code == 422


def test_file_reads_by_version(client: TestClient, db: Session, published: ConfigVersion) -> None:
    files_in = {f.path: f.data for f in fixture_bundle().files} | {
        "assets/logo.png": b"\x89PNG\r\n\x1a\n\xff"
    }
    version = publish.publish_bundle(db, "devleaps", bundle_from_files(files_in), upload("u1")).version
    listing = client.get(f"/v1/config/versions/{version.id}/files", headers=auth(OWNER))
    assert listing.status_code == 200
    body = listing.json()
    assert body["bundle_id"] == version.bundle_id
    files = {f["path"]: f for f in body["files"]}
    assert set(files["tenant.yaml"]) == {"path", "blob", "mode", "size"}  # never the content
    assert files["tenant.yaml"]["size"] == len((CONFIG_FIXTURE / "tenant.yaml").read_bytes())
    assert [f["path"] for f in body["files"]] == sorted(files)

    text = client.get(
        f"/v1/config/versions/{version.id}/files/skills/tdd-workflow/SKILL.md", headers=auth(OWNER)
    )
    assert text.status_code == 200
    assert text.content == (CONFIG_FIXTURE / "skills" / "tdd-workflow" / "SKILL.md").read_bytes()
    assert text.headers["content-type"] == "text/plain; charset=utf-8"
    assert text.headers["etag"] == f'"{files["skills/tdd-workflow/SKILL.md"]["blob"]}"'
    assert text.headers["x-content-type-options"] == "nosniff"
    binary = client.get("/v1/config/versions/u1/files/assets/logo.png", headers=auth(OWNER))
    assert binary.headers["content-type"] == "application/octet-stream"
    assert binary.headers["content-disposition"] == "attachment"
    assert binary.content == b"\x89PNG\r\n\x1a\n\xff"

    missing = client.get(f"/v1/config/versions/{version.id}/files/nope.md", headers=auth(OWNER))
    assert missing.status_code == 404
    assert client.get("/v1/config/versions/nope/files", headers=auth(OWNER)).status_code == 404
    # The fixture version from conftest is in the store too; a version from before the store is not.
    assert client.get("/v1/config/versions/fixture1/files", headers=auth(OWNER)).status_code == 200
    db.add(ConfigVersion(tenant_id="devleaps", git_sha="old1", status="superseded"))
    db.commit()
    old = client.get("/v1/config/versions/old1/files", headers=auth(OWNER))
    assert old.status_code == 404 and "before" in old.json()["detail"]
    assert client.get("/v1/config/versions/old1/files").status_code == 401


def test_file_reads_stay_in_the_tenant(client: TestClient, two_tenants: dict[str, Any], db: Session) -> None:
    devleaps = db.scalar(select(ConfigVersion).where(ConfigVersion.tenant_id == "devleaps"))
    acme = db.scalar(select(ConfigVersion).where(ConfigVersion.tenant_id == "acme"))
    assert devleaps is not None and acme is not None
    own = client.get(f"/v1/config/versions/{acme.id}/files/tenant.yaml", headers=ACME_OWNER)
    assert own.status_code == 200 and b"id: acme" in own.content
    for ref in (str(devleaps.id), devleaps.source_ref):
        assert client.get(f"/v1/config/versions/{ref}/files", headers=ACME_OWNER).status_code == 404
        theirs = client.get(f"/v1/config/versions/{ref}/files/tenant.yaml", headers=ACME_OWNER)
        assert theirs.status_code == 404
    assert client.get(f"/v1/config/versions/{devleaps.id}/files", headers=HOME_OWNER).status_code == 200


def test_the_store_is_isolated_by_row_level_security(
    two_tenants: dict[str, Any], db: Session, owner_engine: Engine
) -> None:
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        tenants = set(session.scalars(select(ConfigBlob.tenant_id))) | set(
            session.scalars(select(ConfigBundle.tenant_id))
        )
        assert tenants == {"acme"}
        devleaps = db.scalar(select(ConfigBundle).where(ConfigBundle.tenant_id == "devleaps"))
        assert devleaps is not None
        with pytest.raises(KeyError):
            config_store.load(session, "devleaps", devleaps.id)
        # Saving the other tenant's bundle from acme's session is refused by the policy.
        with pytest.raises(Exception, match="row-level security"):
            config_store.save(session, "devleaps", bundle_from_files({"x.md": "acme was here\n"}), "x")
        session.rollback()


# --- lifecycle and garbage collection ----------------------------------------------------------------------


def test_the_export_has_the_manifests_and_the_files(
    two_tenants: dict[str, Any], owner_engine: Engine
) -> None:
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")
        data = json.loads(b"".join(lifecycle.export_tenant(session, "acme", "me")))
    tables = data["tables"]
    [bundle] = tables["config_bundles"]
    blobs = {b["hash"]: b for b in tables["config_blobs"]}
    assert {e["blob"] for e in bundle["manifest"].values()} == set(blobs)
    tenant_yaml = blobs[bundle["manifest"]["tenant.yaml"]["blob"]]
    assert b"id: acme" in zlib.decompress(base64.b64decode(tenant_yaml["data"]))
    assert tables["config_versions"][0]["bundle_id"] == bundle["id"]


def age(db: Session, bundle_id: str, days: int) -> None:
    db.execute(
        update(ConfigBundle)
        .where(ConfigBundle.id == bundle_id)
        .values(created_at=datetime.now(UTC) - timedelta(days=days))
    )
    db.commit()


def test_garbage_collection_keeps_what_versions_use(db: Session) -> None:
    live = publish.publish_bundle(db, "devleaps", fixture_bundle(), upload("u1")).version
    # A preview nobody published: shares every file but one with the live version.
    preview = fixture_bundle({"standards/draft.md": "# Draft\n"})
    config_store.save(db, "devleaps", preview, "me")
    db.commit()
    blobs_before = count(db, ConfigBlob)

    fresh = config_store.collect_garbage(db, "devleaps")
    db.commit()
    assert (fresh.bundles, fresh.blobs) == (0, 0)  # still within the grace period

    age(db, preview.id, 2)
    age(db, cast(str, live.bundle_id), 2)
    collected = config_store.collect_garbage(db, "devleaps")
    db.commit()
    assert collected.json() == {"bundles": 1, "blobs": 1, "bytes": len(b"# Draft\n")}
    assert count(db, ConfigBundle) == 1 and count(db, ConfigBlob) == blobs_before - 1
    assert config_store.load(db, "devleaps", cast(str, live.bundle_id)) == fixture_bundle()


def test_garbage_collection_by_the_operator(
    client: TestClient, two_tenants: dict[str, Any], db: Session, tmp_path: Path
) -> None:
    orphan = fixture_bundle({"standards/orphan.md": "# Orphan\n"}, path=acme_config(tmp_path / "gc"))
    config_store.save(db, "acme", orphan, "me")
    db.commit()
    age(db, orphan.id, 3)
    devleaps_blobs = count(db, ConfigBlob, "devleaps")

    assert client.post("/v1/operator/tenants/acme/config-store/gc", headers=ACME_OWNER).status_code == 403
    response = client.post("/v1/operator/tenants/acme/config-store/gc", headers=OPERATOR)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["collected"] == {"bundles": 1, "blobs": 1, "bytes": len(b"# Orphan\n")}
    assert body["store"]["bundles"] == 1 and body["store"]["stored_bytes"] > 0
    assert count(db, ConfigBlob, "devleaps") == devleaps_blobs  # the other tenant is untouched
    [entry] = audit_rows(db, "acme", "config.gc")
    assert entry.details["bundles"] == 1 and entry.details["by_operator"] is True
    assert len(audit_rows(db, "devleaps", "config.gc")) == 1
    assert client.post("/v1/operator/tenants/nope/config-store/gc", headers=OPERATOR).status_code == 404


def test_deleting_a_tenant_deletes_its_store(
    client: TestClient, two_tenants: dict[str, Any], db: Session
) -> None:
    assert count(db, ConfigBlob, "acme") and count(db, ConfigBundle, "acme")
    client.post("/v1/operator/tenants/acme/suspend", headers=OPERATOR)
    deleted = client.delete("/v1/operator/tenants/acme", params={"confirm": "acme"}, headers=OPERATOR)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"]["config_blobs"] > 0
    assert count(db, ConfigBlob, "acme") == 0 and count(db, ConfigBundle, "acme") == 0
    assert count(db, ConfigBlob, "devleaps") > 0
