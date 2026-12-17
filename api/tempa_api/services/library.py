"""The starter library's store (TEMPA-117): versioned, immutable packs that the installation, or a partner for
its clients (TEMPA-169), publishes for tenants.

A pack version is a file tree like a config bundle (TEMPA-078: content-addressed, same caps, same bundle id),
kept in global tables (`library_packs`, `library_blobs`, `library_pack_versions`, migration 0023) instead of a
tenant's config store, because many tenants read it. Who sees what is row-level security on those tables:
every tenant reads public packs, a partner's clients its `partner_clients` packs, a publisher its own. So the
read side here runs on the request's session, bound to the caller's tenant, without any filter of its own.

Publishing an installation pack and yanking a version are the operators' (`routes/library.py`) and run in a
reviewed system context (the call sites are listed in `tests/test_rls.py`). A partner publishes, yanks and
changes the visibility of its own packs (TEMPA-169) in its own session, bound to the partner tenant: the
library tables' policies let a tenant write only packs whose publisher it is, and never a public one, so no
system context is needed and none is used.
"""

import io
import re
import stat
import tarfile
import tempfile
import zipfile
import zlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, undefer

from tempa_api import audit
from tempa_api.db.models import LibraryBlob, LibraryPack, LibraryPackVersion
from tempa_api.db.rls import system_context
from tempa_api.services.config_store import (
    EXECUTABLE,
    MAX_BUNDLE_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    REGULAR,
    Bundle,
    BundleError,
    BundleFile,
    FileEntry,
    blob_hash,
    check_path,
    materialise,
)
from tempa_config.issues import Issue
from tempa_config.loader import split_frontmatter
from tempa_config.model import PACK_KINDS
from tempa_config.pack import (
    INSTALLATION_PUBLISHER,
    SEMVER,
    PackFile,
    PackModel,
    load_and_validate_pack,
    semver_key,
)
from tempa_config.yaml_lines import YamlError, safe_load

MAX_ARCHIVE_BYTES = MAX_BUNDLE_BYTES
"""An uploaded archive, compressed; its files are held to the config store's caps as they are read."""
SKIPPED = re.compile(r"(^|/)(__MACOSX/|\.DS_Store$|\._)")
"""What macOS puts in a zip of a folder: never part of the pack."""


class LibraryError(Exception):
    """A refused library action; `status` is the HTTP status the API answers with."""

    status = 400

    def __init__(self, message: str, issues: Sequence[Issue] = ()) -> None:
        super().__init__(message)
        self.issues = list(issues)


class NotFound(LibraryError):
    status = 404


class Conflict(LibraryError):
    status = 409


class Invalid(LibraryError):
    status = 422


# --- archives -----------------------------------------------------------------------------------------------


@dataclass
class _Budget:
    files: int = 0
    bytes: int = 0

    def take(self, path: str, size: int) -> None:
        if size > MAX_FILE_BYTES:
            raise Invalid(f"{path}: larger than {MAX_FILE_BYTES // 1024 // 1024} MiB")
        self.files += 1
        self.bytes += size
        if self.files > MAX_FILES:
            raise Invalid(f"the archive has more than {MAX_FILES} files")
        if self.bytes > MAX_BUNDLE_BYTES:
            mib = MAX_BUNDLE_BYTES // 1024 // 1024
            raise Invalid(f"the archive's files are larger than {mib} MiB in all")


def _tar_files(data: bytes) -> Iterator[BundleFile]:
    budget = _Budget()
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r|*") as archive:
            for member in archive:
                name = member.name.removeprefix("./")
                if member.isdir() or not name or SKIPPED.search(name):
                    continue
                if not member.isreg():
                    raise Invalid(f"{name}: not a regular file (links and devices are not part of a pack)")
                budget.take(name, member.size)
                handle = archive.extractfile(member)
                content = handle.read() if handle is not None else b""
                yield BundleFile(name, content, EXECUTABLE if member.mode & 0o111 else REGULAR)
    except tarfile.TarError as exc:
        raise Invalid(f"not a readable tar.gz archive: {exc}") from exc


def _zip_files(data: bytes) -> Iterator[BundleFile]:
    budget = _Budget()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                name = info.filename
                if info.is_dir() or SKIPPED.search(name):
                    continue
                kind = stat.S_IFMT(info.external_attr >> 16)
                if kind not in (0, stat.S_IFREG):
                    raise Invalid(f"{name}: not a regular file (links and devices are not part of a pack)")
                if info.flag_bits & 0x1:
                    raise Invalid(f"{name}: encrypted")
                budget.take(name, info.file_size)
                with archive.open(info) as handle:
                    content = handle.read(MAX_FILE_BYTES + 1)
                if len(content) != info.file_size:
                    raise Invalid(f"{name}: its size does not match the archive's directory")
                mode = EXECUTABLE if (info.external_attr >> 16) & 0o111 else REGULAR
                yield BundleFile(name, content, mode)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError) as exc:
        raise Invalid(f"not a readable zip archive: {exc}") from exc


def bundle_from_archive(data: bytes) -> Bundle:
    """The files of an uploaded zip or tar.gz as a bundle. A single top folder (`python-basics/pack.yaml`)
    is taken as the pack's root. Links, devices and paths outside the archive are refused; the config store's
    caps apply while it is read."""
    if len(data) > MAX_ARCHIVE_BYTES:
        raise Invalid(f"the archive is larger than {MAX_ARCHIVE_BYTES // 1024 // 1024} MiB")
    if data[:4] == b"PK\x03\x04":
        files = list(_zip_files(data))
    elif data[:2] == b"\x1f\x8b":
        files = list(_tar_files(data))
    else:
        raise Invalid("upload a pack as a zip or tar.gz archive")
    for item in files:
        try:
            check_path(item.path)
        except BundleError as exc:
            raise Invalid(str(exc)) from exc
    tops = {PurePosixPath(f.path).parts[0] for f in files}
    if len(tops) == 1 and all("/" in f.path for f in files):
        top = tops.pop() + "/"
        files = [BundleFile(f.path.removeprefix(top), f.data, f.mode) for f in files]
    try:
        return Bundle.of(files)
    except BundleError as exc:
        raise Invalid(str(exc)) from exc


def validate_bundle(bundle: Bundle, forbidden: Sequence[str] = ()) -> PackModel:
    """Validate a pack's files with `tempa_config.pack` (written to a scratch folder); Invalid with the
    issues when it has errors."""
    with tempfile.TemporaryDirectory(prefix="tempa-pack-") as tmp:
        root = Path(tmp)
        materialise(bundle, root)
        pack, issues = load_and_validate_pack(root, forbidden)
    if pack is None:
        errors = [i for i in issues if i.level == "error"]
        raise Invalid(f"the pack is not valid: {errors[0] if errors else 'unknown error'}", issues)
    return pack


# --- publishing (operators, system context) -----------------------------------------------------------------


@dataclass(frozen=True)
class Published:
    pack: LibraryPack
    version: LibraryPackVersion
    created: bool
    """False when this very version (the same files) was published already: nothing changed."""


def _older_than(required: str, running: str) -> bool:
    """Whether `running` (this tempa-api) is older than `required`; a dev build's version never is."""
    if not re.match(SEMVER, running):
        return False
    return semver_key(running) < semver_key(required)


INSTALLATION_VISIBILITIES = ("public", "private")
PARTNER_VISIBILITIES = ("partner_clients", "private")
"""A partner's pack is for its clients or for itself; never public (the library tables' policies refuse it
too)."""


def _checked_manifest(
    bundle: Bundle, forbidden: Sequence[str], publisher: str, running_version: str, hint: str
) -> PackFile:
    """Validate the pack and check that `pack.yaml` names `publisher` and that this Tempa is new enough."""
    manifest = validate_bundle(bundle, forbidden).manifest
    if manifest.publisher != publisher:
        raise Invalid(f"pack.yaml says publisher '{manifest.publisher}'; {hint}")
    required = manifest.requires.tempa
    if required is not None and _older_than(required, running_version):
        raise Invalid(f"the pack requires Tempa {required}; this installation runs {running_version}")
    return manifest


def _store(
    session: Session,
    manifest: PackFile,
    bundle: Bundle,
    *,
    publisher: str | None,
    visibility: str | None,
    default_visibility: str,
    actor: str,
) -> Published:
    """Store a validated pack version for good (in the caller's context: the operators' system context, or a
    partner's own session). A pack id is the publisher's once taken; the same version with the same files is a
    no-op, with other files a conflict."""
    row = session.get(LibraryPack, manifest.id)
    if row is not None and row.publisher != publisher:
        raise Conflict(f"pack id '{manifest.id}' belongs to another publisher")
    existing = session.get(LibraryPackVersion, (manifest.id, manifest.version))
    if existing is not None:
        if existing.bundle_id != bundle.id:
            raise Conflict(
                f"{manifest.id} {manifest.version} is published already with other files; versions are "
                "immutable: publish a new version"
            )
        assert row is not None
        return Published(row, existing, created=False)
    now = datetime.now(UTC)
    if row is None:
        row = LibraryPack(
            id=manifest.id,
            publisher=publisher,
            name=manifest.name,
            description=manifest.description,
            visibility=visibility or default_visibility,
            created_by=actor,
            updated_at=now,
        )
        try:
            # A pack id that another publisher holds, invisible to a partner's session, is a unique violation.
            with session.begin_nested():
                session.add(row)
                session.flush()
        except IntegrityError:
            raise Conflict(
                f"pack id '{manifest.id}' belongs to another publisher: choose another id"
            ) from None
    else:
        row.name, row.description = manifest.name, manifest.description
        if visibility is not None:
            row.visibility = visibility
        row.updated_at = now
        session.flush()
    _save_blobs(session, manifest.id, bundle)
    version = LibraryPackVersion(
        pack_id=manifest.id,
        version=manifest.version,
        bundle_id=bundle.id,
        manifest=bundle.manifest,
        file_count=len(bundle.files),
        total_size=bundle.total_size,
        pack=manifest.model_dump(mode="json"),
        changelog=[e.model_dump(mode="json") for e in manifest.changelog],
        requires_tempa=manifest.requires.tempa,
        published_at=now,
        published_by=actor,
    )
    session.add(version)
    session.flush()
    return Published(row, version, created=True)


def _audit_publish(session: Session, published: Published, bundle: Bundle, actor: str, tenant: str) -> None:
    pack, version = published.pack, published.version
    audit.record(
        session,
        tenant_id=tenant,
        actor=actor,
        action=audit.Action.LIBRARY_PUBLISH,
        target=f"{pack.id}@{version.version}",
        details={
            "pack": pack.id,
            "version": version.version,
            "bundle": bundle.id,
            "files": len(bundle.files),
            "visibility": pack.visibility,
            "publisher": publisher_of(pack),
        },
    )


def publish(
    session: Session,
    bundle: Bundle,
    *,
    actor: str,
    audit_tenant: str,
    running_version: str,
    visibility: str | None = None,
    forbidden: Sequence[str] = (),
) -> Published:
    """Publish an installation pack version (an operator's upload): validate, then store it for good, in the
    caller's transaction (commit it). Audited `library.publish` in `audit_tenant` (the operator's own)."""
    if visibility is not None and visibility not in INSTALLATION_VISIBILITIES:
        raise Invalid("an installation pack is public or private (partner_clients is for a partner's packs)")
    manifest = _checked_manifest(
        bundle,
        forbidden,
        INSTALLATION_PUBLISHER,
        running_version,
        f"the installation publishes as '{INSTALLATION_PUBLISHER}' (a partner publishes its own packs "
        "through /v1/partner/library)",
    )
    with system_context(session, "operator: publish a library pack"):
        published = _store(
            session,
            manifest,
            bundle,
            publisher=None,
            visibility=visibility,
            default_visibility="public",
            actor=actor,
        )
    if published.created:
        _audit_publish(session, published, bundle, actor, audit_tenant)
    return published


def publish_partner(
    session: Session,
    bundle: Bundle,
    *,
    partner_id: str,
    actor: str,
    running_version: str,
    visibility: str | None = None,
    forbidden: Sequence[str] = (),
) -> Published:
    """Publish a partner's pack version (TEMPA-169): `pack.yaml` names the partner tenant as publisher, the
    pack is `partner_clients` (new packs) or `private`, never public. `session` is the partner's own, bound
    to the partner tenant: row-level security lets it write its own packs only. Audited `library.publish` in
    the partner tenant; commit it."""
    if visibility is not None and visibility not in PARTNER_VISIBILITIES:
        raise Invalid("a partner's pack is partner_clients (for its clients) or private, never public")
    manifest = _checked_manifest(
        bundle,
        forbidden,
        partner_id,
        running_version,
        f"your tenant's packs name it: publisher: '{partner_id}'",
    )
    published = _store(
        session,
        manifest,
        bundle,
        publisher=partner_id,
        visibility=visibility,
        default_visibility="partner_clients",
        actor=actor,
    )
    if published.created:
        _audit_publish(session, published, bundle, actor, partner_id)
    return published


def _save_blobs(session: Session, pack_id: str, bundle: Bundle) -> None:
    by_hash = {f.blob: f.data for f in bundle.files}
    have = set(
        session.scalars(
            select(LibraryBlob.hash).where(LibraryBlob.pack_id == pack_id, LibraryBlob.hash.in_(by_hash))
        )
    )
    missing = [
        {"pack_id": pack_id, "hash": h, "size": len(d), "compression": "zlib", "data": zlib.compress(d, 6)}
        for h, d in sorted(by_hash.items())
        if h not in have
    ]
    if missing:
        session.execute(insert(LibraryBlob).values(missing).on_conflict_do_nothing())


def _yank(
    session: Session, pack_id: str, version: str, *, publisher: str | None, actor: str, reason: str
) -> LibraryPackVersion:
    row = session.get(LibraryPackVersion, (pack_id, version))
    pack = session.get(LibraryPack, pack_id)
    if row is None or pack is None or pack.publisher != publisher:
        whose = "installation" if publisher is None else "your"
        raise NotFound(f"no {whose} pack version {pack_id} {version}")
    if row.yanked_at is not None:
        raise Conflict(f"{pack_id} {version} was yanked already")
    row.yanked_at, row.yanked_by, row.yank_reason = datetime.now(UTC), actor, reason
    session.flush()
    return row


def _audit_yank(session: Session, tenant: str, actor: str, pack_id: str, version: str, reason: str) -> None:
    audit.record(
        session,
        tenant_id=tenant,
        actor=actor,
        action=audit.Action.LIBRARY_YANK,
        target=f"{pack_id}@{version}",
        details={"pack": pack_id, "version": version, "reason": reason},
    )


def yank(
    session: Session, pack_id: str, version: str, *, actor: str, reason: str, audit_tenant: str
) -> LibraryPackVersion:
    """Mark a published installation pack version not installable (it stays readable, for those who have it).
    Once; audited `library.yank`."""
    with system_context(session, "operator: yank a library pack version"):
        row = _yank(session, pack_id, version, publisher=None, actor=actor, reason=reason)
    _audit_yank(session, audit_tenant, actor, pack_id, version, reason)
    return row


def yank_partner(
    session: Session, partner_id: str, pack_id: str, version: str, *, actor: str, reason: str
) -> LibraryPackVersion:
    """A partner yanks a version of its own pack (TEMPA-169), in its own session. Once; audited
    `library.yank` in the partner tenant."""
    row = _yank(session, pack_id, version, publisher=partner_id, actor=actor, reason=reason)
    _audit_yank(session, partner_id, actor, pack_id, version, reason)
    return row


def _set_visibility(session: Session, pack_id: str, visibility: str, publisher: str | None) -> str:
    pack = session.get(LibraryPack, pack_id)
    if pack is None or pack.publisher != publisher:
        raise NotFound(f"no {'installation' if publisher is None else 'such'} pack {pack_id}")
    before = pack.visibility
    pack.visibility, pack.updated_at = visibility, datetime.now(UTC)
    session.flush()
    return before


def _audit_visibility(
    session: Session, tenant: str, actor: str, pack_id: str, before: str, visibility: str
) -> None:
    audit.record(
        session,
        tenant_id=tenant,
        actor=actor,
        action=audit.Action.LIBRARY_VISIBILITY,
        target=pack_id,
        details={"pack": pack_id, "from": before, "to": visibility},
    )


def set_visibility(
    session: Session, pack_id: str, visibility: str, *, actor: str, audit_tenant: str
) -> LibraryPack:
    """Change an installation pack's visibility (public or private); audited `library.visibility`."""
    if visibility not in INSTALLATION_VISIBILITIES:
        raise Invalid("an installation pack is public or private")
    with system_context(session, "operator: change a library pack's visibility"):
        before = _set_visibility(session, pack_id, visibility, None)
        pack = session.get(LibraryPack, pack_id)
    _audit_visibility(session, audit_tenant, actor, pack_id, before, visibility)
    assert pack is not None
    return pack


def set_partner_visibility(
    session: Session, partner_id: str, pack_id: str, visibility: str, *, actor: str
) -> LibraryPack:
    """A partner's own pack for its clients (`partner_clients`) or for itself (`private`), never public;
    audited `library.visibility` in the partner tenant. Clients that subscribe to a pack made private keep
    what they have, get no updates and see a warning."""
    if visibility not in PARTNER_VISIBILITIES:
        raise Invalid("a partner's pack is partner_clients or private, never public")
    before = _set_visibility(session, pack_id, visibility, partner_id)
    _audit_visibility(session, partner_id, actor, pack_id, before, visibility)
    pack = session.get(LibraryPack, pack_id)
    assert pack is not None
    return pack


def partner_packs(session: Session, partner_id: str) -> list[tuple[LibraryPack, list[LibraryPackVersion]]]:
    """The partner's own packs with their versions (in the partner's session)."""
    query = select(LibraryPack).where(LibraryPack.publisher == partner_id).order_by(LibraryPack.id)
    return _with_versions(session, session.scalars(query).all())


def all_packs(session: Session) -> list[tuple[LibraryPack, list[LibraryPackVersion]]]:
    """Every pack on the installation with its versions, private ones and partners' included: the operators'
    view."""
    with system_context(session, "operator: library packs"):
        return _with_versions(session, session.scalars(select(LibraryPack).order_by(LibraryPack.id)).all())


# --- reading (the caller's tenant, row-level security) ------------------------------------------------------


def _with_versions(
    session: Session, packs: Sequence[LibraryPack]
) -> list[tuple[LibraryPack, list[LibraryPackVersion]]]:
    ids = [p.id for p in packs]
    versions: dict[str, list[LibraryPackVersion]] = {i: [] for i in ids}
    for v in session.scalars(select(LibraryPackVersion).where(LibraryPackVersion.pack_id.in_(ids))):
        versions[v.pack_id].append(v)
    return [(p, sorted(versions[p.id], key=lambda v: semver_key(v.version), reverse=True)) for p in packs]


def visible_packs(session: Session) -> list[tuple[LibraryPack, list[LibraryPackVersion]]]:
    """The packs the session's tenant may see, with their versions newest first."""
    return _with_versions(session, session.scalars(select(LibraryPack).order_by(LibraryPack.id)).all())


def get_pack(session: Session, pack_id: str) -> tuple[LibraryPack, list[LibraryPackVersion]]:
    pack = session.get(LibraryPack, pack_id)
    if pack is None:
        raise NotFound(f"no library pack {pack_id}")
    return _with_versions(session, [pack])[0]


def get_version(session: Session, pack_id: str, version: str) -> tuple[LibraryPack, LibraryPackVersion]:
    """A pack's version; `latest` is its newest installable one."""
    pack, versions = get_pack(session, pack_id)
    if version == "latest":
        found = next((v for v in versions if v.yanked_at is None), None)
    else:
        found = next((v for v in versions if v.version == version), None)
    if found is None:
        raise NotFound(f"no version {version} of library pack {pack_id}")
    return pack, found


def files_of(session: Session, version: LibraryPackVersion) -> list[FileEntry]:
    """A version's files with blob hash, mode and size, sorted by path; never the bytes."""
    hashes = {entry["blob"] for entry in version.manifest.values()}
    rows = session.execute(
        select(LibraryBlob.hash, LibraryBlob.size).where(
            LibraryBlob.pack_id == version.pack_id, LibraryBlob.hash.in_(hashes)
        )
    )
    sizes = {digest: size for digest, size in rows}
    return [
        FileEntry(path, entry["blob"], entry["mode"], sizes.get(entry["blob"], 0))
        for path, entry in sorted(version.manifest.items())
    ]


def read_file(session: Session, version: LibraryPackVersion, path: str) -> tuple[FileEntry, bytes] | None:
    entry = version.manifest.get(path)
    if entry is None:
        return None
    blob = session.scalar(
        select(LibraryBlob)
        .options(undefer(LibraryBlob.data))
        .where(LibraryBlob.pack_id == version.pack_id, LibraryBlob.hash == entry["blob"])
    )
    if blob is None:
        raise ValueError(f"library pack {version.pack_id} {version.version} names a missing blob")
    data = zlib.decompress(blob.data)
    if blob_hash(data) != blob.hash:
        raise ValueError(f"library blob {blob.hash} does not match its content")
    return FileEntry(path, blob.hash, entry["mode"], blob.size), data


def read_texts(session: Session, version: LibraryPackVersion, paths: Sequence[str]) -> dict[str, str]:
    """Several files of a version as UTF-8 text, in one query; a file that is not text is left out."""
    wanted = {p: version.manifest[p]["blob"] for p in paths if p in version.manifest}
    blobs = session.scalars(
        select(LibraryBlob)
        .options(undefer(LibraryBlob.data))
        .where(LibraryBlob.pack_id == version.pack_id, LibraryBlob.hash.in_(set(wanted.values())))
    )
    data = {b.hash: zlib.decompress(b.data) for b in blobs}
    texts: dict[str, str] = {}
    for path, digest in wanted.items():
        raw = data.get(digest)
        if raw is None or blob_hash(raw) != digest:
            raise ValueError(f"library pack {version.pack_id} {version.version}: blob of {path} is wrong")
        try:
            texts[path] = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return texts


# --- a version's assets by kind (TEMPA-121: the library in tempa-web) --------------------------------------


def _main_file(kind: str, name: str, files: Sequence[str]) -> str | None:
    """The file that describes an asset: its Markdown, a skill's SKILL.md, a template's YAML, a bundle's first
    Rego file."""
    if kind in ("standards", "commands", "agents"):
        return f"{kind}/{name}.md"
    if kind == "skills":
        return f"skills/{name}/SKILL.md"
    if kind == "mcp":
        return f"mcp/{name}.yaml"
    return files[0] if files else None


def _asset_files(kind: str, name: str, paths: Sequence[str]) -> list[str]:
    if kind in ("skills", "policies"):
        prefix = f"{kind}/{name}/"
        return sorted(p for p in paths if p.startswith(prefix))
    single = _main_file(kind, name, ())
    return [single] if single is not None and single in paths else []


def _description(text: str | None) -> str | None:
    if text is None:
        return None
    try:
        meta, _ = split_frontmatter(text)
    except (YamlError, ValueError):
        return None
    value = meta.get("description")
    return str(value) if value else None


def _template(text: str | None) -> dict[str, Any]:
    """An MCP template's declarations for the subscribe form: URL, auth, tools, placeholders, credential."""
    try:
        loaded = safe_load(text or "") or {}
    except yaml.YAMLError:
        loaded = {}
    if not isinstance(loaded, dict):
        loaded = {}
    declared = loaded.get("placeholders") or {}
    placeholders = [
        {
            "name": str(key),
            "description": str((spec or {}).get("description", "")),
            "example": (spec or {}).get("example"),
            # Every declared placeholder is in the URL (the validator), so a filled template needs them all.
            "required": True,
        }
        for key, spec in declared.items()
    ]
    return {
        "description": loaded.get("description"),
        "url": loaded.get("url"),
        "auth": loaded.get("auth", "none"),
        "tools": loaded.get("tools"),
        "placeholders": placeholders,
        "credential": _credential(loaded.get("credential")),
    }


def _credential(declared: Any) -> dict[str, Any] | None:
    return {"description": declared.get("description")} if isinstance(declared, dict) else None


FORMATS = {"policies": "rego", "mcp": "yaml"}


def assets_of(
    contents: Mapping[str, Sequence[str]], paths: Sequence[str], texts: Mapping[str, str]
) -> dict[str, list[dict[str, Any]]]:
    """A version's assets by kind (pure): each with its description, the file that describes it, all its
    files and their format; an MCP template with what its subscriber fills in. `texts`: the describing
    files' content."""
    out: dict[str, list[dict[str, Any]]] = {}
    for kind in PACK_KINDS:
        out[kind] = []
        for name in contents.get(kind) or []:
            files = _asset_files(kind, name, paths)
            main = _main_file(kind, name, files)
            asset: dict[str, Any] = {
                "name": name,
                "description": None if kind in FORMATS else _description(texts.get(main or "")),
                "path": main,
                "files": files,
                "format": FORMATS.get(kind, "markdown"),
            }
            if kind == "mcp":
                asset |= _template(texts.get(main or ""))
            out[kind].append(asset)
    return out


def version_assets(session: Session, pack: LibraryPack, version: LibraryPackVersion) -> dict[str, Any]:
    """`GET /v1/library/packs/{id}/versions/{v}/assets`: the version's assets by kind, and the MCP templates
    its default settings use (adopting the defaults needs their values)."""
    contents = version.pack.get("contents") or {}
    paths = sorted(version.manifest)
    mains = [
        p
        for kind in PACK_KINDS
        if kind != "policies"
        for name in contents.get(kind) or []
        if (p := _main_file(kind, name, ())) is not None
    ]
    defaults = ((version.pack.get("defaults") or {}).get("settings")) or {}
    mcp_default = defaults.get("mcp") if isinstance(defaults.get("mcp"), dict) else {}
    return {
        "pack": pack.id,
        "version": version.version,
        "assets": assets_of(contents, paths, read_texts(session, version, mains)),
        "default_mcp": list((mcp_default or {}).get("add") or []),
    }


# --- JSON ---------------------------------------------------------------------------------------------------


def publisher_of(pack: LibraryPack) -> str:
    return pack.publisher or INSTALLATION_PUBLISHER


def _yank_json(v: LibraryPackVersion, operator: bool) -> dict[str, Any] | None:
    if v.yanked_at is None:
        return None
    body: dict[str, Any] = {"at": v.yanked_at.isoformat(), "reason": v.yank_reason}
    return body | ({"by": v.yanked_by} if operator else {})


def version_summary(v: LibraryPackVersion, *, operator: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {
        "version": v.version,
        "published_at": v.published_at.isoformat(),
        "installable": v.yanked_at is None,
        "yanked": _yank_json(v, operator),
        "requires": {"tempa": v.requires_tempa},
        "changes": next((e["changes"] for e in v.changelog if e.get("version") == v.version), []),
    }
    return body | ({"published_by": v.published_by} if operator else {})


def version_json(pack: LibraryPack, v: LibraryPackVersion, *, operator: bool = False) -> dict[str, Any]:
    """A version with its contents, default settings and full changelog. Who published or yanked it is for
    operators only (an operator's address is nobody else's business)."""
    manifest = v.pack
    return version_summary(v, operator=operator) | {
        "pack": pack.id,
        "name": manifest.get("name", pack.name),
        "description": manifest.get("description", ""),
        "publisher": publisher_of(pack),
        "bundle_id": v.bundle_id,
        "file_count": v.file_count,
        "total_size": v.total_size,
        "contents": manifest.get("contents", {}),
        "defaults": manifest.get("defaults"),
        "changelog": v.changelog,
    }


def from_partner(pack: LibraryPack, partner: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """`{id, name}` of the caller's partner when it published the pack (TEMPA-169: "from <partner>")."""
    if partner is None or pack.publisher is None or pack.publisher != partner.get("id"):
        return None
    return dict(partner)


def pack_json(
    pack: LibraryPack,
    versions: Sequence[LibraryPackVersion],
    *,
    operator: bool = False,
    partner: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """A pack with its versions. `partner`: the caller's partner (`{id, name}`), to label its packs."""
    latest = next((v for v in versions if v.yanked_at is None), None)
    return {
        "id": pack.id,
        "name": pack.name,
        "description": pack.description,
        "publisher": publisher_of(pack),
        "from_partner": from_partner(pack, partner),
        "visibility": pack.visibility,
        "latest": latest.version if latest else None,
        # What the newest installable version holds, by kind (the library's cards, TEMPA-121).
        "contents": (latest.pack.get("contents") or {}) if latest else {},
        "updated_at": pack.updated_at.isoformat(),
        "versions": [version_summary(v, operator=operator) for v in versions],
    }
