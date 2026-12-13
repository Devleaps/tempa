"""Config packages (TEMPA-082): upload a .zip or .tar.gz of the config tree; it becomes a draft.

`POST /v1/config/uploads` takes the archive as the request body (`Content-Type: application/zip`,
`application/gzip` or `application/octet-stream`, with `?filename=` and `?title=`) or as the `file` field of a
`multipart/form-data` form (with an optional `title` field). The body is read as a stream and refused (413) as
soon as it passes `archive.MAX_ARCHIVE_BYTES`, before it is buffered whole; the archive is then read in memory
(`services/archive.py`) and becomes an open draft on the live version whose tree is the package
(`drafts.create` with `origin: upload`). From there it is the draft flow: issues, diff against live, preview,
publish (TEMPA-084), where a git-mode tenant's publish is refused as for any draft.

Needs `config.edit` on the tenant node (platform owners), counts against the tenant's `config_upload` rate
limit, and is audited `config.upload`.
"""

from collections.abc import AsyncGenerator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from tempa_api import ratelimit
from tempa_api.auth.deps import require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.drafts import _at_tenant, draft_json
from tempa_api.services import archive, drafts
from tempa_api.services.archive import ArchiveError
from tempa_api.services.config import live_version

router = APIRouter(prefix="/v1/config/uploads", tags=["config"])

Editor = Annotated[Principal, Depends(require_any(Permission.CONFIG_EDIT))]

ARCHIVE_TYPES = frozenset(
    {
        "application/zip",
        "application/x-zip-compressed",
        "application/gzip",
        "application/x-gzip",
        "application/x-compressed-tar",
        "application/x-tar+gzip",
        "application/octet-stream",
    }
)
"""Content types of a raw archive body; the format itself is told from the archive's first bytes."""
MULTIPART_OVERHEAD = 64 * 1024
"""A form's boundaries, part headers and fields on top of the archive."""
MAX_FILENAME = 255


def clean_filename(name: str | None, kind: archive.Format) -> str:
    """The archive's file name for the draft and the audit log: the last path segment, printable characters
    only, at most `MAX_FILENAME`; `upload.zip` or `upload.tar.gz` when there is none."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(ch for ch in base if ch.isprintable()).strip()[:MAX_FILENAME]
    return base or f"upload.{kind}"


async def read_capped(request: Request, limit: int) -> bytes:
    """The request body, read chunk by chunk and refused (413) once it is larger than `limit`: a declared
    Content-Length over the limit is refused before anything is read."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError:
            raise HTTPException(400, "Content-Length is not a number") from None
        if length > limit:
            raise HTTPException(413, f"the upload is larger than {limit // 1024 // 1024} MiB")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(413, f"the upload is larger than {limit // 1024 // 1024} MiB")
        chunks.append(chunk)
    return b"".join(chunks)


class _InMemoryParser(MultiPartParser):
    """Starlette's form parser, keeping the (already size-capped) file part in memory, never on disk."""

    spool_max_size = archive.MAX_ARCHIVE_BYTES + MULTIPART_OVERHEAD


async def _from_form(headers: Headers, body: bytes) -> tuple[bytes, str | None, str | None]:
    """The archive, its file name and the title from a multipart form (`file`, `title`)."""

    async def stream() -> AsyncGenerator[bytes]:
        yield body

    try:
        form = await _InMemoryParser(headers, stream(), max_files=1, max_fields=4).parse()
    except MultiPartException as exc:
        raise HTTPException(400, f"not a valid form: {exc.message}") from None
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise HTTPException(422, "send the archive as the form's `file` field")
        data = await upload.read()
        title = form.get("title")
        return data, upload.filename, title if isinstance(title, str) else None
    finally:
        await form.close()


def _create(
    session: Session,
    settings: Settings,
    principal: Principal,
    data: bytes,
    filename: str | None,
    title: str | None,
) -> dict[str, Any]:
    """Read the archive and make it a draft on the live version (synchronous: run in the thread pool)."""
    try:
        extracted = archive.extract(data)
    except ArchiveError as exc:
        raise HTTPException(422, f"the package was refused: {exc}") from None
    name = clean_filename(filename, extracted.format)
    origin = {
        "source": "upload",
        "filename": name,
        "sha256": extracted.sha256,
        "size": extracted.size,
        "format": extracted.format,
        "stripped": extracted.stripped,
        "skipped": extracted.skipped,
    }
    draft = drafts.create(
        session,
        principal.tenant_id,
        principal.actor,
        title or f"Upload {name}",
        live_version(session, principal.tenant_id),
        tree=extracted.bundle,
        origin=origin,
    )
    return draft_json(session, settings, draft, files=True)


Reader = Annotated[Principal, Depends(require_any(Permission.CONFIG_READ))]


async def _archive_body(request: Request) -> bytes:
    """The archive from the request: its bytes, or a multipart form's `file`."""
    mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if mime == "multipart/form-data":
        body = await read_capped(request, archive.MAX_ARCHIVE_BYTES + MULTIPART_OVERHEAD)
        data, _, _ = await _from_form(request.headers, body)
    elif mime in ARCHIVE_TYPES:
        data = await read_capped(request, archive.MAX_ARCHIVE_BYTES)
    else:
        raise HTTPException(
            415, "send the archive as application/zip, application/gzip, or a multipart form's `file`"
        )
    if len(data) > archive.MAX_ARCHIVE_BYTES:
        raise HTTPException(413, f"the upload is larger than {archive.MAX_ARCHIVE_BYTES // 1024 // 1024} MiB")
    return data


def _check(session: Session, principal: Principal, data: bytes) -> dict[str, Any]:
    try:
        extracted = archive.extract(data)
    except ArchiveError as exc:
        raise HTTPException(422, f"the package was refused: {exc}") from None
    return drafts.check(session, principal.tenant_id, extracted.bundle) | {"format": extracted.format}


@router.post("/check")
async def check_config(
    request: Request, principal: Reader, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Validate a config package and compare it with the live version, without making a draft (TEMPA-083,
    `tempa config validate` and `diff`): `valid`, `errors`, the `issues`, and the file and semantic diff.
    `config.read` on the tenant node (also a CI's config token); counts against the `config_upload` limit."""
    _at_tenant(principal, Permission.CONFIG_READ)
    await run_in_threadpool(
        ratelimit.enforce_tenant,
        request,
        session,
        settings,
        "config_upload",
        tenant=principal.tenant_id,
        device=None,
    )
    data = await _archive_body(request)
    return await run_in_threadpool(_check, session, principal, data)


@router.post("", status_code=201)
async def upload_config(
    request: Request,
    principal: Editor,
    session: SessionDep,
    settings: SettingsDep,
    filename: Annotated[str | None, Query(max_length=1024)] = None,
    title: Annotated[str | None, Query(max_length=drafts.MAX_TITLE)] = None,
) -> dict[str, Any]:
    """Upload a config package (.zip or .tar.gz, optionally with one top-level folder): it becomes an open
    draft on the live version with the package's tree, validated at once; the answer is the draft (its
    `issues`, `origin` and files). Then diff, preview and publish it as any draft."""
    _at_tenant(principal, Permission.CONFIG_EDIT)
    await run_in_threadpool(
        ratelimit.enforce_tenant,
        request,
        session,
        settings,
        "config_upload",
        tenant=principal.tenant_id,
        device=None,
    )
    content_type = request.headers.get("content-type", "")
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime == "multipart/form-data":
        body = await read_capped(request, archive.MAX_ARCHIVE_BYTES + MULTIPART_OVERHEAD)
        data, part_name, form_title = await _from_form(request.headers, body)
        filename = filename or part_name
        title = title or form_title
    elif mime in ARCHIVE_TYPES:
        data = await read_capped(request, archive.MAX_ARCHIVE_BYTES)
    else:
        raise HTTPException(
            415, "send the archive as application/zip, application/gzip, or a multipart form's `file`"
        )
    if len(data) > archive.MAX_ARCHIVE_BYTES:
        raise HTTPException(413, f"the upload is larger than {archive.MAX_ARCHIVE_BYTES // 1024 // 1024} MiB")
    if title is not None and len(title) > drafts.MAX_TITLE:
        raise HTTPException(422, f"the title is longer than {drafts.MAX_TITLE} characters")
    return await run_in_threadpool(_create, session, settings, principal, data, filename, title)
