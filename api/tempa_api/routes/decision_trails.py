"""Decision trails (#678): the agent's complete history per pull request.

- `POST /v1/decision-trails`: a device (`tempa login`) stores one segment, for a repo whose node turns
  `decision_trail` on. Redacted again, stored, chained and audited (`decision_trail.capture`); 201, or 200
  when the same content was stored before.
- `POST /v1/decision-trails/commits`: a device reports the pull request's commits, or what it was merged as.
- `GET /v1/decision-trails`: the trails' metadata, filtered by repo, pull request or work item.
- `GET /v1/decision-trails/by-commit/{sha}`: a commit's sessions and pull requests.
- `GET /v1/decision-trails/{id}`: one trail's metadata, its segments' hashes, its commits with their sessions
  and the chain checks.
- `GET /v1/decision-trails/{id}/content`: the transcript, as JSON (every segment with its parsed records:
  the export) or `format=jsonl` (a download).

The reads are for auditors and platform owners of the whole tenant, never with a device token.

Every read is audited (`decision_trail.read`), a refused one too. Without the plan's `decision_trail`
entitlement every endpoint answers 403 with the plan's message (the home tenant always has it).
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from tempa_api import audit, providers
from tempa_api.auth.deps import PrincipalDep, device_withheld, forbidden
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.services import decision_trail as trails
from tempa_api.services import trail_commits
from tempa_api.services.decision_trail import TrailError, Upload
from tempa_api.services.profiles import NoLiveConfig, NotAPerson, RootOnlyDep, effective_for
from tempa_api.services.trail_chain import Label, shown, storable
from tempa_api.services.trail_commits import PullCommits

router = APIRouter(prefix="/v1/decision-trails", tags=["decision trail"])

SETTING = providers.DECISION_TRAIL


def trail_error(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, TrailError)
    return JSONResponse({"detail": exc.message} | exc.extra, status_code=exc.status)


async def invalid_request(request: Request, exc: Exception) -> Response:
    """FastAPI's 422, which repeats the input: with half a character in it that answer cannot be sent."""
    assert isinstance(exc, RequestValidationError)
    try:
        return await request_validation_exception_handler(request, exc)
    except UnicodeEncodeError:
        return JSONResponse({"detail": shown(jsonable_encoder(exc.errors()))}, status_code=422)


def _refuse_plan(session: Session, settings: Settings, tenant: str) -> None:
    access = providers.active().entitlements.decision_trail(session, settings, tenant)
    if not access.allowed:
        raise HTTPException(403, access.refusal or "the decision trail is not included")


def node_with_trail(
    session: Session,
    settings: Settings,
    principal: Principal,
    repo: str,
    harness: str,
    now: datetime,
    root_only: bool,
) -> str | None:
    """The node the repo belongs to; 409 `trail_off` where it does not turn the decision trail on, 403 without
    the plan."""
    off = {"code": "trail_off"}
    access = providers.active().entitlements.decision_trail(session, settings, principal.tenant_id)
    if not access.allowed:
        raise TrailError(403, access.refusal or "the decision trail is not included", off)
    try:
        effective = effective_for(session, settings, principal, repo, harness, now, root_only)
    except NoLiveConfig as exc:
        raise HTTPException(409, str(exc)) from exc
    except NotAPerson as exc:
        raise HTTPException(403, str(exc)) from exc
    setting = effective.profile.settings.get(SETTING)
    if setting is None or setting.value is not True:
        raise TrailError(409, f"the decision trail is off for this repo's node ({effective.node})", off)
    return effective.node


@router.post("", status_code=201)
def upload_segment(
    body: Upload,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    root_only: RootOnlyDep = False,
) -> dict[str, Any]:
    """Store one segment of a pull request's decision trail (see the module docstring). 403 for anything but
    a device token and without the plan; 409 when the repo's node does not turn `decision_trail` on (the
    profile says so: nothing is captured then); 413 over `TEMPA_DECISION_TRAIL_MAX_UPLOAD_BYTES`."""
    if principal.via != "device":
        raise forbidden("decision trails are uploaded by the CLI with a device login (tempa login)")
    tenant = principal.tenant_id
    _refuse_plan(session, settings, tenant)
    if len(body.transcript.encode()) > settings.decision_trail_max_upload_bytes:
        raise HTTPException(
            413,
            f"one upload carries at most {settings.decision_trail_max_upload_bytes} bytes of transcript: "
            "split it into several segments",
        )
    now = datetime.now(UTC)
    node = node_with_trail(session, settings, principal, body.repo, body.harness, now, root_only)
    stored = trails.store(
        session,
        tenant=tenant,
        actor=principal.actor,
        user_id=principal.user_id,
        node=node,
        upload=body,
        now=now,
    )
    session.commit()
    if not stored.created:
        response.status_code = 200
    days = trails.retention_days(session, settings, tenant)
    return {
        "trail": trails.trail_json(session, stored.trail, days),
        "segment": trails.segment_json(stored.segment),
        "created": stored.created,
    }


@router.post("/commits", status_code=201)
def upload_pull_commits(
    body: PullCommits,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    root_only: RootOnlyDep = False,
) -> dict[str, Any]:
    """Report the commits of a pull request this person's session is in the trail of (`commits`), or the ones
    it was merged as (`merged`). 201, or 200 when that was known. 403 for anything but a device token and
    without the plan; 409 `trail_off`, or `unknown_trail` without a segment of this person."""
    if principal.via != "device":
        raise forbidden("commits are reported by the CLI with a device login (tempa login)")
    now = datetime.now(UTC)
    node_with_trail(session, settings, principal, body.repo, body.harness, now, root_only)
    created = trail_commits.store_pull_commits(
        session, tenant=principal.tenant_id, actor=principal.actor, upload=body, now=now
    )
    session.commit()
    if not created:
        response.status_code = 200
    return {"pr_number": body.pr_number, "created": created}


def reader(
    principal: Principal,
    session: Session,
    settings: Settings,
    what: str,
    target: str | None,
) -> None:
    """Auditors and platform owners of the whole tenant only, and never a device token: a refusal is
    audited too, then 403. Without the plan: 403 with its message."""
    tenant = principal.tenant_id
    refused: HTTPException | None = None
    if principal.withheld(Permission.DECISION_TRAIL_READ):
        refused = device_withheld(Permission.DECISION_TRAIL_READ)
    elif not principal.can(Permission.DECISION_TRAIL_READ, (tenant,)):
        refused = forbidden("only auditors and platform owners of the whole tenant read decision trails")
    if refused is not None:
        audit.record(
            session,
            tenant_id=tenant,
            actor=principal.actor,
            action=audit.Action.DECISION_TRAIL_READ,
            target=storable(target),
            details={"what": what, "refused": True},
        )
        session.commit()
        raise refused
    _refuse_plan(session, settings, tenant)


def audit_read(principal: Principal, session: Session, target: str | None, details: dict[str, Any]) -> None:
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.DECISION_TRAIL_READ,
        target=target,
        details=details,
    )
    session.commit()


@router.get("")
def list_trails(
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    repo: Annotated[Label, Query(max_length=500)] = None,
    pr_number: Annotated[int | None, Query(gt=0)] = None,
    work_item: Annotated[Label, Query(max_length=300)] = None,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=trails.MAX_LIST)] = 50,
) -> dict[str, Any]:
    """The tenant's decision trails, newest activity first: metadata only (never a transcript), `total`
    counted on the server, `next_before` for the next page. Audited."""
    reader(principal, session, settings, "list", None)
    tenant = principal.tenant_id
    filters = trails.Filters(repo, pr_number, work_item, before, limit)
    rows, total = trails.listing(session, tenant, filters)
    days = trails.retention_days(session, settings, tenant)
    asked = {"repo": repo, "pr_number": pr_number, "work_item": work_item}
    audit_read(
        principal, session, None, {"what": "list", "count": len(rows)} | {k: v for k, v in asked.items() if v}
    )
    return {
        "trails": [trails.trail_json(session, row, days) for row in rows],
        "total": total,
        "next_before": rows[-1].updated_at.isoformat() if len(rows) == limit else None,
        "retention_days": days,
    }


@router.get("/by-commit/{sha}")
def get_by_commit(
    sha: Annotated[str, Path(pattern=r"^[0-9a-fA-F]{7,64}$")],
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    repo: Annotated[Label, Query(max_length=500)] = None,
) -> dict[str, Any]:
    """The commits whose id starts with `sha`, each with the sessions it is linked to (and how that was
    established) and its pull requests. An empty list: no session and no pull request names it. Audited."""
    wanted = sha.lower()
    reader(principal, session, settings, "commit", wanted)
    found = trail_commits.find(session, principal.tenant_id, wanted, repo, datetime.now(UTC))
    details = {"what": "commit", "count": len(found)} | ({"repo": repo} if repo else {})
    audit_read(principal, session, wanted, details)
    return {"commits": found}


@router.get("/{trail_id}")
def get_trail(
    trail_id: str, principal: PrincipalDep, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """One trail's metadata with its segments (sizes, hashes, `has_content`), whether its hash chain verifies
    (`verification`), and the pull request's commits with their sessions. Never the transcript. Audited."""
    reader(principal, session, settings, "detail", trail_id)
    trail = trails.get(session, principal.tenant_id, trail_id)
    rows = trails.segments(session, trail, content=True)
    days = trails.retention_days(session, settings, principal.tenant_id)
    answer = trails.trail_json(session, trail, days) | {
        "segment_list": [trails.segment_json(row) for row in rows],
        "verification": trails.verify(rows).json(),
        "commits": trail_commits.pull_request_commits(session, trail, datetime.now(UTC)),
    }
    audit_read(
        principal,
        session,
        str(trail.id),
        {"what": "detail", "repo": trail.repo, "pr_number": trail.pr_number},
    )
    return answer


@router.get("/{trail_id}/content", response_model=None)
def get_trail_content(
    trail_id: str,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    format: Literal["json", "jsonl"] = "json",  # noqa: A002 - the query parameter's name
) -> dict[str, Any] | Response:
    """The trail's transcript, redacted as stored: `json` (default) is the export, the trail's metadata, the
    chain check and every segment with its records parsed; `jsonl` the transcript lines as a download.
    Audited."""
    reader(principal, session, settings, "content", trail_id)
    trail = trails.get(session, principal.tenant_id, trail_id)
    rows = trails.segments(session, trail, content=True)
    days = trails.retention_days(session, settings, principal.tenant_id)
    details = {"what": "content", "format": format, "repo": trail.repo, "pr_number": trail.pr_number}
    audit_read(principal, session, str(trail.id), details)
    if format == "jsonl":
        name = f"decision-trail-{trail.repo.rsplit('/', 1)[-1]}-{trail.pr_number}.jsonl"
        return Response(
            trails.jsonl(rows),
            media_type="application/x-ndjson; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )
    return trails.trail_json(session, trail, days) | {
        "verification": trails.verify(rows).json(),
        "segment_list": [trails.segment_json(row) | {"records": trails.entries(row)} for row in rows],
    }
