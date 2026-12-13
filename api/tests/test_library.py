"""The starter library's store, publishing and read API (TEMPA-117)."""

import io
import shutil
import tarfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

from tempa_api.db.models import LibraryBlob, LibraryPack, LibraryPackVersion, Tenant
from tempa_api.db.rls import bind_tenant
from tempa_api.services import config_store, library
from tests.auth_helpers import ACME_ENTRA_TENANT, entra_token
from tests.test_lifecycle import (
    ACME_DEV,
    ACME_OWNER,
    HOME_OWNER,
    OPERATOR,
    OPERATOR_EMAIL,
    audit_rows,
)
from tests.test_lifecycle import world as world  # noqa: F401 (the two-tenant fixture, through `tenants`)
from tests.test_mcp_server import call as mcp_call
from tests.test_pack_validator import PACK_FIXTURE

ACME_DEV_TOKEN = entra_token("dev@acme.example", ["grp-platform"], tenant=ACME_ENTRA_TENANT)
FIRST_ENTRY = "  - version: 1.1.0\n    date: 2026-11-01\n    changes:\n      - Add the Sentry MCP template\n"


def pack_copy(tmp_path: Path, version: str = "1.1.0", name: str = "pack") -> Path:
    """The fixture pack at `version`: 1.0.0 (its first release), 1.1.0 (the fixture) or a newer one."""
    root = tmp_path / f"{name}-{version}"
    shutil.copytree(PACK_FIXTURE, root)
    manifest = root / "pack.yaml"
    body = manifest.read_text()
    if version == "1.0.0":
        body = body.replace("version: 1.1.0\n", "version: 1.0.0\n", 1).replace(FIRST_ENTRY, "")
    elif version != "1.1.0":
        entry = f"  - version: {version}\n    changes: [Newer]\n"
        body = body.replace("version: 1.1.0\nchangelog:\n", f"version: {version}\nchangelog:\n{entry}", 1)
    manifest.write_text(body)
    return root


def tar_gz(root: Path, top: str | None = "python-basics") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        archive.add(root, arcname=top or ".")
    return buffer.getvalue()


def zipped(root: Path, top: str = "") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                archive.write(path, f"{top}{path.relative_to(root).as_posix()}")
        archive.writestr("__MACOSX/._pack.yaml", b"resource fork")
    return buffer.getvalue()


@pytest.fixture
def tenants(world: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    """devleaps (the home tenant) and acme with owners and developers, and the operator configured."""
    return world


def upload(client: TestClient, data: bytes, headers: dict[str, str] = OPERATOR, **params: Any) -> Any:
    return client.post(
        "/v1/operator/library/packs",
        content=data,
        params=params,
        headers=headers | {"Content-Type": "application/gzip"},
    )


def seed(db: Session, root: Path, visibility: str | None = None) -> library.Published:
    published = library.publish(
        db,
        config_store.bundle_from_dir(root),
        actor="seed@example.com",
        audit_tenant="devleaps",
        running_version="0.1.0",
        visibility=visibility,
    )
    db.commit()
    return published


# --- publishing ---------------------------------------------------------------------------------------------


def test_an_operator_publishes_a_pack(
    client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path
) -> None:
    response = upload(client, tar_gz(PACK_FIXTURE))
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["pack"], body["version"], body["publisher"]) == ("python-basics", "1.1.0", "tempa")
    assert body["created"] is True and body["visibility"] == "public" and body["installable"] is True
    assert body["published_by"] == OPERATOR_EMAIL
    assert body["file_count"] == 9 and body["contents"]["mcp"] == ["sentry"]
    assert [e["version"] for e in body["changelog"]] == ["1.1.0", "1.0.0"]
    assert body["changes"] == ["Add the Sentry MCP template"]
    assert body["bundle_id"] == config_store.bundle_from_dir(PACK_FIXTURE).id  # same id as a config bundle
    [entry] = audit_rows(db, "devleaps", "library.publish")
    assert entry.actor == OPERATOR_EMAIL and entry.target == "python-basics@1.1.0"
    assert entry.details["bundle"] == body["bundle_id"] and entry.details["visibility"] == "public"

    # The same files again: nothing changes. Other files under the same version: refused, immutable.
    again = upload(client, tar_gz(PACK_FIXTURE))
    assert again.status_code == 200 and again.json()["created"] is False
    changed = pack_copy(tmp_path)
    (changed / "README.md").write_text("changed")
    conflict = upload(client, tar_gz(changed))
    assert conflict.status_code == 409 and "immutable" in conflict.text
    assert len(audit_rows(db, "devleaps", "library.publish")) == 1

    newer = upload(client, zipped(pack_copy(tmp_path, "1.2.0"), top="python-basics/"))
    assert newer.status_code == 201, newer.text
    # Blobs are stored once per pack: the new version brought one new file content (its pack.yaml).
    assert db.scalar(select(func.count()).select_from(LibraryBlob)) == 10
    assert db.scalar(select(func.count()).select_from(LibraryPackVersion)) == 2


def test_only_operators_publish(client: TestClient, tenants: dict[str, Any]) -> None:
    for headers in (HOME_OWNER, ACME_OWNER, ACME_DEV):
        assert upload(client, tar_gz(PACK_FIXTURE), headers).status_code == 403
        assert client.get("/v1/operator/library/packs", headers=headers).status_code == 403
        yank = client.post(
            "/v1/operator/library/packs/python-basics/versions/1.1.0/yank",
            json={"reason": "x"},
            headers=headers,
        )
        assert yank.status_code == 403
        patch = client.patch(
            "/v1/operator/library/packs/python-basics", json={"visibility": "private"}, headers=headers
        )
        assert patch.status_code == 403
    assert client.post("/v1/operator/library/packs", content=tar_gz(PACK_FIXTURE)).status_code == 401


def test_an_invalid_pack_is_refused_with_its_issues(
    client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path
) -> None:
    root = pack_copy(tmp_path)
    (root / "policies/python_uv/uv.rego").write_text("package other\n")
    response = upload(client, tar_gz(root))
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["message"].startswith("the pack is not valid")
    assert {"file": "policies/python_uv/uv.rego", "line": 1, "level": "error"}.items() <= detail["issues"][
        0
    ].items()
    assert db.scalar(select(func.count()).select_from(LibraryPack)) == 0
    assert audit_rows(db, "devleaps", "library.publish") == []


@pytest.mark.parametrize(
    ("change", "params", "message"),
    [
        (("publisher: tempa", "publisher: acme"), {}, "the installation publishes as 'tempa'"),
        (("tempa: 0.1.0", "tempa: 99.0.0"), {}, "requires Tempa 99.0.0"),
        (("A test pack", "A Devleaps pack"), {"forbid": ["devleaps"]}, "mentions 'devleaps'"),
        (None, {"visibility": "partner_clients"}, "visibility"),
    ],
)
def test_publishing_rules(
    client: TestClient,
    tenants: dict[str, Any],
    tmp_path: Path,
    change: tuple[str, str] | None,
    params: dict[str, Any],
    message: str,
) -> None:
    root = pack_copy(tmp_path)
    if change is not None:
        target = root / ("README.md" if "test pack" in change[0] else "pack.yaml")
        target.write_text(target.read_text().replace(*change))
    response = upload(client, tar_gz(root), **params)
    assert response.status_code == 422 and message in response.text, response.text


def test_archives_are_read_safely(
    client: TestClient, tenants: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A symlink, a path outside the archive, and something that is no archive at all.
    link = tmp_path / "link"
    shutil.copytree(PACK_FIXTURE, link)
    (link / "standards" / "secret.md").symlink_to("/etc/passwd")
    assert "not a regular file" in upload(client, tar_gz(link)).text
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("../escape.md")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"x"))
    escape = upload(client, buffer.getvalue())
    assert escape.status_code == 422 and "not a valid path" in escape.text
    assert "zip or tar.gz" in upload(client, b"plain text").text
    # Too large: refused while the body is read.
    monkeypatch.setattr(library, "MAX_ARCHIVE_BYTES", 100)
    assert upload(client, tar_gz(PACK_FIXTURE)).status_code == 413


def test_archive_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(library, "MAX_FILES", 3)
    with pytest.raises(library.Invalid, match="more than 3 files"):
        library.bundle_from_archive(tar_gz(PACK_FIXTURE))
    monkeypatch.setattr(library, "MAX_FILES", 5000)
    monkeypatch.setattr(library, "MAX_FILE_BYTES", 50)
    with pytest.raises(library.Invalid, match="larger than"):
        library.bundle_from_archive(zipped(PACK_FIXTURE))


def test_an_archive_without_a_top_folder(tmp_path: Path) -> None:
    bundle = library.bundle_from_archive(tar_gz(PACK_FIXTURE, top=None))
    assert bundle.id == config_store.bundle_from_dir(PACK_FIXTURE).id
    assert library.bundle_from_archive(zipped(PACK_FIXTURE)).id == bundle.id  # __MACOSX left out


# --- reading ------------------------------------------------------------------------------------------------


def test_every_tenant_user_reads_public_packs(
    client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path
) -> None:
    seed(db, pack_copy(tmp_path, "1.0.0"))
    seed(db, PACK_FIXTURE)
    for headers in (ACME_DEV, HOME_OWNER):
        [pack] = client.get("/v1/library/packs", headers=headers).json()["packs"]
        assert (pack["id"], pack["publisher"], pack["latest"]) == ("python-basics", "tempa", "1.1.0")
        assert [v["version"] for v in pack["versions"]] == ["1.1.0", "1.0.0"]
        assert "published_by" not in pack["versions"][0]  # an operator's address is nobody else's business
    detail = client.get("/v1/library/packs/python-basics", headers=ACME_DEV).json()
    assert detail["latest_version"]["version"] == "1.1.0"
    assert detail["latest_version"]["defaults"]["settings"]["policies"]["mode"] == "locked"
    old = client.get("/v1/library/packs/python-basics/versions/1.0.0", headers=ACME_DEV).json()
    assert [e["version"] for e in old["changelog"]] == ["1.0.0"] and old["requires"] == {"tempa": "0.1.0"}

    files = client.get("/v1/library/packs/python-basics/versions/latest/files", headers=ACME_DEV).json()
    assert files["version"] == "1.1.0"
    paths = [f["path"] for f in files["files"]]
    assert (
        "pack.yaml" in paths
        and "skills/tdd-workflow/SKILL.md" in paths
        and "content" not in files["files"][0]
    )
    sentry = client.get(
        "/v1/library/packs/python-basics/versions/1.1.0/files/mcp/sentry.yaml", headers=ACME_DEV
    )
    assert sentry.status_code == 200 and sentry.headers["content-type"].startswith("text/plain")
    assert sentry.text == (PACK_FIXTURE / "mcp/sentry.yaml").read_text()
    assert sentry.headers["etag"].startswith('"sha256:')

    for path in (
        "/v1/library/packs/nope",
        "/v1/library/packs/python-basics/versions/9.9.9",
        "/v1/library/packs/python-basics/versions/1.1.0/files/nope.md",
    ):
        assert client.get(path, headers=ACME_DEV).status_code == 404, path
    assert client.get("/v1/library/packs").status_code == 401


def test_a_private_installation_pack_is_for_operators_only(
    client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path
) -> None:
    upload(client, tar_gz(PACK_FIXTURE), visibility="private")
    for headers in (ACME_DEV, HOME_OWNER, OPERATOR):  # the operator's own tenant view is a tenant's view
        assert client.get("/v1/library/packs", headers=headers).json()["packs"] == []
        assert client.get("/v1/library/packs/python-basics", headers=headers).status_code == 404
    [listed] = client.get("/v1/operator/library/packs", headers=OPERATOR).json()["packs"]
    assert listed["visibility"] == "private" and listed["versions"][0]["published_by"] == OPERATOR_EMAIL

    made_public = client.patch(
        "/v1/operator/library/packs/python-basics", json={"visibility": "public"}, headers=OPERATOR
    )
    assert made_public.json() == {"id": "python-basics", "visibility": "public"}
    assert len(client.get("/v1/library/packs", headers=ACME_DEV).json()["packs"]) == 1
    [entry] = audit_rows(db, "devleaps", "library.visibility")
    assert entry.details == {"pack": "python-basics", "from": "private", "to": "public"}


def test_yanking(client: TestClient, tenants: dict[str, Any], db: Session, tmp_path: Path) -> None:
    seed(db, pack_copy(tmp_path, "1.0.0"))
    seed(db, PACK_FIXTURE)
    path = "/v1/operator/library/packs/python-basics/versions/1.1.0/yank"
    yanked = client.post(path, json={"reason": "breaks uv lock"}, headers=OPERATOR)
    assert yanked.status_code == 200, yanked.text
    assert yanked.json()["installable"] is False and yanked.json()["yanked"]["by"] == OPERATOR_EMAIL
    assert client.post(path, json={"reason": "again"}, headers=OPERATOR).status_code == 409
    nope = "/v1/operator/library/packs/python-basics/versions/7.0.0/yank"
    assert client.post(nope, json={"reason": "x"}, headers=OPERATOR).status_code == 404

    pack = client.get("/v1/library/packs/python-basics", headers=ACME_DEV).json()
    assert pack["latest"] == "1.0.0" and pack["latest_version"]["version"] == "1.0.0"
    [newest, _] = pack["versions"]
    assert newest["installable"] is False and newest["yanked"]["reason"] == "breaks uv lock"
    assert "by" not in newest["yanked"]
    # Still readable for whoever has it.
    still = client.get("/v1/library/packs/python-basics/versions/1.1.0/files/pack.yaml", headers=ACME_DEV)
    assert still.status_code == 200
    latest = client.get("/v1/library/packs/python-basics/versions/latest", headers=ACME_DEV).json()
    assert latest["version"] == "1.0.0"
    [entry] = audit_rows(db, "devleaps", "library.yank")
    assert entry.target == "python-basics@1.1.0" and entry.details["reason"] == "breaks uv lock"


# --- the database keeps versions immutable and packs visible to the right tenants --------------------------


@pytest.fixture
def plain(owner_engine: Engine, db: Session) -> Iterator[Session]:
    with Session(owner_engine, expire_on_commit=False) as session:
        yield session
        session.rollback()


def test_versions_and_blobs_are_immutable(db: Session, tenants: dict[str, Any], tmp_path: Path) -> None:
    seed(db, PACK_FIXTURE)
    for statement in (
        update(LibraryPackVersion).values(bundle_id="sha256:other"),
        update(LibraryPackVersion).values(changelog=[]),
        update(LibraryBlob).values(size=1),
    ):
        with pytest.raises(DBAPIError, match="immutable"):
            db.execute(statement)
        db.rollback()
    # A yank is the one change, and only once; a yank that also changes something else is refused.
    db.execute(update(LibraryPackVersion).values(yanked_at=func.now(), yanked_by="me", yank_reason="r"))
    db.commit()
    with pytest.raises(DBAPIError, match="immutable"):
        db.execute(update(LibraryPackVersion).values(yank_reason="other"))
    db.rollback()


def test_only_the_system_context_deletes(
    plain: Session, db: Session, tenants: dict[str, Any], tmp_path: Path
) -> None:
    seed(db, PACK_FIXTURE)
    bind_tenant(plain, "acme")
    assert plain.execute(delete(LibraryPackVersion)).rowcount == 0  # type: ignore[attr-defined]
    assert plain.execute(delete(LibraryPack)).rowcount == 0  # type: ignore[attr-defined]
    plain.rollback()
    assert db.scalar(select(func.count()).select_from(LibraryPackVersion)) == 1


def partner_packs(db: Session, tmp_path: Path) -> None:
    """acme publishes (as a partner, TEMPA-169's model) a private pack and one for its clients."""
    for pack_id, visibility in (("acme-internal", "private"), ("acme-for-clients", "partner_clients")):
        db.add(
            LibraryPack(
                id=pack_id,
                publisher="acme",
                name=pack_id,
                description="",
                visibility=visibility,
                created_by="x",
            )
        )
        db.flush()
        bundle = config_store.bundle_from_files({"pack.yaml": f"id: {pack_id}\n"})
        library._save_blobs(db, pack_id, bundle)
        db.add(
            LibraryPackVersion(
                pack_id=pack_id,
                version="1.0.0",
                bundle_id=bundle.id,
                manifest=bundle.manifest,
                file_count=1,
                total_size=bundle.total_size,
                pack={"id": pack_id},
                changelog=[],
                published_by="x",
            )
        )
    db.commit()


def visible(session: Session) -> dict[str, int]:
    return {
        "packs": session.scalar(select(func.count()).select_from(LibraryPack)) or 0,
        "versions": session.scalar(select(func.count()).select_from(LibraryPackVersion)) or 0,
        "blobs": session.scalar(select(func.count()).select_from(LibraryBlob)) or 0,
    }


def test_a_partner_private_pack_is_invisible_to_other_tenants(
    owner_engine: Engine, db: Session, tenants: dict[str, Any], tmp_path: Path, client: TestClient
) -> None:
    seed(db, PACK_FIXTURE)
    partner_packs(db, tmp_path)
    with Session(owner_engine) as session:
        bind_tenant(session, "devleaps")
        assert set(session.scalars(select(LibraryPack.id))) == {"python-basics"}
        assert visible(session) == {"packs": 1, "versions": 1, "blobs": 9}
        assert session.get(LibraryPack, "acme-internal") is None  # a guessed id stays unknown
    with Session(owner_engine) as session:
        bind_tenant(session, "acme")  # the publisher sees its own packs
        assert set(session.scalars(select(LibraryPack.id))) == {
            "python-basics",
            "acme-internal",
            "acme-for-clients",
        }
        assert visible(session) == {"packs": 3, "versions": 3, "blobs": 11}
    with Session(owner_engine) as session:
        assert visible(session) == {"packs": 0, "versions": 0, "blobs": 0}  # no tenant: fail closed
    assert client.get("/v1/library/packs/acme-internal", headers=HOME_OWNER).status_code == 404


def test_partner_clients_see_their_partners_packs(
    owner_engine: Engine, db: Session, tenants: dict[str, Any], tmp_path: Path
) -> None:
    """A client sees its partner's `partner_clients` packs through its own `tenants.partner_id` (TEMPA-168),
    never the partner's private ones; another partner's client and a standard tenant see neither."""
    partner = db.get(Tenant, "acme")
    assert partner is not None
    partner.kind = "partner"
    db.add_all(
        [
            Tenant(id="globex", name="Globex", partner_id="acme"),
            Tenant(id="initech", name="Initech", kind="partner"),
            Tenant(id="hooli", name="Hooli", partner_id="initech"),
        ]
    )
    db.commit()
    partner_packs(db, tmp_path)
    with Session(owner_engine) as session:
        bind_tenant(session, "globex")
        assert set(session.scalars(select(LibraryPack.id))) == {"acme-for-clients"}
        assert visible(session) == {"packs": 1, "versions": 1, "blobs": 1}
        assert session.get(LibraryPack, "acme-internal") is None
    for other in ("hooli", "devleaps"):  # another partner's client; a standard tenant
        with Session(owner_engine) as session:
            bind_tenant(session, other)
            assert visible(session) == {"packs": 0, "versions": 0, "blobs": 0}, other
    # Detached from its partner, the client no longer sees the partner's packs.
    globex = db.get(Tenant, "globex")
    assert globex is not None
    globex.partner_id = None
    db.commit()
    with Session(owner_engine) as session:
        bind_tenant(session, "globex")
        assert visible(session)["packs"] == 0


@pytest.mark.parametrize(
    ("publisher", "visibility"),
    [("acme", "public"), ("devleaps", "private"), (None, "private")],
    ids=["public", "other-publisher", "installation"],
)
def test_a_tenant_writes_only_its_own_non_public_packs(
    plain: Session, tenants: dict[str, Any], publisher: str | None, visibility: str
) -> None:
    bind_tenant(plain, "acme")
    plain.add(
        LibraryPack(
            id="x", publisher=publisher, name="x", description="", visibility=visibility, created_by="x"
        )
    )
    with pytest.raises(ProgrammingError, match="row-level security"):
        plain.flush()


def test_a_tenant_cannot_change_installation_packs(
    plain: Session, db: Session, tenants: dict[str, Any]
) -> None:
    seed(db, PACK_FIXTURE)
    bind_tenant(plain, "acme")
    assert plain.execute(update(LibraryPack).values(name="hijacked")).rowcount == 0  # type: ignore[attr-defined]
    plain.add(LibraryBlob(pack_id="python-basics", hash="sha256:x", size=1, compression="zlib", data=b"x"))
    with pytest.raises(ProgrammingError, match="row-level security"):
        plain.flush()


def test_a_deleted_partner_takes_its_packs(db: Session, tenants: dict[str, Any], tmp_path: Path) -> None:
    partner_packs(db, tmp_path)
    db.execute(delete(LibraryPack).where(LibraryPack.publisher == "acme"))  # what deleting acme cascades
    db.commit()
    assert visible(db) == {"packs": 0, "versions": 0, "blobs": 0}


# --- MCP ----------------------------------------------------------------------------------------------------


def test_mcp_tools(client: TestClient, tenants: dict[str, Any], db: Session) -> None:
    seed(db, PACK_FIXTURE)
    ok, packs = mcp_call(client, ACME_DEV_TOKEN, "list_library_packs")
    assert ok and [p["id"] for p in packs["packs"]] == ["python-basics"]
    ok, pack = mcp_call(client, ACME_DEV_TOKEN, "get_library_pack", pack="python-basics")
    assert ok and pack["latest_version"]["version"] == "1.1.0"
    ok, version = mcp_call(client, ACME_DEV_TOKEN, "get_library_pack", pack="python-basics", version="1.1.0")
    assert ok and "skills/tdd-workflow/SKILL.md" in [f["path"] for f in version["files"]]
    ok, file = mcp_call(
        client, ACME_DEV_TOKEN, "read_library_file", pack="python-basics", version="latest", path="pack.yaml"
    )
    assert ok and file["content"].startswith("id: python-basics")
    ok, message = mcp_call(client, ACME_DEV_TOKEN, "get_library_pack", pack="nope")
    assert not ok and "404" in message
    ok, message = mcp_call(
        client, ACME_DEV_TOKEN, "yank_library_version", pack="python-basics", version="1.1.0", reason="x"
    )
    assert not ok and "403" in message
    operator = entra_token(OPERATOR_EMAIL, [])
    ok, yanked = mcp_call(
        client, operator, "yank_library_version", pack="python-basics", version="1.1.0", reason="broken"
    )
    assert ok and yanked["installable"] is False
    [entry] = audit_rows(db, "devleaps", "library.yank")
    assert entry.channel == "mcp"
