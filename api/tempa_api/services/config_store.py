"""The config store (TEMPA-078): every config tree a tenant ever published, content-addressed, independent of
where it came from.

A **bundle** is a config repo's file tree (`tenant.yaml`, `nodes/`, `standards/`, `skills/`, ...). It is
stored per tenant as **blobs** (each file's bytes once, by sha256, zlib-compressed: `config_blobs`) and a
**manifest** (path → blob hash and mode: `config_bundles`). The bundle id is the sha256 of the canonical
manifest, so the same tree has the same id whether a Git sync, an upload or a UI publish brought it in, and
storing it again stores nothing new. Blobs are never shared between tenants (no tenant can learn whether
another has a file).

Blobs live in Postgres `bytea` for now, which is why a bundle has caps (`MAX_FILE_BYTES`, `MAX_BUNDLE_BYTES`,
`MAX_FILES`); object storage is a later step behind the same functions. Listings never load blob bytes (the
column is deferred).

The pure part (`Bundle`, hashing, `bundle_from_dir`, `materialise`) has no I/O on the database; the rest works
on a session bound to the tenant (row-level security), except where the caller says otherwise.
"""

import hashlib
import json
import os
import stat
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, undefer

from tempa_api.db.models import ConfigBlob, ConfigBundle

MAX_FILE_BYTES = 2 * 1024 * 1024
"""A single file; config files are text, a large one is almost certainly a mistake."""
MAX_BUNDLE_BYTES = 32 * 1024 * 1024
"""All files of one bundle, uncompressed."""
MAX_FILES = 5000
MAX_PATH = 512
REGULAR, EXECUTABLE = "100644", "100755"
MODES = (REGULAR, EXECUTABLE)
"""Git's file modes; links and submodules are not part of a bundle."""
SKIPPED_DIRS = frozenset({".git"})
"""Folders a tree from disk never brings into a bundle."""

STORE_LOCK = 0x7E3A_C0F2
"""Postgres advisory lock key (with the tenant's hash): saves share it, garbage collection takes it alone, so
a collection never deletes a blob a save in flight is about to reference."""


class BundleError(ValueError):
    """A tree that cannot be a bundle: a bad path, a link, too many or too large files."""


def blob_hash(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def manifest_id(manifest: Mapping[str, Mapping[str, str]]) -> str:
    """The bundle id: sha256 of the manifest as canonical JSON (sorted keys, no whitespace, UTF-8)."""
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def check_path(path: str) -> str:
    """A bundle path: relative, posix, no `.`/`..`/empty segments, no backslash or NUL, at most `MAX_PATH`."""
    if not path or len(path) > MAX_PATH or "\\" in path or "\0" in path or path.startswith("/"):
        raise BundleError(f"not a valid path in a config bundle: {path[:80]!r}")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise BundleError(f"not a valid path in a config bundle: {path[:80]!r}")
    return path


@dataclass(frozen=True)
class BundleFile:
    path: str
    data: bytes
    mode: str = REGULAR

    @cached_property
    def blob(self) -> str:
        return blob_hash(self.data)


@dataclass(frozen=True)
class Bundle:
    """A config tree in memory: files sorted by path, checked against the caps."""

    files: tuple[BundleFile, ...] = field(default_factory=tuple)

    @classmethod
    def of(cls, files: Iterable[BundleFile]) -> "Bundle":
        by_path: dict[str, BundleFile] = {}
        total = 0
        for item in files:
            check_path(item.path)
            if item.mode not in MODES:
                raise BundleError(f"{item.path}: mode {item.mode} is not a regular file")
            if item.path in by_path:
                raise BundleError(f"{item.path}: twice in one bundle")
            if len(item.data) > MAX_FILE_BYTES:
                raise BundleError(f"{item.path}: larger than {MAX_FILE_BYTES // 1024 // 1024} MiB")
            total += len(item.data)
            by_path[item.path] = item
        if len(by_path) > MAX_FILES:
            raise BundleError(f"more than {MAX_FILES} files")
        if total > MAX_BUNDLE_BYTES:
            raise BundleError(f"larger than {MAX_BUNDLE_BYTES // 1024 // 1024} MiB in all")
        prefixes = {str(p) for path in by_path for p in PurePosixPath(path).parents if str(p) != "."}
        clash = sorted(prefixes & set(by_path))
        if clash:
            raise BundleError(f"{clash[0]}: both a file and a folder")
        return cls(tuple(by_path[p] for p in sorted(by_path)))

    @cached_property
    def manifest(self) -> dict[str, dict[str, str]]:
        return {f.path: {"blob": f.blob, "mode": f.mode} for f in self.files}

    @cached_property
    def id(self) -> str:
        return manifest_id(self.manifest)

    @property
    def total_size(self) -> int:
        return sum(len(f.data) for f in self.files)

    def file(self, path: str) -> BundleFile | None:
        return next((f for f in self.files if f.path == path), None)


def bundle_from_files(files: Mapping[str, bytes | str], executable: Iterable[str] = ()) -> Bundle:
    """A bundle from paths and contents (str is UTF-8), for uploads, drafts and tests."""
    run = set(executable)
    return Bundle.of(
        BundleFile(
            path, data.encode() if isinstance(data, str) else data, EXECUTABLE if path in run else REGULAR
        )
        for path, data in files.items()
    )


def bundle_from_dir(root: Path) -> Bundle:
    """The regular files under `root` as a bundle (`.git` skipped). A symlink is an error: a bundle has none,
    and following one could read outside the tree."""
    files: list[BundleFile] = []
    for directory, dirnames, filenames in os.walk(root):
        top = Path(directory) == root
        dirnames[:] = sorted(d for d in dirnames if not (top and d in SKIPPED_DIRS))
        for name in sorted([*dirnames, *filenames]):
            if top and name in SKIPPED_DIRS:
                continue  # a worktree's `.git` file
            path = Path(directory) / name
            rel = path.relative_to(root).as_posix()
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise BundleError(f"{rel}: a symbolic link; a config bundle has regular files only")
            if name in filenames and stat.S_ISREG(info.st_mode):
                mode = EXECUTABLE if info.st_mode & 0o111 else REGULAR
                files.append(BundleFile(rel, path.read_bytes(), mode))
    return Bundle.of(files)


def materialise(bundle: Bundle, dest: Path) -> None:
    """Write the bundle's files under `dest` (an empty directory), for the validator."""
    for item in bundle.files:
        target = dest / item.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(item.data)
        if item.mode == EXECUTABLE:
            target.chmod(0o755)


# --- the store ---------------------------------------------------------------------------------------------


def _lock(session: Session, tenant_id: str, *, exclusive: bool) -> None:
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    session.execute(
        text(f"SELECT {function}(:key, hashtext(:tenant))"), {"key": STORE_LOCK, "tenant": tenant_id}
    )


def save(session: Session, tenant_id: str, bundle: Bundle, created_by: str | None) -> ConfigBundle:
    """Store `bundle` in `tenant_id`'s store (in the caller's transaction): the blobs it does not have yet,
    then the manifest. Storing a bundle that is there already changes nothing."""
    _lock(session, tenant_id, exclusive=False)
    row = session.get(ConfigBundle, (tenant_id, bundle.id))
    if row is not None:
        return row
    by_hash = {f.blob: f.data for f in bundle.files}
    have = set(
        session.scalars(
            select(ConfigBlob.hash).where(ConfigBlob.tenant_id == tenant_id, ConfigBlob.hash.in_(by_hash))
        )
    )
    missing = [
        {
            "tenant_id": tenant_id,
            "hash": digest,
            "size": len(data),
            "compression": "zlib",
            "data": zlib.compress(data, 6),
        }
        for digest, data in sorted(by_hash.items())
        if digest not in have
    ]
    if missing:
        session.execute(insert(ConfigBlob).values(missing).on_conflict_do_nothing())
    session.execute(
        insert(ConfigBundle)
        .values(
            tenant_id=tenant_id,
            id=bundle.id,
            manifest=bundle.manifest,
            file_count=len(bundle.files),
            total_size=bundle.total_size,
            created_by=created_by,
        )
        .on_conflict_do_nothing()
    )
    stored = session.get(ConfigBundle, (tenant_id, bundle.id))
    assert stored is not None
    return stored


def _decompress(blob: ConfigBlob) -> bytes:
    data = zlib.decompress(blob.data)
    if blob_hash(data) != blob.hash:
        raise ValueError(f"config blob {blob.hash} does not match its content")
    return data


def load(session: Session, tenant_id: str, bundle_id: str) -> Bundle:
    """The whole tree of a stored bundle (KeyError when the tenant has no such bundle)."""
    row = session.get(ConfigBundle, (tenant_id, bundle_id))
    if row is None:
        raise KeyError(bundle_id)
    hashes = {entry["blob"] for entry in row.manifest.values()}
    blobs = {
        b.hash: _decompress(b)
        for b in session.scalars(
            select(ConfigBlob)
            .options(undefer(ConfigBlob.data))
            .where(ConfigBlob.tenant_id == tenant_id, ConfigBlob.hash.in_(hashes))
        )
    }
    return Bundle.of(
        BundleFile(path, blobs[entry["blob"]], entry["mode"]) for path, entry in row.manifest.items()
    )


@dataclass(frozen=True)
class FileEntry:
    path: str
    blob: str
    mode: str
    size: int

    def json(self) -> dict[str, Any]:
        return {"path": self.path, "blob": self.blob, "mode": self.mode, "size": self.size}


def files_of(session: Session, row: ConfigBundle) -> list[FileEntry]:
    """A bundle's paths with blob hash, mode and size, sorted by path; never the bytes."""
    rows = session.execute(
        select(ConfigBlob.hash, ConfigBlob.size).where(
            ConfigBlob.tenant_id == row.tenant_id,
            ConfigBlob.hash.in_({entry["blob"] for entry in row.manifest.values()}),
        )
    )
    sizes = {digest: size for digest, size in rows}
    return [
        FileEntry(path, entry["blob"], entry["mode"], sizes.get(entry["blob"], 0))
        for path, entry in sorted(row.manifest.items())
    ]


def read_file(session: Session, row: ConfigBundle, path: str) -> tuple[FileEntry, bytes] | None:
    """One file of a bundle, or None when the bundle has no such path."""
    entry = row.manifest.get(path)
    if entry is None:
        return None
    blob = session.scalar(
        select(ConfigBlob)
        .options(undefer(ConfigBlob.data))
        .where(ConfigBlob.tenant_id == row.tenant_id, ConfigBlob.hash == entry["blob"])
    )
    if blob is None:
        raise ValueError(f"config bundle {row.id} names a missing blob {entry['blob']}")
    return FileEntry(path, blob.hash, entry["mode"], blob.size), _decompress(blob)


# --- garbage collection ------------------------------------------------------------------------------------

DEFAULT_GRACE = timedelta(days=1)
"""How old a bundle no version uses must be before it is collected: room for a preview to be published."""


@dataclass(frozen=True)
class Collected:
    bundles: int
    blobs: int
    bytes: int
    """Raw bytes of the deleted blobs."""

    def json(self) -> dict[str, int]:
        return {"bundles": self.bundles, "blobs": self.blobs, "bytes": self.bytes}


def collect_garbage(session: Session, tenant_id: str, grace: timedelta = DEFAULT_GRACE) -> Collected:
    """Delete `tenant_id`'s bundles that no config version and no open draft (TEMPA-084) references and are
    older than `grace`, then every
    blob no remaining bundle references. Runs in the caller's transaction (commit it), excluding saves of the
    same tenant for its duration."""
    _lock(session, tenant_id, exclusive=True)
    cutoff = datetime.now(UTC) - grace
    bundles = session.execute(
        text(
            "DELETE FROM config_bundles b WHERE b.tenant_id = :tenant AND b.created_at < :cutoff "
            "AND NOT EXISTS (SELECT 1 FROM config_versions v "
            "WHERE v.tenant_id = b.tenant_id AND v.bundle_id = b.id) "
            "AND NOT EXISTS (SELECT 1 FROM config_drafts d "
            "WHERE d.tenant_id = b.tenant_id AND d.bundle_id = b.id AND d.status = 'open') RETURNING b.id"
        ),
        {"tenant": tenant_id, "cutoff": cutoff},
    ).all()
    blobs = session.execute(
        text(
            "DELETE FROM config_blobs o WHERE o.tenant_id = :tenant AND NOT EXISTS ("
            "SELECT 1 FROM config_bundles b, jsonb_each(b.manifest) f "
            "WHERE b.tenant_id = o.tenant_id AND f.value->>'blob' = o.hash) RETURNING o.size"
        ),
        {"tenant": tenant_id},
    ).all()
    session.flush()
    return Collected(len(bundles), len(blobs), sum(int(r.size) for r in blobs))


def usage(session: Session, tenant_id: str) -> dict[str, int]:
    """The tenant's store at a glance: bundles, blobs and their raw and stored bytes."""
    bundles = session.scalar(
        select(func.count()).select_from(ConfigBundle).where(ConfigBundle.tenant_id == tenant_id)
    )
    blobs, raw, stored = session.execute(
        select(
            func.count(),
            func.coalesce(func.sum(ConfigBlob.size), 0),
            func.coalesce(func.sum(func.octet_length(ConfigBlob.data)), 0),
        ).where(ConfigBlob.tenant_id == tenant_id)
    ).one()
    return {
        "bundles": int(bundles or 0),
        "blobs": int(blobs),
        "raw_bytes": int(raw),
        "stored_bytes": int(stored),
    }
