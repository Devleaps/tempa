"""Switching the source of truth (TEMPA-090): export a managed tenant's config to Git, import the config repo
into managed mode, and change `config_mode`, each with a dry-run diff first.

- `GET /v1/config/export` (`config.read`): a version's tree (live by default) as a zip, or as JSON files.
- `POST /v1/config/export/push`: the live tree as one commit on a new branch of the tenant's config repo,
  pushed with the source's credentials (a deploy key needs write access); never the config or default branch,
  so it reaches the config branch through a pull request (the answer's `compare_url`).
- `POST /v1/config/import`: the config branch's head validated and published as an `import` version, and the
  tenant switched to `managed`.
- `POST /v1/config/mode`: `managed` (the Git sync stops) or `git` (the next sync publishes the branch head;
  refused while that head differs from live unless `force`).

Everything but the export download is for platform owners (`tenant.settings` on the tenant node). A dry run
(the default) reads the repo and answers the diff, and changes nothing; the real run is audited
(`config.export`, `config.import`, `config.mode_change`).
"""

import base64
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import ConfigVersion
from tempa_api.routes.config import (
    Clients,
    ClientsDep,
    NoCredentials,
    pin_host_keys,
    repo_credentials,
    version_by_ref,
)
from tempa_api.secret_store import kek_provider
from tempa_api.services import drafts, git_url, publish, source_switch, tenant_settings
from tempa_api.services.config import live_version
from tempa_api.services.config_store import Bundle, BundleError, BundleFile
from tempa_api.services.git_client import Commit, Fetched, GitConnection, GitError
from tempa_api.services.source_switch import SwitchError
from tempa_api.services.tenant_settings import AnySourceSettings, SettingsPatch
from tempa_api.services.users import ensure_tenant

router = APIRouter(prefix="/v1/config", tags=["config"])

Reader = Annotated[Principal, Depends(require_any(Permission.CONFIG_READ))]
Owner = Annotated[Principal, Depends(require_any(Permission.TENANT_SETTINGS))]


async def switch_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, SwitchError)
    return JSONResponse({"detail": exc.message, **exc.extra}, status_code=exc.status)


# --- export as a download -----------------------------------------------------------------------------------


def _file_json(item: BundleFile) -> dict[str, Any]:
    try:
        text: str | None = item.data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    return {
        "path": item.path,
        "mode": item.mode,
        "content": text,
        "content_base64": base64.b64encode(item.data).decode() if text is None else None,
    }


@router.get("/export", response_model=None)
def export_version(
    principal: Reader,
    session: SessionDep,
    version: Annotated[str | None, Query(description="a version's id or ref; default: live")] = None,
    format: Annotated[Literal["zip", "json"], Query()] = "zip",
) -> Response | dict[str, Any]:
    """A version's whole tree (live by default): a zip to unpack over a config repo's checkout, or (`json`)
    every file with its content, UTF-8 or base64."""
    found = (
        version_by_ref(session, principal.tenant_id, version)
        if version
        else live_version(session, principal.tenant_id)
    )
    if found is None:
        raise SwitchError(404, "no config version has been published yet")
    bundle = drafts.version_bundle(session, found)
    if format == "json":
        return {"version": drafts.version_ref(found), "files": [_file_json(f) for f in bundle.files]}
    name = f"tempa-config-{found.source_ref[:12]}.zip"
    headers = {"Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"}
    return Response(drafts.archive(bundle), media_type="application/zip", headers=headers)


# --- the repo ----------------------------------------------------------------------------------------------


def stored_source(
    session: Session, settings: Settings, tenant_id: str
) -> tuple[tenant_settings.Effective, AnySourceSettings]:
    effective = tenant_settings.load(session, settings, tenant_id)
    source = effective.config_source
    if source is None:
        raise SwitchError(
            409,
            "this tenant has no config source: set one first (PATCH /v1/tenant/settings config_source)",
            action="source",
        )
    source_switch.refuse_overlay(source)
    return effective, source


@contextmanager
def repo_head(
    session: Session,
    settings: Settings,
    clients: Clients,
    tenant_id: str,
    effective: tenant_settings.Effective,
    source: AnySourceSettings,
) -> Iterator[tuple[GitConnection, Fetched]]:
    """A connection to the source's repo with its branch head fetched. Host keys git sees for the first time
    are pinned (as for a sync); a repo Tempa cannot read is 502 with git's (scrubbed) reason."""
    try:
        credentials = repo_credentials(session, settings, kek_provider(settings), clients, tenant_id, source)
        url = git_url.parse(source_switch.repo_url(source))
    except (NoCredentials, git_url.GitUrlError) as exc:
        raise SwitchError(409, str(exc), action="credentials") from exc
    connection: GitConnection | None = None
    try:
        with clients.git.connect(url, credentials, effective.git_known_hosts) as git:
            connection = git
            fetched = git.fetch(source.branch, source_switch.repo_path(source))
            yield git, fetched
    except GitError as exc:
        raise SwitchError(502, str(exc), action="repo") from exc
    finally:
        if connection is not None and connection.known_hosts != tuple(effective.git_known_hosts):
            pin_host_keys(session, tenant_id, url.host, connection.known_hosts)


def _head_bundle(fetched: Fetched) -> Bundle:
    """The repo's tree at its head, or the empty tree when the folder does not exist (yet)."""
    return fetched.bundle if isinstance(fetched.bundle, Bundle) else Bundle.of(())


def _summary(files: list[dict[str, Any]]) -> dict[str, int]:
    return {s: sum(1 for f in files if f["status"] == s) for s in ("added", "removed", "changed")}


def _live(session: Session, tenant_id: str) -> tuple[ConfigVersion, Bundle]:
    version = live_version(session, tenant_id)
    if version is None:
        raise SwitchError(409, "no config version is live: there is nothing to export")
    return version, drafts.version_bundle(session, version)


# --- export: push the live tree to a branch ----------------------------------------------------------------


class ExportRequest(BaseModel):
    branch: str | None = Field(default=None, max_length=200, description="default tempa/export-<time>-<ref>")
    message: str | None = Field(default=None, max_length=2000)
    dry_run: bool = Field(default=True, description="read the repo and answer the diff; push nothing")


@router.post("/export/push")
def export_to_git(
    body: ExportRequest, principal: Owner, session: SessionDep, settings: SettingsDep, clients: ClientsDep
) -> dict[str, Any]:
    """The live tree as one commit on a new branch of the config repo (on top of its config branch, other
    files of the repo untouched), for a pull request. With `dry_run` (the default) only the diff of the
    branch head against live."""
    tenant = principal.tenant_id
    check(principal, Permission.TENANT_SETTINGS, (tenant,))
    effective, source = stored_source(session, settings, tenant)
    version, bundle = _live(session, tenant)
    with repo_head(session, settings, clients, tenant, effective, source) as (git, fetched):
        files = drafts.file_diffs(_head_bundle(fetched), bundle)
        answer: dict[str, Any] = {
            "dry_run": body.dry_run,
            "live": drafts.version_ref(version),
            "repo": source_switch.repo_url(source),
            "path": source_switch.repo_path(source),
            "base": {"branch": source.branch, "sha": fetched.sha},
            "summary": _summary(files),
            "files": files,
            "branch": None,
            "sha": None,
            "compare_url": None,
        }
        if body.dry_run:
            return answer
        branch = source_switch.check_branch(
            body.branch or source_switch.export_branch(version.source_ref, datetime.now(UTC)),
            config_branch=source.branch,
            default_branch=git.default_branch(),
        )
        if git.branch_exists(branch):
            raise SwitchError(409, f"branch {branch} exists already in the config repo: name another")
        message = (body.message or "").strip() or (
            f"Tempa: export of config version {version.source_ref}\n\nExported by {principal.actor} from "
            "Tempa's live version (TEMPA-090)."
        )
        commit = Commit(branch, message, principal.name or principal.actor, principal.actor)
        sha = git.push_tree(fetched, source_switch.repo_path(source), bundle, commit)
    if sha is None:
        return answer | {"unchanged": True}
    answer |= {
        "branch": branch,
        "sha": sha,
        "compare_url": source_switch.compare_url(source, branch, source.branch),
    }
    audit.record(
        session,
        tenant_id=tenant,
        actor=principal.actor,
        action=audit.Action.CONFIG_EXPORT,
        target=version.source_ref,
        details={
            "repo": answer["repo"],
            "branch": branch,
            "sha": sha,
            "files": len(files),
            "base": fetched.sha,
        },
    )
    session.commit()
    return answer


# --- import: the repo's head becomes the managed config ----------------------------------------------------


class ImportRequest(BaseModel):
    dry_run: bool = Field(default=True, description="validate and diff against live; publish nothing")


def _set_mode(session: Session, settings: Settings, tenant_id: str, mode: str) -> str:
    """Store `config_mode` (not committed); the mode before."""
    before = tenant_settings.load(session, settings, tenant_id).config_mode
    row = ensure_tenant(session, tenant_id)
    tenant_settings.update(session, settings, row, SettingsPatch.model_validate({"config_mode": mode}))
    return before


@router.post("/import")
def import_from_git(
    body: ImportRequest, principal: Owner, session: SessionDep, settings: SettingsDep, clients: ClientsDep
) -> dict[str, Any]:
    """The config branch's head as the tenant's managed config: validated and compared with live (the dry
    run, the default), then published as an `import` version and the tenant switched to `managed`, so the
    Git sync stops and drafts publish here."""
    tenant = principal.tenant_id
    check(principal, Permission.TENANT_SETTINGS, (tenant,))
    effective, source = stored_source(session, settings, tenant)
    with repo_head(session, settings, clients, tenant, effective, source) as (_, fetched):
        if isinstance(fetched.bundle, BundleError):
            raise SwitchError(422, f"the config branch cannot be imported: {fetched.bundle}")
        bundle = fetched.bundle
    checked = drafts.check(session, tenant, bundle)
    answer = checked | {"dry_run": body.dry_run, "head": {"branch": source.branch, "sha": fetched.sha}}
    if body.dry_run:
        return answer
    if not checked["valid"]:
        raise SwitchError(
            422,
            f"the config branch has {checked['errors']} error(s): fix them first",
            issues=checked["issues"],
        )
    where = {"repo": source_switch.repo_url(source), "branch": source.branch, "sha": fetched.sha}
    result = publish.publish_bundle(
        session,
        tenant,
        bundle,
        publish.Origin(source="import", ref=fetched.sha, actor=principal.actor, details=where),
        revalidate=True,
    )
    if result.version.status != "live":
        # This head was imported before and something else went live since: make it live again.
        publish.rollback(session, tenant, result.version, principal.actor)
    before = _set_mode(session, settings, tenant, "managed")
    audit.record(
        session,
        tenant_id=tenant,
        actor=principal.actor,
        action=audit.Action.CONFIG_IMPORT,
        target=result.version.source_ref,
        details=where | {"version": str(result.version.id), "mode": "managed", "previous_mode": before},
    )
    session.commit()
    return answer | {"version": drafts.version_ref(result.version), "mode": "managed"}


# --- the mode ----------------------------------------------------------------------------------------------


class ModeRequest(BaseModel):
    mode: tenant_settings.ConfigMode
    dry_run: bool = Field(default=True, description="answer what the switch would do; change nothing")
    force: bool = Field(default=False, description="git: switch although the branch head differs from live")


@router.post("/mode")
def switch_mode(
    body: ModeRequest, principal: Owner, session: SessionDep, settings: SettingsDep, clients: ClientsDep
) -> dict[str, Any]:
    """Switch the source of truth. `managed`: Tempa is the truth and the Git sync stops (import the repo first
    with `POST /v1/config/import` to take its head along). `git`: the config repo is the truth again; the
    dry run diffs its head against live, and the switch is refused (409, `action: "export"`) while they
    differ, unless `force`: the next sync would publish the head over what was changed here."""
    tenant = principal.tenant_id
    check(principal, Permission.TENANT_SETTINGS, (tenant,))
    effective = tenant_settings.load(session, settings, tenant)
    answer: dict[str, Any] = {
        "dry_run": body.dry_run,
        "mode": body.mode,
        "previous_mode": effective.config_mode,
    }
    details: dict[str, Any] = {}
    if body.mode == "git":
        effective, source = stored_source(session, settings, tenant)
        with repo_head(session, settings, clients, tenant, effective, source) as (_, fetched):
            head = _head_bundle(fetched)
        live = live_version(session, tenant)
        files = drafts.file_diffs(drafts.version_bundle(session, live), head)
        same = not files
        answer |= {
            "head": {"branch": source.branch, "sha": fetched.sha},
            "head_is_live": same,
            "summary": _summary(files),
            "files": files,
        }
        details = {"head": fetched.sha, "head_is_live": same}
        if not same and not body.force and not body.dry_run:
            raise SwitchError(
                409,
                f"the head of {source.branch} differs from the live version in {len(files)} file(s): the "
                "next sync would publish it over what was changed here. Export live to a branch and merge "
                "it first, or switch with force",
                action="export",
            )
    if body.dry_run:
        return answer
    before = _set_mode(session, settings, tenant, body.mode)
    audit.record(
        session,
        tenant_id=tenant,
        actor=principal.actor,
        action=audit.Action.CONFIG_MODE_CHANGE,
        target=tenant,
        details={"mode": body.mode, "previous_mode": before, "force": body.force} | details,
    )
    session.commit()
    return answer
