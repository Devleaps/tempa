"""Config packages (TEMPA-082): safe extraction of .zip and .tar.gz in memory, an upload becomes a draft
(validated, diffed against live, previewed, published as an `upload` version), git-mode refusal, permissions,
audit, rate limit and the MCP tool."""

import base64
import io
import os
import stat
import tarfile
import zipfile
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api import mcp_server
from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigDraft, ConfigVersion, Tenant
from tempa_api.services import archive, config_store
from tempa_api.services.archive import ArchiveError
from tests.auth_helpers import entra_token
from tests.conftest import CONFIG_FIXTURE
from tests.test_drafts import (
    AUDITOR,
    DEV,
    LEAD,
    NL_ADMIN,
    OWNER,
    OWNER_TOKEN,
    TEAM,
    TEAM_YAML,
    managed,
)
from tests.test_mcp_server import call

Files = Mapping[str, bytes | str]


def _bytes(data: bytes | str) -> bytes:
    return data.encode() if isinstance(data, str) else data


def config_files(prefix: str = "") -> dict[str, bytes]:
    """The test config repo (the live version of the `published` fixture), optionally under a folder."""
    return {prefix + f.path: f.data for f in config_store.bundle_from_dir(CONFIG_FIXTURE).files}


def zip_of(
    files: Files,
    *,
    compression: int = zipfile.ZIP_DEFLATED,
    modes: Mapping[str, int] | None = None,
) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as zf:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = compression
            mode = (modes or {}).get(name)
            if mode is not None:
                info.create_system = 3
                info.external_attr = mode << 16
            zf.writestr(info, _bytes(data))
    return buffer.getvalue()


def tgz_of(files: Files, *, modes: Mapping[str, int] | None = None, fmt: int = tarfile.PAX_FORMAT) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", format=fmt) as tf:
        for name, data in files.items():
            content = _bytes(data)
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = (modes or {}).get(name, 0o644)
            tf.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def tgz_with(*members: tarfile.TarInfo, fmt: int = tarfile.GNU_FORMAT) -> bytes:
    """A tar.gz with hand-made entries (links, devices, odd names); regular ones get a body of `x`s."""
    buffer = io.BytesIO()
    with tarfile.open(
        fileobj=buffer, mode="w:gz", format=fmt, encoding="utf-8", errors="surrogateescape"
    ) as tf:
        for member in members:
            tf.addfile(member, io.BytesIO(b"x" * member.size) if member.isreg() else None)
    return buffer.getvalue()


def member(name: str, kind: bytes = tarfile.REGTYPE, size: int = 1, **extra: Any) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.size = size if kind == tarfile.REGTYPE else 0
    for key, value in extra.items():
        setattr(info, key, value)
    return info


# --- extraction (pure) --------------------------------------------------------------------------------------


def test_a_zip_becomes_the_same_bundle_as_the_folder() -> None:
    live = config_store.bundle_from_dir(CONFIG_FIXTURE)
    extracted = archive.extract(zip_of(config_files()))
    assert extracted.format == "zip" and extracted.bundle.id == live.id
    assert extracted.stripped is None and extracted.skipped == 0
    assert extracted.sha256.startswith("sha256:") and extracted.size > 0


def test_a_tar_gz_with_a_top_folder_is_stripped_and_keeps_the_executable_bit() -> None:
    files = config_files("tempa-config/") | {"tempa-config/scripts/check.sh": "#!/bin/sh\n"}
    data = tgz_of(files, modes={"tempa-config/scripts/check.sh": 0o755})
    extracted = archive.extract(data)
    assert extracted.format == "tar.gz" and extracted.stripped == "tempa-config"
    assert extracted.bundle.file("tenant.yaml") is not None
    script = extracted.bundle.file("scripts/check.sh")
    assert script is not None and script.mode == config_store.EXECUTABLE
    tenant = extracted.bundle.file("tenant.yaml")
    assert tenant is not None and tenant.mode == config_store.REGULAR


def test_only_one_top_folder_is_stripped_and_dot_slash_names_are_fine() -> None:
    nested = archive.extract(zip_of({"a/b/tenant.yaml": "x", "a/b/nodes/n.yaml": "y"}))
    assert nested.stripped == "a" and {f.path for f in nested.bundle.files} == {
        "b/tenant.yaml",
        "b/nodes/n.yaml",
    }
    # `tar czf x.tar.gz .` names entries ./tenant.yaml; the ./ folder itself is no entry of the tree.
    dotted = archive.extract(
        tgz_with(member("./", tarfile.DIRTYPE), member("./tenant.yaml"), member("./x.md"))
    )
    assert dotted.stripped is None and {f.path for f in dotted.bundle.files} == {"tenant.yaml", "x.md"}


def test_macos_metadata_and_git_folders_are_left_out() -> None:
    files = config_files("config/") | {
        "__MACOSX/config/._tenant.yaml": b"\x00\x05\x16\x07",
        "config/.DS_Store": b"\x00\x00\x00\x01Bud1",
        "config/.git/HEAD": b"ref: refs/heads/main\n",
        "config/standards/.DS_Store": b"\x00",
    }
    extracted = archive.extract(zip_of(files))
    assert extracted.stripped == "config" and extracted.skipped == 4
    assert extracted.bundle.id == config_store.bundle_from_dir(CONFIG_FIXTURE).id


def _non_utf8_zip() -> bytes:
    """A zip whose entry name is Latin-1 (`café.md`) without the UTF-8 flag, as old tools write it."""
    data = zip_of({"caf?.md": "x", "tenant.yaml": "y"})
    return data.replace(b"caf?.md", b"caf\xe9.md")


def _corrupt_zip() -> bytes:
    data = zip_of({"tenant.yaml": "id: devleaps\n" * 4}, compression=zipfile.ZIP_STORED)
    return data.replace(b"id: devleaps\n" * 4, b"id: devleapX\n" + b"id: devleaps\n" * 3)


def _encrypted_zip() -> bytes:
    """A zip whose entry says it is encrypted (bit 0 of the flags, in the local and the central header)."""
    data = bytearray(zip_of({"tenant.yaml": "x"}, compression=zipfile.ZIP_STORED))
    local = data.index(b"PK\x03\x04") + 6
    central = data.index(b"PK\x01\x02") + 8
    for offset in (local, central):
        data[offset] |= 0x1
    return bytes(data)


def _duplicate_zip() -> bytes:
    with pytest.warns(UserWarning, match="Duplicate name"):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("tenant.yaml", "a")
            zf.writestr("tenant.yaml", "b")
    return buffer.getvalue()


ZEROS = b"\0" * (1024 * 1024)
RANDOM = os.urandom(config_store.MAX_FILE_BYTES + 1)

REFUSED: dict[str, tuple[Callable[[], bytes], str]] = {
    # Traversal and absolute paths.
    "zip parent": (lambda: zip_of({"../evil.md": "x"}), "'..'"),
    "zip nested parent": (lambda: zip_of({"a/../../evil.md": "x"}), "'..'"),
    "zip absolute": (lambda: zip_of({"/etc/passwd": "x"}), "absolute"),
    "zip drive": (lambda: zip_of({"C:evil.md": "x"}), "absolute"),
    "tar parent": (lambda: tgz_of({"../evil.md": "x"}), "'..'"),
    "tar absolute": (lambda: tgz_of({"/etc/passwd": "x"}), "absolute"),
    # Links and devices.
    "zip symlink": (
        lambda: zip_of({"link": "/etc/passwd"}, modes={"link": stat.S_IFLNK | 0o777}),
        "symbolic link",
    ),
    "zip device": (lambda: zip_of({"dev": ""}, modes={"dev": stat.S_IFCHR | 0o600}), "device"),
    "tar symlink": (lambda: tgz_with(member("link", tarfile.SYMTYPE, linkname="/etc/passwd")), "a link"),
    "tar hardlink": (lambda: tgz_with(member("a"), member("b", tarfile.LNKTYPE, linkname="a")), "a link"),
    "tar device": (lambda: tgz_with(member("dev", tarfile.CHRTYPE, devmajor=1, devminor=3)), "device"),
    "tar fifo": (lambda: tgz_with(member("fifo", tarfile.FIFOTYPE)), "device"),
    # Bombs and caps.
    "zip bomb": (lambda: zip_of({"tenant.yaml": ZEROS}), "zip bomb"),
    "tar bomb": (lambda: tgz_of({f"z{i}": ZEROS * 2 for i in range(5)}), "gzip bomb"),
    "too large a file": (
        lambda: zip_of({"big.bin": RANDOM}, compression=zipfile.ZIP_STORED),
        "larger than 2",
    ),
    "too large a tar file": (lambda: tgz_of({"big.bin": RANDOM}), "larger than 2"),
    "too many files": (
        lambda: zip_of({f"f{i}.md": "" for i in range(config_store.MAX_FILES + 1)}),
        f"more than {config_store.MAX_FILES} files",
    ),
    "too many entries": (
        lambda: zip_of({f"d{i}/": "" for i in range(archive.MAX_ENTRIES + 1)}),
        f"more than {archive.MAX_ENTRIES} entries",
    ),
    # Duplicates, names, and archives that are not one.
    "zip duplicate": (_duplicate_zip, "twice in the archive"),
    "tar duplicate": (
        lambda: tgz_with(member("tenant.yaml"), member("./tenant.yaml")),
        "twice in the archive",
    ),
    "zip non-UTF-8 name": (_non_utf8_zip, "not UTF-8"),
    "tar non-UTF-8 name": (lambda: tgz_with(member("caf\udce9.md")), "not UTF-8"),
    "zip encrypted": (_encrypted_zip, "encrypted"),
    "zip damaged": (_corrupt_zip, "damaged"),
    "zip cut short": (lambda: zip_of({"tenant.yaml": "x"})[:-30], "not a readable zip"),
    "tar.gz cut short": (lambda: tgz_of({"tenant.yaml": "x" * 5000})[:40], ".tar.gz"),
    "not an archive": (lambda: b"id: devleaps\n", "not a .zip or .tar.gz"),
    "empty": (lambda: zip_of({}), "no files"),
    "only metadata": (lambda: zip_of({"__MACOSX/._x": "x", ".DS_Store": "x"}), "no files"),
    "file and folder": (lambda: zip_of({"a": "x", "a/b": "y"}), "both a file and a folder"),
}


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_unsafe_archives_are_refused(case: str) -> None:
    build, message = REFUSED[case]
    with pytest.raises(ArchiveError, match=None) as caught:
        archive.extract(build())
    assert message in str(caught.value), str(caught.value)


def test_the_total_uncompressed_size_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archive, "MAX_BUNDLE_BYTES", 3 * 1024 * 1024)
    files = {"a.bin": os.urandom(2 * 1024 * 1024), "b.bin": os.urandom(2 * 1024 * 1024)}
    for data in (zip_of(files, compression=zipfile.ZIP_STORED), tgz_of(files)):
        with pytest.raises(ArchiveError, match="larger than 3 MiB uncompressed"):
            archive.extract(data)


def test_the_archive_itself_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archive, "MAX_ARCHIVE_BYTES", 1024 * 1024)
    with pytest.raises(ArchiveError, match="larger than 1 MiB"):
        archive.extract(zip_of({"tenant.yaml": os.urandom(1536 * 1024)}, compression=zipfile.ZIP_STORED))


def test_ordinary_text_is_not_mistaken_for_a_bomb() -> None:
    """A large, repetitive but real-looking tree stays under the ratio caps."""
    line = "- {id: grp-platform, role: developer, default: true}\n"
    files = {f"nodes/team-{i}/node.yaml": f"kind: team\nid: team-{i}\n" + line * 2000 for i in range(20)}
    for data in (zip_of(files), tgz_of(files)):
        assert len(archive.extract(data).bundle.files) == 20


def test_filenames_are_cleaned() -> None:
    from tempa_api.routes.uploads import clean_filename

    assert clean_filename("C:\\Users\\me\\config.zip", "zip") == "config.zip"
    assert clean_filename("../../etc/x.tar.gz", "tar.gz") == "x.tar.gz"
    assert clean_filename("bad\nname\x00.zip", "zip") == "badname.zip"
    assert clean_filename(None, "tar.gz") == "upload.tar.gz"
    assert clean_filename("", "zip") == "upload.zip"


# --- the API ------------------------------------------------------------------------------------------------


def upload(
    client: TestClient,
    data: bytes,
    *,
    headers: dict[str, str] = OWNER,
    content_type: str = "application/zip",
    **query: str,
) -> Any:
    return client.post(
        "/v1/config/uploads", content=data, params=query, headers=headers | {"Content-Type": content_type}
    )


def changed_tree(prefix: str = "") -> dict[str, bytes]:
    """The live tree with team-platform's policy bundle and the review command removed, and a new standard:
    one file added, one removed, one changed."""
    files = config_files(prefix)
    files[prefix + TEAM] = TEAM_YAML.replace("  commands: { mode: open, add: [review] }\n", "").encode()
    files[prefix + "standards/nextjs.md"] = b"# Next.js\n"
    del files[prefix + "commands/review.md"]
    return files


def test_an_upload_becomes_a_draft_with_the_diff_against_live_and_publishes_as_an_upload(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    managed(client)
    files = changed_tree()
    data = zip_of(files)
    response = upload(client, data, filename="config.zip")
    assert response.status_code == 201, response.text
    draft = response.json()
    did = draft["id"]
    assert draft["status"] == "open" and draft["valid"] is True and draft["revision"] == 1
    assert draft["title"] == "Upload config.zip"
    assert draft["base"]["id"] == str(published.id) and draft["base_is_live"] is True
    assert draft["origin"] == {
        "source": "upload",
        "filename": "config.zip",
        "sha256": archive.archive_hash(data),
        "size": len(data),
        "format": "zip",
        "stripped": None,
        "skipped": 0,
    }
    assert draft["publish"] == {"allowed": True, "action": None, "reason": None}
    assert {f["path"] for f in draft["files"]} == set(files)

    diff = client.get(f"/v1/config/drafts/{did}/diff", headers=OWNER).json()
    assert diff["summary"] == {"added": 1, "removed": 1, "changed": 1}
    statuses = {f["path"]: f["status"] for f in diff["files"]}
    assert statuses == {"standards/nextjs.md": "added", "commands/review.md": "removed", TEAM: "changed"}
    semantic = diff["semantic"]
    assert semantic["assets"]["standard"]["added"] == ["nextjs"]
    assert semantic["assets"]["command"]["removed"] == ["review"]
    [platform] = [n for n in semantic["nodes"]["changed"] if n["node"] == "team-platform"]
    assert platform["settings"]["changed"] == ["policies"]

    preview = client.post(f"/v1/config/drafts/{did}/preview", json={"node": "team-platform"}, headers=OWNER)
    assert preview.status_code == 200 and preview.json()["changed"] is True

    done = client.post(f"/v1/config/drafts/{did}/publish", json={"revision": 1}, headers=OWNER)
    assert done.status_code == 200, done.text
    assert done.json()["version"]["source"] == "upload" and done.json()["version"]["ref"] == did
    version = db.scalar(select(ConfigVersion).where(ConfigVersion.source == "upload"))
    assert version is not None and version.status == "live" and version.source_ref == did
    assert version.bundle_id == draft["bundle_id"] and version.created_by == "owner@example.com"
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None and tenant.live_config_version_id == version.id

    entries = {r.action: r for r in db.scalars(select(AuditLog).order_by(AuditLog.id))}
    uploaded = entries["config.upload"]
    assert (uploaded.actor, uploaded.target, uploaded.channel) == ("owner@example.com", did, "api")
    assert uploaded.details["sha256"] == archive.archive_hash(data)
    assert uploaded.details["filename"] == "config.zip" and uploaded.details["base"] == "fixture1"
    assert uploaded.details["files"] == len(files) and uploaded.details["valid"] is True
    assert "config.draft_create" not in entries
    publish = entries["config.publish"]
    assert publish.details["source"] == "upload" and publish.details["draft"] == did
    assert publish.details["upload"]["sha256"] == archive.archive_hash(data)


def test_a_tar_gz_in_a_folder_of_the_live_tree_changes_nothing(
    client: TestClient, published: ConfigVersion
) -> None:
    response = upload(
        client, tgz_of(config_files("tempa-config-main/")), content_type="application/gzip", title="Same"
    )
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["title"] == "Same" and draft["origin"]["stripped"] == "tempa-config-main"
    assert draft["origin"]["format"] == "tar.gz" and draft["origin"]["filename"] == "upload.tar.gz"
    assert draft["bundle_id"] == published.bundle_id  # the same tree, stored once
    diff = client.get(f"/v1/config/drafts/{draft['id']}/diff", headers=OWNER).json()
    assert diff["files"] == [] and diff["semantic"]["nodes"]["changed"] == []


def test_a_multipart_form_works_too(client: TestClient, published: ConfigVersion) -> None:
    response = client.post(
        "/v1/config/uploads",
        files={"file": ("my config.zip", zip_of(changed_tree()), "application/zip")},
        data={"title": "From the form"},
        headers=OWNER,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["title"] == "From the form" and body["origin"]["filename"] == "my config.zip"
    missing = client.post(
        "/v1/config/uploads", files={"other": ("x.zip", b"PK", "application/zip")}, headers=OWNER
    )
    assert missing.status_code == 422 and "`file`" in missing.json()["detail"]


def test_an_invalid_tree_is_a_draft_with_issues(client: TestClient, published: ConfigVersion) -> None:
    files = config_files()
    files[TEAM] = b"kind: team\nid: team-platform\nsettings: { nonsense_setting: 1 }\n"
    draft = upload(client, zip_of(files)).json()
    assert draft["valid"] is False and draft["errors"] >= 1
    assert any(i["file"] == TEAM for i in draft["issues"])
    assert draft["publish"]["action"] in ("fix", "pull_request")


def test_refused_packages_make_no_draft(client: TestClient, published: ConfigVersion, db: Session) -> None:
    for case in ("zip parent", "tar symlink", "zip bomb", "zip duplicate", "not an archive"):
        build, message = REFUSED[case]
        refused = upload(client, build(), content_type="application/octet-stream")
        assert refused.status_code == 422, case
        assert (
            refused.json()["detail"].startswith("the package was refused: ")
            and message in (refused.json()["detail"])
        )
    assert db.scalar(select(func.count()).select_from(ConfigDraft)) == 0
    assert (
        db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "config.upload")) == 0
    )


def test_the_request_size_is_capped_before_it_is_buffered(
    client: TestClient, published: ConfigVersion, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive, "MAX_ARCHIVE_BYTES", 1024)
    data = zip_of({"tenant.yaml": os.urandom(4096)}, compression=zipfile.ZIP_STORED)
    declared = upload(client, data)
    assert declared.status_code == 413
    # Without a Content-Length (chunked), the stream is cut off once it passes the limit.

    def chunks() -> Iterator[bytes]:
        for start in range(0, len(data), 512):
            yield data[start : start + 512]

    streamed = client.post(
        "/v1/config/uploads", content=chunks(), headers=OWNER | {"Content-Type": "application/zip"}
    )
    assert streamed.status_code == 413
    assert upload(client, b"{}", content_type="application/json").status_code == 415


def test_git_mode_uploads_to_preview_but_refuses_the_publish(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    draft = upload(client, zip_of(changed_tree())).json()
    assert draft["mode"] == "git" and draft["publish"]["action"] == "pull_request"
    preview = client.post(
        f"/v1/config/drafts/{draft['id']}/preview", json={"node": "team-platform"}, headers=OWNER
    )
    assert preview.status_code == 200 and preview.json()["changed"] is True
    refused = client.post(f"/v1/config/drafts/{draft['id']}/publish", json={}, headers=OWNER)
    assert refused.status_code == 409 and refused.json()["action"] == "pull_request"
    assert (
        db.scalar(select(func.count()).select_from(ConfigVersion).where(ConfigVersion.source == "upload"))
        == 0
    )


def test_only_editors_upload(client: TestClient, published: ConfigVersion) -> None:
    data = zip_of(changed_tree())
    for who in (LEAD, NL_ADMIN, AUDITOR, DEV):
        assert upload(client, data, headers=who).status_code == 403
    assert client.post("/v1/config/uploads", content=data).status_code == 401


def test_uploads_are_rate_limited_per_tenant(
    client: TestClient, published: ConfigVersion, settings: Settings
) -> None:
    settings.limit_config_upload_per_minute = 2
    data = zip_of(changed_tree())
    # Refused for the role before it counts: readers do not use up the platform owners' uploads.
    assert [upload(client, data, headers=LEAD).status_code for _ in range(3)] == [403, 403, 403]
    refused = [upload(client, data) for _ in range(3)]
    assert [r.status_code for r in refused] == [201, 201, 429]
    assert "config_upload" in refused[2].json()["detail"] and refused[2].headers["Retry-After"]
    settings.limit_config_upload_per_minute = 0  # off
    assert upload(client, data).status_code == 201


def test_upload_through_mcp(
    client: TestClient, published: ConfigVersion, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    managed(client)
    data = tgz_of(changed_tree("cfg/"))
    ok, draft = call(
        client,
        OWNER_TOKEN,
        "upload_config",
        archive_base64=base64.b64encode(data).decode(),
        filename="cfg.tar.gz",
    )
    assert ok, draft
    assert draft["origin"]["filename"] == "cfg.tar.gz" and draft["origin"]["stripped"] == "cfg"
    ok, diff = call(client, OWNER_TOKEN, "diff_draft", draft_id=draft["id"])
    assert ok and diff["summary"] == {"added": 1, "removed": 1, "changed": 1}
    ok, done = call(client, OWNER_TOKEN, "publish_draft", draft_id=draft["id"])
    assert ok and done["version"]["source"] == "upload"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "config.upload"))
    assert entry is not None and entry.channel == "mcp"

    ok, text = call(client, OWNER_TOKEN, "upload_config", archive_base64="not base64!")
    assert not ok and "not base64" in text
    ok, text = call(client, OWNER_TOKEN, "upload_config", archive_base64=base64.b64encode(b"nope").decode())
    assert not ok and "422" in text and "not a .zip or .tar.gz" in text
    lead = entra_token("lead@example.com", ["grp-platform-leads"])
    ok, text = call(client, lead, "upload_config", archive_base64=base64.b64encode(data).decode())
    assert not ok and "403" in text
    monkeypatch.setattr(mcp_server, "MAX_MCP_UPLOAD_BASE64", 8)
    ok, text = call(client, OWNER_TOKEN, "upload_config", archive_base64=base64.b64encode(data).decode())
    assert not ok and "larger than 10 MiB" in text
