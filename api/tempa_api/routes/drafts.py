"""Config drafts (TEMPA-084): create, edit file by file, diff, preview, rebase, publish and discard.

Reading (list, files, diff, preview) needs `config.read`, like the versions' files; a preview also needs
`profile.read` on the node. Changing a draft needs `config.edit` and publishing `config.publish`, both on the
tenant node (platform owners; TEMPA-088 adds approvals per level). `config.edit_content` there (standards
owners, TEMPA-280) starts a draft, changes only the files of standards, skills, commands and subagents,
rebases, and discards a draft its holder started. The logic is in `services/drafts.py`; its
`DraftError` becomes `{"detail": ..., "action": ...}` with its status (`draft_error`, registered in main.py).
"""

import base64
import binascii
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import PrincipalDep, check, forbidden, require_any
from tempa_api.auth.principal import Path, Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import ConfigDraft, Tenant, User
from tempa_api.policy_engine import decide
from tempa_api.profile import UserContext, resolve
from tempa_api.routes.config import version_by_ref
from tempa_api.routes.profile import effective_json
from tempa_api.schema.event import TempaEvent
from tempa_api.services import approvals, drafts, policy_tests, pull_requests, rollouts, tenant_settings
from tempa_api.services.approvals import ApprovalError
from tempa_api.services.config import live_model, live_version
from tempa_api.services.drafts import DraftError, Resolution, content_refusal
from tempa_api.services.profiles import apply_tenant, killed_assets, user_context
from tempa_config.asset_edit import content_path
from tempa_config.model import ConfigModel

router = APIRouter(prefix="/v1/config/drafts", tags=["config"])

Reader = Annotated[Principal, Depends(require_any(Permission.CONFIG_READ))]
Editor = Annotated[Principal, Depends(require_any(Permission.CONFIG_EDIT))]
Publisher = Annotated[Principal, Depends(require_any(Permission.CONFIG_PUBLISH))]
Approver = Annotated[Principal, Depends(require_any(Permission.CONFIG_APPROVE))]


def _author(principal: PrincipalDep) -> Principal:
    """`config.edit` or `config.edit_content` somewhere; the route then checks what, on the tenant node."""
    if principal.scopes(Permission.CONFIG_EDIT_CONTENT):
        return principal
    return require_any(Permission.CONFIG_EDIT)(principal)


Author = Annotated[Principal, Depends(_author)]


async def draft_error(request: Request, exc: Exception) -> JSONResponse:
    """A `DraftError` as the answer: `detail` (the message, also what MCP shows) and its extra fields."""
    assert isinstance(exc, DraftError)
    return JSONResponse({"detail": exc.message, **exc.extra}, status_code=exc.status)


def _at_tenant(principal: Principal, permission: Permission) -> None:
    check(principal, permission, (principal.tenant_id,))


def content_only(principal: Principal) -> bool:
    """Whether the caller may change only the content kinds of a draft (`config.edit_content` on the tenant
    node without `config.edit`: a standards owner, TEMPA-280); 403 when they may change nothing."""
    tenant = (principal.tenant_id,)
    if principal.can(Permission.CONFIG_EDIT_CONTENT, tenant) and not principal.can(
        Permission.CONFIG_EDIT, tenant
    ):
        return True
    check(principal, Permission.CONFIG_EDIT, tenant)
    return False


def may_change(principal: Principal, *paths: str) -> None:
    """403 unless the caller may change these files of a draft: any with `config.edit`, with
    `config.edit_content` only those of standards, skills, commands and subagents."""
    if not content_only(principal):
        return
    outside = [p for p in paths if not content_path(p)]
    if outside:
        raise forbidden(
            content_refusal(f"{outside[0]} (only files under standards/, skills/, commands/ and agents/)")
        )


def _live_id(session: Session, tenant_id: str) -> Any:
    return session.scalar(select(Tenant.live_config_version_id).where(Tenant.id == tenant_id))


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def draft_json(
    session: Session, settings: Settings, draft: ConfigDraft, *, files: bool = False
) -> dict[str, Any]:
    """A draft as the API shows it: its state, base, issues, whether it can be published (and if not, the
    next `action`: rebase, fix, pull_request), and with `files` its paths (never their content)."""
    effective = tenant_settings.load(session, settings, draft.tenant_id)
    live_id = _live_id(session, draft.tenant_id)
    approval = drafts.approval_status(session, effective, draft)
    rollout_active = rollouts.active(session, draft.tenant_id) is not None
    blocked = drafts.blocker(draft, live_id, effective, rollout_active, approval)
    body: dict[str, Any] = {
        "id": str(draft.id),
        "title": draft.title,
        "description": draft.description,
        "status": draft.status,
        "revision": draft.revision,
        "bundle_id": draft.bundle_id,
        "base": drafts.version_ref(drafts.base_of(session, draft)),
        "base_is_live": draft.base_version_id == live_id,
        "valid": draft.valid,
        "errors": sum(1 for i in draft.issues if i.get("level") == "error"),
        "warnings": sum(1 for i in draft.issues if i.get("level") == "warning"),
        "issues": draft.issues,
        "mode": effective.config_mode,
        "publish": {
            "allowed": blocked is None,
            "action": blocked[0] if blocked else None,
            "reason": blocked[1] if blocked else None,
        },
        "published_version": str(draft.published_version_id) if draft.published_version_id else None,
        "approvals": approval.json(draft.editors or []),
        # Git tenants (TEMPA-089): whether a draft can become a pull request here, and its newest one.
        "pull_requests": effective.config_mode == "git" and effective.pull_requests.enabled,
        "pull_request": pull_requests.latest(session, draft),
        "origin": draft.origin,
        "created_by": draft.created_by,
        "updated_by": draft.updated_by,
        "created_at": _time(draft.created_at),
        "updated_at": _time(draft.updated_at),
    }
    if files:
        entries = drafts.working_files(session, draft)
        body["files"] = [f.json() for f in entries] if entries is not None else None
    return body


@router.get("")
def list_drafts(
    principal: Reader,
    session: SessionDep,
    settings: SettingsDep,
    status: Annotated[Literal["open", "all"], Query()] = "open",
) -> dict[str, Any]:
    """The tenant's drafts, most recently changed first (the last 100), open ones only by default, with the
    config mode, the live version and where the config lives in Git (`source`, no credentials; `source_from`:
    `tenant`, `environment` for the home tenant's installation repo, or `default` for none)."""
    query = select(ConfigDraft).where(ConfigDraft.tenant_id == principal.tenant_id)
    if status == "open":
        query = query.where(ConfigDraft.status == "open")
    rows = session.scalars(query.order_by(ConfigDraft.updated_at.desc()).limit(100)).all()
    effective = tenant_settings.load(session, settings, principal.tenant_id)
    live = live_model(session, principal.tenant_id)
    return {
        "mode": effective.config_mode,
        "source": tenant_settings.source_location(effective.config_source),
        "source_from": effective.sources.get("config_source", "default"),
        "refusal": drafts.git_refusal(effective),
        "live": drafts.version_ref(live[0]) if live else None,
        "drafts": [draft_json(session, settings, d) for d in rows],
    }


class NewDraft(BaseModel):
    title: str | None = Field(default=None, max_length=drafts.MAX_TITLE)
    base: str | None = Field(default=None, description="a published version's id or ref; default: live")


@router.post("", status_code=201)
def create_draft(
    body: NewDraft, principal: Author, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    content_only(principal)
    base = (
        version_by_ref(session, principal.tenant_id, body.base)
        if body.base
        else live_version(session, principal.tenant_id)
    )
    draft = drafts.create(session, principal.tenant_id, principal.actor, body.title, base)
    return draft_json(session, settings, draft, files=True)


@router.get("/{draft_id}")
def get_draft(draft_id: str, principal: Reader, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """One draft with its files (paths, blob, mode, size) and the validator's issues."""
    return draft_json(session, settings, drafts.get(session, principal.tenant_id, draft_id), files=True)


@router.get("/{draft_id}/file")
def read_draft_file(
    draft_id: str, principal: Reader, session: SessionDep, path: Annotated[str, Query(min_length=1)]
) -> dict[str, Any]:
    """One file of the draft as JSON: UTF-8 text in `content`, anything else base64 in `content_base64`."""
    draft = drafts.get(session, principal.tenant_id, draft_id)
    found = next((f for f in drafts.working_bundle(session, draft).files if f.path == path), None)
    if found is None:
        raise HTTPException(404, "no such file in this draft")
    try:
        text: str | None = found.data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    return {
        "path": found.path,
        "blob": found.blob,
        "mode": found.mode,
        "size": len(found.data),
        "revision": draft.revision,
        "binary": text is None,
        "content": text,
        "content_base64": base64.b64encode(found.data).decode() if text is None else None,
    }


class FileWrite(BaseModel):
    path: str = Field(min_length=1)
    content: str | None = Field(default=None, description="the file as UTF-8 text")
    content_base64: str | None = Field(default=None, description="or its bytes, base64")
    executable: bool | None = Field(default=None, description="mode 100755; null keeps the file's mode")
    revision: int | None = Field(default=None, description="the draft's revision this change is based on")

    @model_validator(mode="after")
    def _one_content(self) -> "FileWrite":
        if (self.content is None) == (self.content_base64 is None):
            raise ValueError("give content or content_base64")
        return self

    def data(self) -> bytes:
        if self.content is not None:
            return self.content.encode()
        try:
            return base64.b64decode(self.content_base64 or "", validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(422, "content_base64 is not base64") from exc


@router.get("/{draft_id}/archive")
def draft_archive(draft_id: str, principal: Reader, session: SessionDep) -> Response:
    """The draft's whole tree as a zip, for a Git tenant to commit what it made (a pack subscription,
    TEMPA-118): unpack it over the config repo's checkout, and delete what the draft removed."""
    draft = drafts.get(session, principal.tenant_id, draft_id)
    data = drafts.archive(drafts.working_bundle(session, draft))
    name = f"tempa-draft-{str(draft.id)[:8]}.zip"
    headers = {"Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"}
    return Response(data, media_type="application/zip", headers=headers)


@router.put("/{draft_id}/file")
def put_draft_file(
    draft_id: str, body: FileWrite, principal: Author, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Add or replace one file; the answer is the draft with the validator's issues for the new tree."""
    may_change(principal, body.path)
    draft = drafts.put_file(
        session,
        principal.tenant_id,
        draft_id,
        body.path,
        body.data(),
        principal.actor,
        executable=body.executable,
        revision=body.revision,
    )
    return draft_json(session, settings, draft, files=True)


@router.delete("/{draft_id}/file")
def delete_draft_file(
    draft_id: str,
    principal: Author,
    session: SessionDep,
    settings: SettingsDep,
    path: Annotated[str, Query(min_length=1)],
    revision: Annotated[int | None, Query()] = None,
) -> dict[str, Any]:
    may_change(principal, path)
    draft = drafts.delete_file(
        session, principal.tenant_id, draft_id, path, principal.actor, revision=revision
    )
    return draft_json(session, settings, draft, files=True)


class FileRename(BaseModel):
    path: str = Field(min_length=1, description="the file's current path")
    to: str = Field(min_length=1, description="its new path")
    revision: int | None = None


@router.post("/{draft_id}/rename")
def rename_draft_file(
    draft_id: str, body: FileRename, principal: Author, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    may_change(principal, body.path, body.to)
    draft = drafts.rename_file(
        session, principal.tenant_id, draft_id, body.path, body.to, principal.actor, revision=body.revision
    )
    return draft_json(session, settings, draft, files=True)


@router.get("/{draft_id}/diff")
def diff_draft(
    draft_id: str,
    principal: Reader,
    session: SessionDep,
    against: Annotated[Literal["base", "live"], Query()] = "live",
) -> dict[str, Any]:
    """The draft against the live version (default) or its base: files with text diffs, and what changes
    in the tree, the settings and the assets."""
    draft = drafts.get(session, principal.tenant_id, draft_id)
    return drafts.diff(session, principal.tenant_id, draft, against)


class PreviewRequest(BaseModel):
    node: str = Field(min_length=1, description="a node id, in the draft or live")
    user: str | None = Field(default=None, description="e-mail of a user, for their view of the node")
    tool: str | None = Field(default=None, description="a tool name, to explain a sample event too")
    input: dict[str, Any] = Field(default_factory=dict)
    type: Literal["tool.pre", "tool.post"] = "tool.pre"


def _comparable(value: Any) -> Any:
    """A profile without what differs between any two resolutions (versions and times), to compare them."""
    if isinstance(value, dict):
        return {
            k: _comparable(v)
            for k, v in value.items()
            if k not in ("version", "issued_at", "expires_at", "signature")
        }
    if isinstance(value, list):
        return [_comparable(v) for v in value]
    return value


@router.post("/{draft_id}/preview")
def preview_draft(
    draft_id: str, body: PreviewRequest, principal: Reader, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """The node's (or a user's) effective profile with the draft next to live, resolved as for a developer
    but from the draft's validated tree; with `tool`, the decision for that event on both. Read-only."""
    tenant_id = principal.tenant_id
    draft = drafts.get(session, tenant_id, draft_id)
    tree = drafts.working_bundle(session, draft)
    draft_model, issues = drafts.validate(tenant_id, tree)
    live = live_model(session, tenant_id)
    sides: dict[str, tuple[ConfigModel, str] | None] = {
        "draft": (draft_model, f"draft:{draft.id}") if draft_model is not None else None,
        "live": (live[1], live[0].source_ref) if live is not None else None,
    }
    paths: list[Path] = [
        tuple(side[0].nodes[body.node].path)
        for side in sides.values()
        if side is not None and body.node in side[0].nodes
    ]
    if not paths:
        raise HTTPException(404, "no such node in the draft or in the live version")
    for path in paths:
        check(principal, Permission.PROFILE_READ, path)
    context = UserContext()
    if body.user is not None:
        row = session.scalar(select(User).where(User.tenant_id == tenant_id, User.email == body.user.lower()))
        if row is None:
            raise HTTPException(404, "no such user")
        context = user_context(session, row)
    event = (
        TempaEvent.model_validate(
            {
                "type": body.type,
                "harness": "claude-code",
                "harness_version": "preview",
                "session_id": "preview",
                "cwd": "/workspace",
                "tool": {"name": body.tool, "input": body.input},
            }
        )
        if body.tool
        else None
    )
    killed = killed_assets(session, tenant_id)
    now = datetime.now(UTC)
    answer: dict[str, Any] = {
        "draft_id": str(draft.id),
        "revision": draft.revision,
        "node": body.node,
        "user": body.user,
        "draft_errors": sum(1 for i in issues if i.level == "error"),
    }
    explained: dict[str, Any] = {}
    for name, side in sides.items():
        if side is None or body.node not in side[0].nodes:
            answer[name] = None
            explained[name] = None
            continue
        model, version = side
        resolution = resolve(
            model, version=version, user=context, repo=None, now=now, killed=killed, node_id=body.node
        )
        profile = apply_tenant(session, settings, tenant_id, resolution.profile)
        answer[name] = effective_json(body.node, profile, model)
        if event is None:
            explained[name] = None
        elif name == "draft":
            # A draft's bundles change with every revision: its evaluator is keyed by its tree, apart from
            # the cache of published versions (TEMPA-087).
            cache, key = policy_tests.draft_evaluators, drafts.draft_key(tree)
            explained[name] = decide(event, profile, model.policies, cache=cache, key=key).model_dump(
                mode="json"
            )
        else:
            explained[name] = decide(event, profile, model.policies).model_dump(mode="json")
    answer["changed"] = (
        answer["draft"] is None
        or answer["live"] is None
        or _comparable(answer["draft"]["profile"]) != _comparable(answer["live"]["profile"])
    )
    answer["explain"] = explained if event else None
    return answer


class Revision(BaseModel):
    revision: int | None = Field(default=None, description="the draft's revision the action is based on")


class RebaseRequest(Revision):
    resolutions: dict[str, Resolution] = Field(
        default_factory=dict, description="per conflicting path: keep the draft's file or take live's"
    )


@router.post("/{draft_id}/rebase")
def rebase_draft(
    draft_id: str, body: RebaseRequest, principal: Author, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Move the draft onto the live version, keeping its changes; 409 with `conflicts` when a file changed on
    both sides (send `resolutions` for them). A rebase adds no change of its own, so `config.edit_content`
    may rebase any draft."""
    content_only(principal)
    draft, moved = drafts.rebase(
        session,
        principal.tenant_id,
        draft_id,
        principal.actor,
        revision=body.revision,
        resolutions=body.resolutions,
    )
    return draft_json(session, settings, draft, files=True) | {"rebased": moved}


class PublishRequest(Revision):
    canary: list[str] | None = Field(
        default=None,
        max_length=rollouts.MAX_CANARY_NODES,
        description="stage the version on these nodes (and their subtrees) first instead of publishing it to "
        "every node (TEMPA-091); promote or abort it at /v1/config/rollout",
    )


@router.post("/{draft_id}/publish")
def publish_draft(
    draft_id: str, body: PublishRequest, principal: Publisher, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Publish the draft as the live version (managed tenants): a `ui` version, or `mcp` through the MCP
    server (`upload` for a draft made from an uploaded package), named after the draft, audited
    `config.publish`. With `canary` it is staged on those nodes first (`config.stage`, TEMPA-091)."""
    _at_tenant(principal, Permission.CONFIG_PUBLISH)
    source: Literal["ui", "mcp"] = "mcp" if audit.current_channel.get() == "mcp" else "ui"
    draft, version = drafts.publish_draft(
        session,
        settings,
        principal.tenant_id,
        draft_id,
        principal.actor,
        source,
        revision=body.revision,
        canary=body.canary,
    )
    rollout = rollouts.active(session, principal.tenant_id) if body.canary is not None else None
    return draft_json(session, settings, draft) | {
        "version": drafts.version_ref(version),
        "rollout": rollouts.rollout_json(session, rollout),
    }


async def approval_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApprovalError)
    return JSONResponse({"detail": exc.message, **exc.extra}, status_code=exc.status)


class ApproveRequest(Revision):
    comment: str | None = Field(default=None, max_length=approvals.MAX_COMMENT)


def _approvable(
    session: Session, settings: Settings, principal: Principal, draft_id: str, revision: int | None
) -> tuple[ConfigDraft, approvals.Status]:
    """The draft, locked and at `revision`, with its approval state, when it can be approved: open, valid,
    in a managed tenant (a Git tenant approves its pull request)."""
    draft = drafts.editable(session, principal.tenant_id, draft_id, revision)
    effective = tenant_settings.load(session, settings, principal.tenant_id)
    refusal = drafts.git_refusal(effective)
    if refusal is not None:
        raise DraftError(409, refusal.replace("publish through", "approve"), action="pull_request")
    if not draft.valid:
        raise DraftError(422, "the draft has errors: fix them first", action="fix", issues=draft.issues)
    return draft, drafts.approval_status(session, effective, draft)


@router.post("/{draft_id}/approve")
def approve_draft(
    draft_id: str, body: ApproveRequest, principal: Approver, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Approve the draft's current revision (TEMPA-088): `config.approve` on the node its changes lie under
    (or above), never by someone who changed it. A later change makes the approval stale. Audited
    `config.approve`."""
    draft, current = _approvable(session, settings, principal, draft_id, body.revision)
    approvals.approve(session, principal, draft, current, body.comment)
    return draft_json(session, settings, draft)


@router.post("/{draft_id}/approvals/withdraw")
def withdraw_approval(
    draft_id: str, body: Revision, principal: Approver, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Withdraw your approval of the draft's current revision (audited `config.approval_withdraw`)."""
    draft, current = _approvable(session, settings, principal, draft_id, body.revision)
    approvals.withdraw(session, principal, draft, current)
    return draft_json(session, settings, draft)


@router.post("/{draft_id}/discard")
def discard_draft(
    draft_id: str, body: Revision, principal: Author, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Close the draft for good; with `config.edit_content` only a draft the caller started."""
    started = drafts.get(session, principal.tenant_id, draft_id).created_by
    if content_only(principal) and started != principal.actor:
        raise forbidden(content_refusal("discarding a draft someone else started"))
    draft = drafts.discard(session, principal.tenant_id, draft_id, principal.actor, revision=body.revision)
    return draft_json(session, settings, draft)
