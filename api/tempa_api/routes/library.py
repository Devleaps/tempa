"""The starter library (TEMPA-117): versioned packs of standards, skills, commands, agents, policy bundles and
MCP templates.

- `/v1/library/...`: any signed-in user of a tenant reads the packs that tenant may see (row-level security on
  the library tables, `services/library.py`), a version's changelog and files.
- `/v1/operator/library/...`: the installation's operators publish packs (an uploaded zip or tar.gz, or
  `tempa library publish <dir>`), yank versions and change a pack's visibility; audited in their home tenant.

Docs: docs/library.md.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from tempa_api.auth.deps import OperatorDep, PrincipalDep, check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.drafts import draft_json
from tempa_api.services import library, subscriptions, tenant_list
from tempa_api.services.library import LibraryError
from tempa_api.tenancy import home_tenant

router = APIRouter(prefix="/v1/library", tags=["library"])
operator_router = APIRouter(prefix="/v1/operator/library", tags=["operator", "library"])


def library_http(exc: LibraryError) -> HTTPException:
    if exc.issues:
        issues = [
            {"file": i.file, "line": i.line, "level": i.level, "message": i.message} for i in exc.issues
        ]
        return HTTPException(exc.status, {"message": str(exc), "issues": issues})
    return HTTPException(exc.status, str(exc))


# --- reading: any tenant user, the packs their tenant may see -----------------------------------------------


@router.get("/packs")
def list_packs(principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """The library packs your tenant may see, with their versions (newest first) and the newest installable
    one (`latest`). `from_partner`: the pack comes from the partner that manages your tenant (TEMPA-169)."""
    partner = tenant_list.partner_label(session, principal.tenant_id)
    return {
        "packs": [library.pack_json(p, vs, partner=partner) for p, vs in library.visible_packs(session)],
        "partner": partner,
    }


@router.get("/packs/{pack_id}")
def get_pack(pack_id: str, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """One pack with its versions; `latest_version` is the newest installable one in full (contents,
    default settings, changelog)."""
    try:
        pack, versions = library.get_pack(session, pack_id)
    except LibraryError as exc:
        raise library_http(exc) from exc
    latest = next((v for v in versions if v.yanked_at is None), None)
    partner = tenant_list.partner_label(session, principal.tenant_id)
    return library.pack_json(pack, versions, partner=partner) | {
        "latest_version": library.version_json(pack, latest) if latest else None
    }


@router.get("/packs/{pack_id}/versions/{version}")
def get_version(pack_id: str, version: str, _: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """One version (or `latest`): contents, default settings, requires, changelog and whether it is
    installable (a yanked version is not)."""
    try:
        pack, found = library.get_version(session, pack_id, version)
    except LibraryError as exc:
        raise library_http(exc) from exc
    return library.version_json(pack, found)


@router.get("/packs/{pack_id}/versions/{version}/files")
def list_version_files(pack_id: str, version: str, _: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """A version's files: path, blob (sha256), mode and size; never their content."""
    try:
        pack, found = library.get_version(session, pack_id, version)
    except LibraryError as exc:
        raise library_http(exc) from exc
    return {
        "pack": pack.id,
        "version": found.version,
        "bundle_id": found.bundle_id,
        "files": [f.json() for f in library.files_of(session, found)],
    }


@router.get("/packs/{pack_id}/versions/{version}/assets")
def list_version_assets(pack_id: str, version: str, _: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """A version's assets by kind (standards, skills, commands, agents, policies, mcp): name, description,
    the file that describes it and all its files; an MCP template with its URL, auth and the placeholders a
    subscriber fills in. `default_mcp`: the templates the pack's default settings use (TEMPA-121)."""
    try:
        pack, found = library.get_version(session, pack_id, version)
    except LibraryError as exc:
        raise library_http(exc) from exc
    return library.version_assets(session, pack, found)


@router.get("/packs/{pack_id}/versions/{version}/file")
def get_version_file(
    pack_id: str,
    version: str,
    path: Annotated[str, Query(min_length=1, max_length=1024)],
    _: PrincipalDep,
    session: SessionDep,
) -> dict[str, Any]:
    """One file of a version as JSON, for a read-only preview: its content when it is UTF-8 text (`binary`
    otherwise), blob hash, mode and size."""
    try:
        found = library.get_version(session, pack_id, version)[1]
    except LibraryError as exc:
        raise library_http(exc) from exc
    read = library.read_file(session, found, path)
    if read is None:
        raise HTTPException(404, "no such file in this pack version")
    entry, data = read
    try:
        content: str | None = data.decode("utf-8")
    except UnicodeDecodeError:
        content = None
    return entry.json() | {
        "pack": pack_id,
        "version": found.version,
        "binary": content is None,
        "content": content,
    }


@router.get("/packs/{pack_id}/versions/{version}/files/{path:path}")
def read_version_file(
    pack_id: str, version: str, path: str, _: PrincipalDep, session: SessionDep
) -> Response:
    """One file of a version: UTF-8 text as `text/plain`, anything else as an attachment; the ETag is the
    blob hash (a version never changes)."""
    try:
        found = library.get_version(session, pack_id, version)[1]
    except LibraryError as exc:
        raise library_http(exc) from exc
    read = library.read_file(session, found, path)
    if read is None:
        raise HTTPException(404, "no such file in this pack version")
    entry, data = read
    headers = {
        "ETag": f'"{entry.blob}"',
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=300",
        "X-Tempa-File-Mode": entry.mode,
    }
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        headers["Content-Disposition"] = "attachment"
        return Response(data, media_type="application/octet-stream", headers=headers)
    return Response(data, media_type="text/plain; charset=utf-8", headers=headers)


# --- subscriptions (TEMPA-118): the tenant's config readers list, its config editors change -----------------

Reader = Annotated[Principal, Depends(require_any(Permission.CONFIG_READ))]
Editor = Annotated[Principal, Depends(require_any(Permission.CONFIG_EDIT))]


def _at_tenant(principal: Principal) -> None:
    check(principal, Permission.CONFIG_EDIT, (principal.tenant_id,))


@router.get("/subscriptions")
def list_subscriptions(
    principal: Reader,
    session: SessionDep,
    status: Annotated[Literal["current", "all"], Query()] = "current",
) -> dict[str, Any]:
    """The tenant's pack subscriptions (current ones, or all with the ended ones): node, pinned version,
    status, the subscribing or unsubscribing draft, the open update proposal, the newest installable version
    and a warning when the pinned version was yanked. `untracked`: packs in the live config without one."""
    return subscriptions.listing(session, principal.tenant_id, include_ended=status == "all")


class Subscribe(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pack: str = Field(min_length=1, max_length=64)
    node: str = Field(
        min_length=1, max_length=64, description="the node whose settings add the pack's assets"
    )
    version: str = Field(default="latest", max_length=64, description="a version, or latest")
    adopt_defaults: bool = Field(default=False, description="take the pack's default settings and modes")
    proposals: bool = Field(default=True, description="newer versions come in as update proposals")
    mcp_values: dict[str, dict[str, str]] = Field(
        default_factory=dict, description="per MCP template of the pack, the values of its placeholders"
    )


def _answer(
    session: Any, settings: Settings, tenant_id: str, result: subscriptions.Subscribed | None, row: Any
) -> dict[str, Any]:
    return {
        "subscription": subscriptions.subscription_json(
            session, row, tenant_list.partner_label(session, tenant_id)
        ),
        "draft": draft_json(session, settings, result.draft, files=True) if result is not None else None,
        "git": subscriptions.git_instructions(session, settings, tenant_id, result) if result else None,
    }


@router.post("/subscriptions", status_code=201)
def subscribe(
    body: Subscribe, principal: Editor, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Subscribe the tenant to a library pack it may see, on a node, pinned to a version: a draft that puts
    the pack under `packs/<id>/` and its assets in the node's settings (review it with diff and preview, then
    publish it; a Git tenant commits its files instead, see `git`). Audited `library.subscribe`."""
    _at_tenant(principal)
    result = subscriptions.subscribe(
        session,
        principal.tenant_id,
        principal.actor,
        node=body.node,
        pack_id=body.pack,
        version=body.version,
        adopt_defaults=body.adopt_defaults,
        proposals=body.proposals,
        mcp_values=body.mcp_values,
    )
    return _answer(session, settings, principal.tenant_id, result, result.subscription)


@router.post("/subscriptions/preview")
def preview_subscription(body: Subscribe, principal: Editor, session: SessionDep) -> dict[str, Any]:
    """What subscribing would change, without a draft (the web's subscribe dialog, TEMPA-121): the node's
    settings before and after, the default settings adopted and kept, the MCP templates left out for want of
    their values, and the paths the draft would change. Refused like the subscription itself would be."""
    _at_tenant(principal)
    found = subscriptions.plan(
        session,
        principal.tenant_id,
        node=body.node,
        pack_id=body.pack,
        version=body.version,
        adopt_defaults=body.adopt_defaults,
        mcp_values=body.mcp_values,
    )
    return subscriptions.preview_json(found)


@router.delete("/subscriptions/{subscription_id}")
def unsubscribe(
    subscription_id: str, principal: Editor, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """End a subscription: a pending one at once (its draft is discarded), an active one through a draft that
    removes the pack's files and its assets from the node's settings. Audited `library.unsubscribe`."""
    _at_tenant(principal)
    result = subscriptions.unsubscribe(session, principal.tenant_id, principal.actor, subscription_id)
    row = subscriptions.get_subscription(session, principal.tenant_id, subscription_id)
    return _answer(session, settings, principal.tenant_id, result, row)


class ProposalsSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposals: bool


@router.patch("/subscriptions/{subscription_id}")
def set_proposals(
    subscription_id: str, body: ProposalsSwitch, principal: Editor, session: SessionDep
) -> dict[str, Any]:
    """Whether newer versions of the pack come in as update proposals."""
    _at_tenant(principal)
    row = subscriptions.set_proposals(
        session, principal.tenant_id, subscription_id, body.proposals, principal.actor
    )
    return subscriptions.subscription_json(
        session, row, tenant_list.partner_label(session, principal.tenant_id)
    )


class ProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pack: str | None = Field(default=None, description="one pack; default: every subscription")


@router.post("/subscriptions/proposals")
def propose_updates(body: ProposeRequest, principal: Editor, session: SessionDep) -> dict[str, Any]:
    """Look for newer versions of the subscribed packs now (Tempa also does every few hours and when a
    version is published): one open draft "Update <pack> to <version>" per subscription that is behind,
    never published by Tempa, never a second while one is open, never a yanked version."""
    _at_tenant(principal)
    made = subscriptions.propose(session, principal.tenant_id, principal.actor, pack_id=body.pack)
    return {"proposals": [p.json() for p in made]}


# --- the installation's operators ---------------------------------------------------------------------------


async def archive_body(request: Request) -> bytes:
    """The uploaded archive, read up to the cap (413 beyond it, before the rest is read)."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > library.MAX_ARCHIVE_BYTES:
            mib = library.MAX_ARCHIVE_BYTES // 1024 // 1024
            raise HTTPException(413, f"a pack archive is at most {mib} MiB")
        chunks.append(chunk)
    return b"".join(chunks)


ArchiveDep = Annotated[bytes, Depends(archive_body)]


@operator_router.get("/packs")
def operator_list_packs(_: OperatorDep, session: SessionDep) -> dict[str, Any]:
    """Every pack on the installation, private ones and partners' included, with who published and yanked
    each version."""
    return {"packs": [library.pack_json(p, vs, operator=True) for p, vs in library.all_packs(session)]}


@operator_router.post("/packs", status_code=201)
def publish_pack(
    operator: OperatorDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    archive: ArchiveDep,
    background: BackgroundTasks,
    visibility: Annotated[Literal["public", "private"] | None, Query()] = None,
    forbid: Annotated[list[str] | None, Query(description="words the pack must not contain")] = None,
) -> dict[str, Any]:
    """Publish an installation pack version: the request body is the pack as a zip or tar.gz (`pack.yaml` at
    its root or in its one top folder). Validated (422 with the issues), stored for good and audited
    `library.publish`. The same version with the same files again is a no-op (200); with other files 409.
    `visibility` sets the pack's (new packs: public). A new version becomes an update proposal for the
    tenants that subscribe to the pack (TEMPA-118), after the answer."""
    try:
        bundle = library.bundle_from_archive(archive)
        published = library.publish(
            session,
            bundle,
            actor=operator.actor,
            audit_tenant=home_tenant(settings),
            running_version=settings.version,
            visibility=visibility,
            forbidden=forbid or (),
        )
    except LibraryError as exc:
        session.rollback()
        raise library_http(exc) from exc
    session.commit()
    if not published.created:
        response.status_code = 200
    else:
        background.add_task(subscriptions.propose_everywhere, settings, published.pack.id)
    return library.version_json(published.pack, published.version, operator=True) | {
        "visibility": published.pack.visibility,
        "created": published.created,
    }


class Yank(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)
    """Shown to everyone who sees the pack: why the version should not be installed."""


@operator_router.post("/packs/{pack_id}/versions/{version}/yank")
def yank_version(
    pack_id: str, version: str, body: Yank, operator: OperatorDep, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Mark a version not installable (it stays readable). Once; audited `library.yank`."""
    try:
        row = library.yank(
            session,
            pack_id,
            version,
            actor=operator.actor,
            reason=body.reason,
            audit_tenant=home_tenant(settings),
        )
    except LibraryError as exc:
        session.rollback()
        raise library_http(exc) from exc
    session.commit()
    pack, _ = library.get_version(session, pack_id, row.version)
    return library.version_json(pack, row, operator=True)


class Visibility(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visibility: Literal["public", "private"]


@operator_router.patch("/packs/{pack_id}")
def change_visibility(
    pack_id: str, body: Visibility, operator: OperatorDep, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """An installation pack's visibility: public (every tenant) or private (operators only); audited
    `library.visibility`."""
    try:
        pack = library.set_visibility(
            session, pack_id, body.visibility, actor=operator.actor, audit_tenant=home_tenant(settings)
        )
    except LibraryError as exc:
        session.rollback()
        raise library_http(exc) from exc
    session.commit()
    return {"id": pack.id, "visibility": pack.visibility}
