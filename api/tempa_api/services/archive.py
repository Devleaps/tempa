"""Config packages (TEMPA-082): a .zip or .tar.gz of a config tree, read safely in memory into a bundle.

Nothing is ever written to disk and nothing is extracted by the archive libraries themselves: every entry is
checked, then its bytes are read (bounded) into a `BundleFile`. An archive is refused, whole, when it has

- an entry whose name is absolute (`/x`, `C:x`, `\\x`), has a `..` segment or is not UTF-8;
- a symbolic or hard link, a device, a FIFO or any other entry that is not a regular file or a folder;
- an encrypted zip entry, or one compressed other than stored or deflated;
- two entries with the same path (after a leading `./` is dropped);
- more than `MAX_ENTRIES` entries, a file over the store's `MAX_FILE_BYTES`, more than `MAX_BUNDLE_BYTES` in
  all, or a compression ratio over `MAX_RATIO` (a zip bomb; for a zip per entry and in all, for a tar.gz on
  the decompressed stream, which is also capped at `MAX_TAR_STREAM`).

The sizes a zip declares are checked before anything is decompressed, and every read is bounded as well, so an
archive that lies about its sizes gets no further. When every file lies in one top-level folder (as when a
folder is zipped), that folder is stripped. macOS's `__MACOSX/` metadata, `.DS_Store` files and a `.git`
folder (at the root or in the top-level folder) are left out unread, as `bundle_from_dir` leaves out `.git`.
The bundle's own rules (paths, caps, no file that is also a folder) apply last.

The format is told from the first bytes (zip: `PK`, gzip: `1f 8b`), never from a file name or content type.
"""

import gzip
import hashlib
import io
import stat
import tarfile
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from tempa_api.services.config_store import (
    EXECUTABLE,
    MAX_BUNDLE_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    REGULAR,
    Bundle,
    BundleError,
    BundleFile,
)

MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
"""The archive itself (the request body). The tree inside is capped by the store's bundle caps."""
MAX_ENTRIES = 2 * MAX_FILES
"""Entries of any kind (files and folders), counted before anything is read."""
MAX_RATIO = 100
"""Uncompressed bytes per compressed byte. Config text compresses 3 to 10 times; a bomb a thousand times."""
RATIO_FLOOR_ENTRY = 256 * 1024
"""A zip entry this small is never refused for its ratio (a short file of blanks compresses very well)."""
RATIO_FLOOR_TOTAL = 8 * 1024 * 1024
"""Nor is an archive that decompresses to less than this in all."""
MAX_TAR_STREAM = 2 * MAX_BUNDLE_BYTES
"""The decompressed tar stream (files plus headers and padding)."""
SKIPPED_NAMES = frozenset({".DS_Store"})
SKIPPED_TOP = frozenset({"__MACOSX"})
SKIPPED_GIT = frozenset({".git"})

Format = Literal["zip", "tar.gz"]


class ArchiveError(ValueError):
    """An archive that is refused: what is wrong, in words for the person who uploaded it."""


@dataclass(frozen=True)
class Extracted:
    bundle: Bundle
    format: Format
    sha256: str
    """`sha256:<hex>` of the archive's bytes."""
    size: int
    """The archive's size in bytes."""
    stripped: str | None
    """The top-level folder that was stripped, if any."""
    skipped: int
    """Entries left out (`__MACOSX/`, `.DS_Store`, `.git/`)."""


@dataclass(frozen=True)
class _Entry:
    path: str
    data: bytes
    executable: bool


def archive_hash(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def detect(data: bytes) -> Format:
    if data[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return "zip"
    if data[:2] == b"\x1f\x8b":
        return "tar.gz"
    raise ArchiveError("not a .zip or .tar.gz archive")


def _name(raw: str) -> str | None:
    """An entry's path, checked: None for the root folder itself (`./`), the path without a leading `./` or
    a trailing `/` otherwise. Absolute names and `..` are refused here, the rest by the bundle's rules."""
    if "\0" in raw:
        raise ArchiveError(f"{raw[:80]!r}: a NUL in an entry name")
    if raw.startswith(("/", "\\")) or "\\" in raw or (len(raw) > 1 and raw[1] == ":"):
        raise ArchiveError(f"{raw[:80]!r}: an absolute path; a config package has relative paths only")
    parts = raw.split("/")
    if ".." in parts:
        raise ArchiveError(f"{raw[:80]!r}: a '..' in a path; a config package stays inside its folder")
    while parts and parts[0] == ".":
        parts.pop(0)
    while parts and parts[-1] == "":
        parts.pop()
    if not parts:
        return None
    return "/".join(parts)


def _skipped(path: str) -> bool:
    """Left out, unread: macOS metadata, and a `.git` folder at the root or in the one top-level folder."""
    parts = path.split("/")
    return parts[0] in SKIPPED_TOP or parts[-1] in SKIPPED_NAMES or bool(SKIPPED_GIT & set(parts[:2]))


def _ratio_too_high(uncompressed: int, compressed: int, floor: int) -> bool:
    return uncompressed > floor and uncompressed > MAX_RATIO * max(compressed, 1)


# --- zip ----------------------------------------------------------------------------------------------------


def _zip_name(info: zipfile.ZipInfo) -> str:
    """The entry's name as UTF-8: zip names without the UTF-8 flag are decoded as cp437 by `zipfile`; their
    bytes must still be valid UTF-8 (what macOS, Windows and Info-ZIP write today)."""
    if info.flag_bits & 0x800:
        return info.orig_filename
    raw = info.orig_filename.encode("cp437")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ArchiveError(f"{info.orig_filename[:80]!r}: an entry name that is not UTF-8") from None


def _zip_entries(data: bytes) -> Iterator[_Entry]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, UnicodeDecodeError, ValueError, EOFError, OSError):
        raise ArchiveError("not a readable zip archive") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ArchiveError(f"more than {MAX_ENTRIES} entries")
        declared = 0
        for info in infos:
            declared += info.file_size
            if info.file_size > MAX_FILE_BYTES and not info.is_dir():
                raise ArchiveError(f"{info.filename[:80]}: larger than {MAX_FILE_BYTES // 1024 // 1024} MiB")
            if _ratio_too_high(info.file_size, info.compress_size, RATIO_FLOOR_ENTRY):
                raise ArchiveError(
                    f"{info.filename[:80]}: compressed more than {MAX_RATIO} times (a zip bomb?)"
                )
        if declared > MAX_BUNDLE_BYTES:
            raise ArchiveError(f"larger than {MAX_BUNDLE_BYTES // 1024 // 1024} MiB uncompressed")
        if _ratio_too_high(declared, len(data), RATIO_FLOOR_TOTAL):
            raise ArchiveError(f"compressed more than {MAX_RATIO} times in all (a zip bomb?)")
        total = 0
        for info in infos:
            name = _name(_zip_name(info))
            unix = info.external_attr >> 16 if info.create_system == 3 else 0
            kind = stat.S_IFMT(unix)
            if kind == stat.S_IFLNK:
                raise ArchiveError(f"{name}: a symbolic link; a config package has regular files only")
            if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ArchiveError(
                    f"{name}: a device or special file; a config package has regular files only"
                )
            if info.is_dir() or kind == stat.S_IFDIR or name is None:
                continue
            if info.flag_bits & 0x1:
                raise ArchiveError(f"{name}: encrypted; upload the package without a password")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ArchiveError(f"{name}: compressed with an unsupported method (use deflate)")
            if _skipped(name):
                yield _Entry(name, b"", False)
                continue
            try:
                with archive.open(info) as handle:
                    content = handle.read(MAX_FILE_BYTES + 1)
            except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError):
                raise ArchiveError(f"{name}: damaged in the archive") from None
            if len(content) > MAX_FILE_BYTES or len(content) != info.file_size:
                raise ArchiveError(f"{name}: its size differs from what the archive declares")
            total += len(content)
            if total > MAX_BUNDLE_BYTES:
                raise ArchiveError(f"larger than {MAX_BUNDLE_BYTES // 1024 // 1024} MiB uncompressed")
            yield _Entry(name, content, bool(unix & 0o111))


# --- tar.gz -------------------------------------------------------------------------------------------------


class _Capped(io.RawIOBase):
    """The decompressed gzip stream, refused once it grows past `limit` bytes."""

    def __init__(self, source: io.BufferedIOBase, limit: int, reason: str) -> None:
        self._source = source
        self._limit = limit
        self._reason = reason
        self.read_bytes = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: "bytearray | memoryview") -> int:  # type: ignore[override]
        view = memoryview(buffer)
        chunk = self._source.read(len(view))
        self.read_bytes += len(chunk)
        if self.read_bytes > self._limit:
            raise ArchiveError(self._reason)
        view[: len(chunk)] = chunk
        return len(chunk)


def _tar_name(member: tarfile.TarInfo) -> str:
    try:
        member.name.encode("utf-8")
    except UnicodeEncodeError:
        raise ArchiveError(
            f"{member.name.encode('utf-8', 'replace')[:80]!r}: an entry name that is not UTF-8"
        ) from None
    return member.name


def _tar_entries(data: bytes) -> Iterator[_Entry]:
    limit = min(MAX_TAR_STREAM, max(RATIO_FLOOR_TOTAL, MAX_RATIO * len(data)))
    reason = (
        f"compressed more than {MAX_RATIO} times (a gzip bomb?)"
        if limit < MAX_TAR_STREAM
        else f"larger than {MAX_TAR_STREAM // 1024 // 1024} MiB uncompressed"
    )
    stream = _Capped(gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb"), limit, reason)
    try:
        # Stream mode: entries one after the other, nothing seeks, nothing is extracted to disk. Closed by
        # the `with` below.
        archive = tarfile.open(  # noqa: SIM115
            fileobj=io.BufferedReader(stream), mode="r|", encoding="utf-8", errors="surrogateescape"
        )
    except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError, OSError):
        raise ArchiveError("not a readable .tar.gz archive") from None
    count = total = 0
    try:
        with archive:
            for member in archive:
                count += 1
                if count > MAX_ENTRIES:
                    raise ArchiveError(f"more than {MAX_ENTRIES} entries")
                name = _name(_tar_name(member))
                if member.issym() or member.islnk():
                    raise ArchiveError(f"{name}: a link; a config package has regular files only")
                if member.isdir() or name is None:
                    continue
                if not member.isreg() or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
                    raise ArchiveError(
                        f"{name}: a device or special file; a config package has regular files only"
                    )
                if member.size > MAX_FILE_BYTES:
                    raise ArchiveError(f"{name}: larger than {MAX_FILE_BYTES // 1024 // 1024} MiB")
                if _skipped(name):
                    yield _Entry(name, b"", False)
                    continue
                total += member.size
                if total > MAX_BUNDLE_BYTES:
                    raise ArchiveError(f"larger than {MAX_BUNDLE_BYTES // 1024 // 1024} MiB uncompressed")
                handle = archive.extractfile(member)
                content = handle.read(member.size) if handle is not None else b""
                if len(content) != member.size:
                    raise ArchiveError(f"{name}: cut short in the archive")
                yield _Entry(name, content, bool(member.mode & 0o111))
    except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError, OSError):
        raise ArchiveError("a damaged .tar.gz archive") from None


# --- the tree -----------------------------------------------------------------------------------------------


def _top_folder(paths: list[str]) -> str | None:
    """The one folder every file lies in, when there is one (a zipped folder)."""
    tops = {p.split("/", 1)[0] for p in paths}
    if len(tops) != 1 or any("/" not in p for p in paths):
        return None
    return next(iter(tops))


def extract(data: bytes) -> Extracted:
    """The archive's config tree as a bundle, or `ArchiveError` with what is wrong."""
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ArchiveError(f"larger than {MAX_ARCHIVE_BYTES // 1024 // 1024} MiB")
    kind = detect(data)
    entries: list[_Entry] = []
    seen: set[str] = set()
    for entry in _zip_entries(data) if kind == "zip" else _tar_entries(data):
        if entry.path in seen:
            raise ArchiveError(f"{entry.path}: twice in the archive")
        seen.add(entry.path)
        entries.append(entry)
    kept = [e for e in entries if not _skipped(e.path)]
    if not kept:
        raise ArchiveError("the archive has no files")
    top = _top_folder([e.path for e in kept])
    if top is not None:
        kept = [_Entry(e.path.split("/", 1)[1], e.data, e.executable) for e in kept]
    try:
        bundle = Bundle.of(BundleFile(e.path, e.data, EXECUTABLE if e.executable else REGULAR) for e in kept)
    except BundleError as exc:
        raise ArchiveError(str(exc)) from None
    return Extracted(
        bundle=bundle,
        format=kind,
        sha256=archive_hash(data),
        size=len(data),
        stripped=top,
        skipped=len(entries) - len(kept),
    )
