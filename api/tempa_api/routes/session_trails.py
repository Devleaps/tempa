"""Session trails (docs/telemetry.md "Decision trail"): the transcript of every agent session, a part per
turn.

- `POST /v1/session-trails`: a device (`tempa login`) stores one part of one of its person's sessions, for a
  repo whose node turns `decision_trail` on. 201, or 200 when that part was stored before; the answer names
  the `seq` it confirms, and only then the CLI forgets the part.
- `POST /v1/session-trails/commits`: a device links commits to one of its person's sessions.
- `GET /v1/session-trails`: the sessions' metadata and status, filtered by repo, session or work item.
- `GET /v1/session-trails/{id}`: one session's metadata, its parts, the missing numbers, its commits and the
  chain checks.
- `GET /v1/session-trails/{id}/timeline`: what happened in the session, entry by entry; `/timeline/{entry}`
  one entry with its original record.
- `GET /v1/session-trails/{id}/content`: the transcript, a page of parts as JSON, or `format=jsonl` (all of
  it, a download).

The reads are for the same people as the pull request trails', audited the same way
(`routes.decision_trails.reader`).
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from tempa_api import providers
from tempa_api.auth.deps import PrincipalDep, forbidden
from tempa_api.auth.principal import Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.decision_trails import ENTRY, SETTING, SHA, audit_read, node_with_trail, reader
from tempa_api.services import session_trail as trails
from tempa_api.services import trail_commits, trail_timeline
from tempa_api.services.profiles import NoLiveConfig, NotAPerson, RootOnlyDep, effective_for
from tempa_api.services.session_trail import Part
from tempa_api.services.trail_chain import Label, TrailError
from tempa_api.services.trail_commits import Links
from tempa_api.services.trail_entries import Kind

router = APIRouter(prefix="/v1/session-trails", tags=["decision trail"])

OFF = {"code": "trail_off"}
"""Tells the CLI to forget the content it kept: nothing may be captured here."""


def _node(
    session: Session, settings: Settings, principal: Principal, part: Part, now: datetime, root_only: bool
) -> str | None:
    """The node the part's repo belongs to; refused with `trail_off` where the trail is off. What says that
    content is missing, or that the session ended, carries none and is still taken for a session that has a
    trail: turning the trail off never hides a gap."""
    access = providers.active().entitlements.decision_trail(session, settings, principal.tenant_id)
    if not access.allowed:
        raise TrailError(403, access.refusal or "the decision trail is not included", OFF)
    try:
        effective = effective_for(session, settings, principal, part.repo, part.harness, now, root_only)
    except NoLiveConfig as exc:
        raise HTTPException(409, str(exc)) from exc
    except NotAPerson as exc:
        raise HTTPException(403, str(exc)) from exc
    setting = effective.profile.settings.get(SETTING)
    if setting is not None and setting.value is True:
        return effective.node
    known = principal.user_id is not None and trails.find(
        session, principal.tenant_id, principal.user_id, part.session_id
    )
    if part.kind == "content" or not known:
        raise TrailError(409, f"the decision trail is off for this repo's node ({effective.node})", OFF)
    return effective.node


@router.post("", status_code=201)
def upload_part(
    body: Part,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    root_only: RootOnlyDep = False,
) -> dict[str, Any]:
    """Store one part of a session's trail (see the module docstring). 403 for anything but a device token and
    without the plan; 409 `trail_off` when the repo's node does not turn `decision_trail` on, 409
    `seq_conflict` when the number is taken by other content; 413 over
    `TEMPA_DECISION_TRAIL_MAX_UPLOAD_BYTES`."""
    if principal.via != "device" or principal.user_id is None:
        raise forbidden("session trails are uploaded by the CLI with a device login (tempa login)")
    if (
        body.transcript is not None
        and len(body.transcript.encode()) > settings.decision_trail_max_upload_bytes
    ):
        raise HTTPException(
            413, f"one part carries at most {settings.decision_trail_max_upload_bytes} bytes of transcript"
        )
    now = datetime.now(UTC)
    node = _node(session, settings, principal, body, now, root_only)
    stored = trails.store(
        session,
        tenant=principal.tenant_id,
        actor=principal.actor,
        user_id=principal.user_id,
        node=node,
        part=body,
        now=now,
    )
    session.commit()
    if not stored.created:
        response.status_code = 200
    return {
        "session_id": stored.trail.session_id,
        "seq": stored.part.seq,
        "kind": stored.part.kind,
        "created": stored.created,
        "status": trails.completeness(stored.trail, now),
        "last_seq": stored.trail.last_seq,
    }


@router.post("/commits", status_code=201)
def upload_links(
    body: Links,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    root_only: RootOnlyDep = False,
) -> dict[str, Any]:
    """Link commits of one repo to one of this person's sessions. 201, or 200 when every link was there. 403
    for anything but a device token and without the plan; 409 `trail_off` when the commits' repo does not turn
    `decision_trail` on, 409 `unknown_trail` when nothing of the session has arrived yet."""
    if principal.via != "device" or principal.user_id is None:
        raise forbidden("commits are linked by the CLI with a device login (tempa login)")
    now = datetime.now(UTC)
    node_with_trail(session, settings, principal, body.repo, body.harness, now, root_only)
    created = trail_commits.store_links(
        session,
        tenant=principal.tenant_id,
        actor=principal.actor,
        user_id=principal.user_id,
        upload=body,
        now=now,
    )
    session.commit()
    if not created:
        response.status_code = 200
    return {"session_id": body.session_id, "created": created}


@router.get("")
def list_session_trails(
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    repo: Annotated[Label, Query(max_length=500)] = None,
    session_id: Annotated[Label, Query(max_length=200)] = None,
    work_item: Annotated[Label, Query(max_length=300)] = None,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=trails.MAX_LIST)] = 50,
) -> dict[str, Any]:
    """The tenant's session trails, newest activity first: metadata and status only (never a transcript),
    `total` counted on the server, `next_before` for the next page. Audited."""
    reader(principal, session, settings, "session_list", None)
    tenant = principal.tenant_id
    rows, total = trails.listing(session, tenant, trails.Filters(repo, session_id, work_item, before, limit))
    periods = trails.retention(session, settings, tenant)
    now = datetime.now(UTC)
    asked = {"repo": repo, "session_id": session_id, "work_item": work_item}
    details = {"what": "session_list", "count": len(rows)} | {k: v for k, v in asked.items() if v}
    answer = {
        "sessions": [trails.trail_json(session, row, periods, now) for row in rows],
        "total": total,
        "next_before": rows[-1].updated_at.isoformat() if len(rows) == limit else None,
        "retention_days": periods.linked,
        "unlinked_retention_days": periods.unlinked,
    }
    audit_read(principal, session, None, details)
    return answer


@router.get("/{trail_id}")
def get_session_trail(
    trail_id: str, principal: PrincipalDep, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """One session's metadata with its parts (sizes, hashes, gaps), the part numbers that never arrived, its
    pull requests, the commits it is linked to and whether the hash chains verify. Never the transcript.
    Audited."""
    reader(principal, session, settings, "session_detail", trail_id)
    trail = trails.get(session, principal.tenant_id, trail_id)
    rows = trails.parts(session, trail, content=True)
    links = trail_commits.links_of(session, trail.id)
    periods = trails.retention(session, settings, principal.tenant_id)
    answer = trails.trail_json(session, trail, periods, datetime.now(UTC)) | {
        "part_list": [trails.part_json(row) for row in rows],
        "missing_parts": trails.missing(rows),
        "pull_requests": trails.pull_requests(session, trail),
        "verification": trails.verify(trail, rows).json(),
        "commits": [trail_commits.link_json(link) for link in links],
        "commits_verification": trail_commits.verify(links).json(),
    }
    details = {"what": "session_detail", "session_id": trail.session_id, "repo": trail.repo}
    audit_read(principal, session, str(trail.id), details)
    return answer


@router.get("/{trail_id}/content", response_model=None)
def get_session_trail_content(
    trail_id: str,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    format: Literal["json", "jsonl"] = "json",  # noqa: A002 - the query parameter's name
    after: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any] | Response:
    """The session's transcript, redacted as stored: `json` (default) is a page of parts with their records
    parsed, from the part after `after` (`next_after` for the next page); `jsonl` every line as a download,
    with a line for each gap. Audited."""
    reader(principal, session, settings, "session_content", trail_id)
    trail = trails.get(session, principal.tenant_id, trail_id)
    rows = trails.parts(session, trail, content=True)
    periods = trails.retention(session, settings, principal.tenant_id)
    details = {
        "what": "session_content",
        "format": format,
        "session_id": trail.session_id,
        "repo": trail.repo,
    }
    if format == "jsonl":
        lines = trails.jsonl(rows)
        name = f"session-trail-{trail.id}.jsonl"
        # The parts are loaded; detached, so the audit entry's commit does not expire them.
        session.expunge_all()
        audit_read(principal, session, trail_id, details)
        return StreamingResponse(
            lines,
            media_type="application/x-ndjson; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )
    page, next_after = trails.page(rows, after)
    answer = trails.trail_json(session, trail, periods, datetime.now(UTC)) | {
        "verification": trails.verify(trail, rows).json(),
        "part_list": page,
        "next_after": next_after,
    }
    audit_read(principal, session, str(trail.id), details)
    return answer


@router.get("/{trail_id}/timeline")
def get_session_timeline(
    trail_id: str,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    kind: Annotated[list[Kind] | None, Query()] = None,
    commit: Annotated[str | None, Query(pattern=SHA)] = None,
    after: Annotated[int, Query(ge=0, le=100_000_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=trail_timeline.MAX_PAGE)] = 100,
) -> dict[str, Any]:
    """A page of the session's timeline, oldest first, as a pull request's (`GET
    /v1/decision-trails/{id}/timeline`): its own entries and the commits it is linked to. Audited."""
    reader(principal, session, settings, "session_timeline", trail_id)
    trail = trails.get(session, principal.tenant_id, trail_id)
    filters = trail_timeline.Filters(frozenset(kind or ()), None, commit, after, limit)
    timeline = trail_timeline.of_session(session, trail, datetime.now(UTC))
    answer = trail_timeline.page_json(timeline, filters)
    details = {"what": "session_timeline", "session_id": trail.session_id, "repo": trail.repo}
    audit_read(principal, session, str(trail.id), details)
    return answer


@router.get("/{trail_id}/timeline/{entry_id}")
def get_session_timeline_entry(
    trail_id: str,
    entry_id: Annotated[str, Path(pattern=ENTRY)],
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """One entry of the session's timeline in full, with the stored records it was read from. Audited."""
    reader(principal, session, settings, "session_timeline_entry", trail_id)
    trail = trails.get(session, principal.tenant_id, trail_id)
    answer = trail_timeline.open_entry(session, principal.tenant_id, trail, entry_id, datetime.now(UTC))
    details = {
        "what": "session_timeline_entry",
        "entry": entry_id,
        "session_id": trail.session_id,
        "repo": trail.repo,
    }
    audit_read(principal, session, str(trail.id), details)
    return answer
