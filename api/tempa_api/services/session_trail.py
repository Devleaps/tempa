"""Session trails (docs/telemetry.md "Decision trail"): the transcript of every agent session, a part per
turn.

**One record per (tenant, person, session id)** (`decision_trail_sessions`), its transcript in numbered parts
(`decision_trail_session_parts`). The CLI numbers them (`seq`, from 1) and keeps each until this service has
confirmed it, so a part may arrive twice (stored once), late or out of order. A part is `content` (redacted
JSONL), a `gap` (something is not there, with the reason) or an `end` (the session ended).

**The hash chain follows the order of arrival** (`position`), not `seq`: a part that arrives late is chained
after the ones before it, and nothing stored ever changes. `seq` is one of the chained fields. Reading sorts
by `seq`.

**Completeness is derived** (`completeness`), never stored and never assumed: `complete` only when the last
part is the session's end and every part before it is there without a gap.

**Retention.** A session that belongs to a pull request, or is linked to a commit, is kept as long as the
pull request trails (`decision_trail_retention_days`), any other for the shorter
`decision_trail_unlinked_retention_days`, both counted from the last part's arrival.
"""

import json
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.orm import Session, undefer

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import (
    DecisionTrail,
    DecisionTrailSegment,
    DecisionTrailSession,
    DecisionTrailSessionPart,
    User,
)
from tempa_api.redaction import redact_jsonl
from tempa_api.services import tenant_settings
from tempa_api.services.trail_chain import (
    GENESIS,
    Label,
    Name,
    TrailError,
    Transcript,
    Verification,
    compress,
    decompress,
    digest,
    records,
    repo_key,
    sha256,
)

PURGE_ACTOR = "tempa:decision-trail-purge"
MAX_LIST = 100
MAX_MISSING_RANGES = 100
"""How many ranges of missing part numbers one answer lists."""
PAGE_BYTES = 8 * 1024 * 1024
"""One page of a session's records stops after this much transcript (at least one part)."""
PURGE_BATCH = 500
QUIET_DAYS = 7
"""A session without an end marker counts as in progress until this many days after its last part."""
_LOCK = 7_402_828
"""With the session id's hash, serialises the writers of one session, and a pull request's link to it."""

Kind = Literal["content", "gap", "end"]
Completeness = Literal["complete", "incomplete", "in_progress"]


class Part(BaseModel):
    """`POST /v1/session-trails`: one part of a session's trail, from the CLI."""

    model_config = ConfigDict(extra="forbid")

    session_id: Name = Field(min_length=1, max_length=200)
    seq: int = Field(gt=0, lt=1_000_000_000, description="the part's number in the session, from 1")
    kind: Kind = "content"
    harness: str = Field(pattern=r"^[a-z][a-z0-9-]{1,31}$")
    repo: Name | None = Field(default=None, min_length=1, max_length=500, description="null outside a repo")
    branch: Label = Field(default=None, max_length=300)
    head_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,64}$")
    work_item: Label = Field(default=None, max_length=300)
    profile_version: Label = Field(default=None, max_length=200)
    agent_id: Label = Field(default=None, max_length=200, description="the subagent whose file it is")
    agent_type: Label = Field(default=None, max_length=200)
    captured_at: datetime | None = None
    transcript: Transcript | None = Field(
        default=None, min_length=1, description="JSONL, redacted by the CLI"
    )
    redactions: int = Field(default=0, ge=0, le=10_000_000)
    reason: str | None = Field(default=None, pattern=r"^[a-z][a-z_]{1,31}$", description="of a gap or an end")
    replaces: bool = Field(
        default=False,
        description="a gap in the place of a part that may have arrived: when it did, that part stays",
    )
    lost_entries: int = Field(default=0, ge=0, le=1_000_000_000)
    lost_bytes: int = Field(default=0, ge=0, le=1_000_000_000_000)

    @model_validator(mode="after")
    def _fits_its_kind(self) -> "Part":
        if (self.kind == "content") != (self.transcript is not None):
            raise ValueError("a content part carries a transcript; a gap or an end does not")
        if self.kind == "gap" and self.reason is None:
            raise ValueError("a gap says why (reason)")
        return self


# --- the hash chain -----------------------------------------------------------------------------------------


def chained_fields(part: DecisionTrailSessionPart) -> dict[str, Any]:
    """What a part's hash covers, after `prev_hash`; the content through its sha256."""
    return {
        "trail_id": str(part.trail_id),
        "position": part.position,
        "seq": part.seq,
        "kind": part.kind,
        "reason": part.reason,
        "agent_id": part.agent_id,
        "agent_type": part.agent_type,
        "harness": part.harness,
        "repo": part.repo,
        "branch": part.branch,
        "head_sha": part.head_sha,
        "profile_version": part.profile_version,
        "entries": part.entries,
        "size_bytes": part.size_bytes,
        "redactions": part.redactions,
        "lost_bytes": part.lost_bytes,
        "content_sha256": part.content_sha256,
        "captured_at": part.captured_at.astimezone(UTC).isoformat() if part.captured_at else None,
        "created_by": part.created_by,
        "created_at": part.created_at.astimezone(UTC).isoformat(),
    }


def verify(trail: DecisionTrailSession, rows: Sequence[DecisionTrailSessionPart]) -> Verification:
    """Recompute the chain over a session's parts in the order they arrived, each part's content hash
    included: a changed or removed part breaks it. The parts must have their content loaded."""
    expected = GENESIS
    ordered = sorted(rows, key=lambda row: row.position)
    for checked, part in enumerate(ordered):
        reason = None
        if part.position != checked + 1:
            reason = "a part is missing before this one"
        elif part.prev_hash != expected:
            reason = "prev_hash does not match the previous part"
        elif digest(expected, chained_fields(part)) != part.hash:
            reason = "the part's fields do not match its hash"
        elif sha256(_content(part).encode()) != part.content_sha256:
            reason = "the part's content does not match its hash"
        if reason:
            return Verification(False, checked, part.seq, reason)
        expected = part.hash
    if len(ordered) != trail.parts:
        return Verification(False, len(ordered), None, "parts are missing at the end")
    return Verification(True, len(ordered))


def _content(part: DecisionTrailSessionPart) -> str:
    return decompress(part.content) if part.content is not None else ""


# --- storing ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stored:
    trail: DecisionTrailSession
    part: DecisionTrailSessionPart
    created: bool
    """False when this part was stored before (a retried upload)."""


def lock(session: Session, tenant: str, session_id: str) -> None:
    """One writer at a time per session, until the transaction ends."""
    session.execute(
        text("SELECT pg_advisory_xact_lock(:k, hashtext(:t))"), {"k": _LOCK, "t": f"{tenant}\n{session_id}"}
    )


def find(session: Session, tenant: str, user_id: uuid.UUID, session_id: str) -> DecisionTrailSession | None:
    """This person's trail of the session; another person's with the same session id is another trail."""
    return session.scalar(
        select(DecisionTrailSession).where(
            DecisionTrailSession.tenant_id == tenant,
            DecisionTrailSession.user_id == user_id,
            DecisionTrailSession.session_id == session_id,
        )
    )


def _has_pull_request(session: Session, tenant: str, actor: str, session_id: str) -> bool:
    """Whether this person uploaded a pull request trail's segment from the session."""
    return (
        session.scalar(
            select(DecisionTrailSegment.id)
            .where(
                DecisionTrailSegment.tenant_id == tenant,
                DecisionTrailSegment.session_id == session_id,
                DecisionTrailSegment.created_by == actor,
            )
            .limit(1)
        )
        is not None
    )


def link(session: Session, tenant: str, user_id: uuid.UUID | None, session_id: str, now: datetime) -> None:
    """A pull request trail got a segment of this person's session: from now on the session's trail is kept as
    long as pull request trails are. Without a trail yet, `store` finds the segment later. Not committed."""
    if user_id is None:
        return
    lock(session, tenant, session_id)
    session.execute(
        update(DecisionTrailSession)
        .where(
            DecisionTrailSession.tenant_id == tenant,
            DecisionTrailSession.user_id == user_id,
            DecisionTrailSession.session_id == session_id,
            DecisionTrailSession.linked_at.is_(None),
        )
        .values(linked_at=now)
    )


def _trail(
    session: Session, tenant: str, user_id: uuid.UUID, node: str | None, part: Part, now: datetime
) -> DecisionTrailSession:
    trail = find(session, tenant, user_id, part.session_id)
    if trail is not None:
        return trail
    trail = DecisionTrailSession(
        tenant_id=tenant,
        user_id=user_id,
        session_id=part.session_id,
        harness=part.harness,
        repo=repo_key(part.repo) if part.repo else None,
        branch=part.branch,
        work_item=part.work_item,
        node=node,
        last_seq=0,
        parts=0,
        gaps=0,
        size_bytes=0,
        created_at=now,
        updated_at=now,
    )
    session.add(trail)
    session.flush()
    return trail


def _same(existing: DecisionTrailSessionPart, part: Part, content_sha: str) -> bool:
    """Whether `part` is the stored one again. A gap that `replaces` a part which did arrive is answered
    with that part: the CLI dropped it without having seen the confirmation."""
    if part.replaces and part.kind == "gap":
        return True
    if existing.kind != part.kind or existing.content_sha256 != content_sha:
        return False
    if part.kind != "gap":
        return True
    return (existing.reason, existing.entries, existing.lost_bytes) == (
        part.reason,
        part.lost_entries,
        part.lost_bytes,
    )


def store(
    session: Session,
    *,
    tenant: str,
    actor: str,
    user_id: uuid.UUID,
    node: str | None,
    part: Part,
    now: datetime,
) -> Stored:
    """Redact `part` again and add it to its session's trail. The same part again stores nothing and answers
    the one that is there; other content under a number that is taken is refused (409 `seq_conflict` with the
    trail's `last_seq`), so nothing stored is ever overwritten. Not committed."""
    redacted = redact_jsonl(part.transcript) if part.transcript is not None else None
    if redacted is not None and redacted.entries == 0:
        raise TrailError(422, "the transcript has no lines")
    data = redacted.text.encode() if redacted else b""
    content_sha = sha256(data)
    lock(session, tenant, part.session_id)
    trail = _trail(session, tenant, user_id, node, part, now)
    existing = session.scalar(
        select(DecisionTrailSessionPart).where(
            DecisionTrailSessionPart.trail_id == trail.id, DecisionTrailSessionPart.seq == part.seq
        )
    )
    if existing is not None:
        if _same(existing, part, content_sha):
            return Stored(trail, existing, False)
        raise TrailError(
            409,
            f"part {part.seq} of this session is stored already, with other content",
            {"code": "seq_conflict", "last_seq": trail.last_seq},
        )
    last = session.scalar(
        select(DecisionTrailSessionPart)
        .where(DecisionTrailSessionPart.trail_id == trail.id)
        .order_by(DecisionTrailSessionPart.position.desc())
        .limit(1)
    )
    row = DecisionTrailSessionPart(
        tenant_id=tenant,
        trail_id=trail.id,
        position=(last.position if last else 0) + 1,
        seq=part.seq,
        kind=part.kind,
        reason=part.reason,
        agent_id=part.agent_id,
        agent_type=part.agent_type,
        harness=part.harness,
        repo=repo_key(part.repo) if part.repo else None,
        branch=part.branch,
        head_sha=part.head_sha,
        profile_version=part.profile_version,
        entries=redacted.entries if redacted else part.lost_entries,
        size_bytes=len(data),
        redactions=part.redactions + redacted.redactions if redacted else 0,
        lost_bytes=part.lost_bytes if part.kind == "gap" else 0,
        content=compress(redacted.text) if redacted else None,
        content_sha256=content_sha,
        captured_at=_aware(part.captured_at),
        prev_hash=last.hash if last else GENESIS,
        created_by=actor,
        created_at=now,
    )
    row.hash = digest(row.prev_hash, chained_fields(row))
    session.add(row)
    _count(trail, row, part, now)
    if trail.linked_at is None and _has_pull_request(session, tenant, actor, part.session_id):
        trail.linked_at = now
    session.flush()
    if row.position == 1 or row.kind == "gap":
        _audit_capture(session, trail, row, actor)
    return Stored(trail, row, True)


def _aware(at: datetime | None) -> datetime | None:
    return at.replace(tzinfo=UTC) if at is not None and at.tzinfo is None else at


def _count(trail: DecisionTrailSession, row: DecisionTrailSessionPart, part: Part, now: datetime) -> None:
    trail.last_seq = max(trail.last_seq, row.seq)
    trail.parts = row.position
    trail.gaps += row.kind == "gap"
    if row.kind == "end":
        trail.end_seq = max(trail.end_seq or 0, row.seq)
    trail.size_bytes += row.size_bytes
    trail.updated_at = now
    trail.repo = trail.repo or row.repo
    trail.branch = trail.branch or part.branch
    trail.work_item = trail.work_item or part.work_item


def _audit_capture(
    session: Session, trail: DecisionTrailSession, row: DecisionTrailSessionPart, actor: str
) -> None:
    """A session's first part and every gap are audited; the parts of each turn are not, they are the
    trail."""
    audit.record(
        session,
        tenant_id=trail.tenant_id,
        actor=actor,
        action=audit.Action.DECISION_TRAIL_CAPTURE,
        target=str(trail.id),
        details={
            "session_id": trail.session_id,
            "repo": trail.repo,
            "seq": row.seq,
            "kind": row.kind,
            "reason": row.reason,
            "size_bytes": row.size_bytes,
            "redactions": row.redactions,
        },
    )


# --- reading ------------------------------------------------------------------------------------------------


def completeness(trail: DecisionTrailSession, now: datetime) -> Completeness:
    """What the parts prove. A gap, or a number that never arrived, makes it incomplete (a part that is only
    late still completes it); a session that ended with everything there is complete; anything else is in
    progress, and incomplete once it has been quiet for `QUIET_DAYS` without an end."""
    if trail.gaps > 0 or trail.parts < trail.last_seq:
        return "incomplete"
    if trail.parts > 0 and trail.end_seq == trail.last_seq:
        return "complete"
    if now - trail.updated_at > timedelta(days=QUIET_DAYS):
        return "incomplete"
    return "in_progress"


def missing(rows: Sequence[DecisionTrailSessionPart]) -> list[list[int]]:
    """The part numbers that never arrived, as [first, last] ranges, at most `MAX_MISSING_RANGES`."""
    ranges: list[list[int]] = []
    expected = 1
    for seq in sorted(row.seq for row in rows):
        if seq > expected:
            ranges.append([expected, seq - 1])
        expected = seq + 1
    return ranges[:MAX_MISSING_RANGES]


@dataclass(frozen=True)
class Retention:
    linked: int
    unlinked: int

    def days(self, trail: DecisionTrailSession) -> int:
        return self.linked if trail.linked_at is not None else self.unlinked


def retention(session: Session, settings: Settings, tenant: str) -> Retention:
    """The two periods; a session without a pull request or commit is never kept longer than one with."""
    effective = tenant_settings.load(session, settings, tenant)
    linked = effective.decision_trail_retention_days
    return Retention(linked, min(effective.decision_trail_unlinked_retention_days, linked))


def pull_requests(session: Session, trail: DecisionTrailSession) -> list[dict[str, Any]]:
    """The pull request trails this person's session has a segment in."""
    by = _email(session, trail)
    if by is None:
        return []
    rows = session.execute(
        select(DecisionTrail.id, DecisionTrail.repo, DecisionTrail.pr_number, DecisionTrail.pr_url)
        .join(DecisionTrailSegment, DecisionTrailSegment.trail_id == DecisionTrail.id)
        .where(
            DecisionTrailSegment.tenant_id == trail.tenant_id,
            DecisionTrailSegment.session_id == trail.session_id,
            DecisionTrailSegment.created_by == by,
        )
        .distinct()
        .order_by(DecisionTrail.repo, DecisionTrail.pr_number)
    )
    return [
        {"trail_id": str(r.id), "repo": r.repo, "pr_number": r.pr_number, "pr_url": r.pr_url} for r in rows
    ]


def _email(session: Session, trail: DecisionTrailSession) -> str | None:
    return session.scalar(select(User.email).where(User.id == trail.user_id)) if trail.user_id else None


def trail_json(
    session: Session, trail: DecisionTrailSession, periods: Retention, now: datetime
) -> dict[str, Any]:
    """A session trail's metadata, never its transcript."""
    return {
        "id": str(trail.id),
        "session_id": trail.session_id,
        "harness": trail.harness,
        "repo": trail.repo,
        "branch": trail.branch,
        "work_item": trail.work_item,
        "node": trail.node,
        "captured_by": _email(session, trail),
        "status": completeness(trail, now),
        "ended": trail.end_seq is not None and trail.end_seq == trail.last_seq,
        "parts": trail.parts,
        "last_seq": trail.last_seq,
        "missing": trail.last_seq - trail.parts,
        "gaps": trail.gaps,
        "size_bytes": trail.size_bytes,
        "has_content": trail.size_bytes > 0,
        "linked": trail.linked_at is not None,
        "created_at": trail.created_at.isoformat(),
        "updated_at": trail.updated_at.isoformat(),
        "retain_until": (trail.updated_at + timedelta(days=periods.days(trail))).isoformat(),
    }


def part_json(part: DecisionTrailSessionPart) -> dict[str, Any]:
    """A part's metadata: never the bytes."""
    return {
        "seq": part.seq,
        "position": part.position,
        "kind": part.kind,
        "reason": part.reason,
        "agent_id": part.agent_id,
        "agent_type": part.agent_type,
        "harness": part.harness,
        "repo": part.repo,
        "branch": part.branch,
        "head_sha": part.head_sha,
        "profile_version": part.profile_version,
        "entries": part.entries,
        "size_bytes": part.size_bytes,
        "redactions": part.redactions,
        "lost_bytes": part.lost_bytes,
        "has_content": part.kind == "content",
        "content_sha256": part.content_sha256,
        "prev_hash": part.prev_hash,
        "hash": part.hash,
        "captured_at": part.captured_at.isoformat() if part.captured_at else None,
        "created_by": part.created_by,
        "created_at": part.created_at.isoformat(),
    }


def get(session: Session, tenant: str, trail_id: str) -> DecisionTrailSession:
    try:
        key = uuid.UUID(trail_id)
    except ValueError:
        raise TrailError(404, "no such session trail") from None
    trail = session.scalar(
        select(DecisionTrailSession).where(
            DecisionTrailSession.tenant_id == tenant, DecisionTrailSession.id == key
        )
    )
    if trail is None:
        raise TrailError(404, "no such session trail")
    return trail


def parts(
    session: Session, trail: DecisionTrailSession, *, content: bool = False
) -> list[DecisionTrailSessionPart]:
    """The session's parts in the order of the session."""
    query = (
        select(DecisionTrailSessionPart)
        .where(DecisionTrailSessionPart.trail_id == trail.id)
        .order_by(DecisionTrailSessionPart.seq)
    )
    if content:
        query = query.options(undefer(DecisionTrailSessionPart.content))
    return list(session.scalars(query))


def page(rows: Sequence[DecisionTrailSessionPart], after: int) -> tuple[list[dict[str, Any]], int | None]:
    """The parts after number `after` with their records, up to `PAGE_BYTES` of transcript, and the number
    to go on after (None: that was the last)."""
    out: list[dict[str, Any]] = []
    size = 0
    for row in rows:
        if row.seq <= after:
            continue
        if out and size + row.size_bytes > PAGE_BYTES:
            return out, int(out[-1]["seq"])
        size += row.size_bytes
        out.append(part_json(row) | {"records": records(_content(row))})
    return out, None


def jsonl(rows: Sequence[DecisionTrailSessionPart]) -> Iterator[str]:
    """The whole session as JSONL, parts in order; a gap is a line of its own (`{"tempa_gap": ...}`), so a
    download never looks complete when it is not."""
    expected = 1
    for row in rows:
        if row.seq > expected:
            yield _gap_line({"reason": "not_received", "parts": [expected, row.seq - 1]})
        expected = row.seq + 1
        if row.kind == "gap":
            yield _gap_line({"reason": row.reason, "entries": row.entries, "bytes": row.lost_bytes})
        elif row.kind == "content":
            yield _content(row)


def _gap_line(gap: dict[str, Any]) -> str:
    return json.dumps({"tempa_gap": gap}, separators=(",", ":")) + "\n"


@dataclass(frozen=True)
class Filters:
    repo: str | None = None
    session_id: str | None = None
    work_item: str | None = None
    before: datetime | None = None
    limit: int = 50


def listing(session: Session, tenant: str, filters: Filters) -> tuple[list[DecisionTrailSession], int]:
    """The tenant's session trails matching `filters`, newest activity first (a page of at most `limit`, older
    than `before`), and how many match in all."""
    conditions = [DecisionTrailSession.tenant_id == tenant]
    if filters.repo:
        conditions.append(DecisionTrailSession.repo == repo_key(filters.repo))
    if filters.session_id:
        conditions.append(DecisionTrailSession.session_id == filters.session_id)
    if filters.work_item:
        conditions.append(DecisionTrailSession.work_item == filters.work_item)
    counted = select(func.count()).select_from(DecisionTrailSession).where(*conditions)
    total = int(session.scalar(counted) or 0)
    if filters.before is not None:
        conditions.append(DecisionTrailSession.updated_at < filters.before)
    rows = session.scalars(
        select(DecisionTrailSession)
        .where(*conditions)
        .order_by(DecisionTrailSession.updated_at.desc(), DecisionTrailSession.id)
        .limit(min(max(filters.limit, 1), MAX_LIST))
    )
    return list(rows), total


# --- the retention purge ------------------------------------------------------------------------------------


def purge_tenant(session: Session, settings: Settings, tenant: str, now: datetime) -> int:
    """Delete the tenant's session trails past their retention, `PURGE_BATCH` at a time, each batch with its
    own audit entry (how many, and their ids). Commits. Returns how many were deleted."""
    periods = retention(session, settings, tenant)
    linked, unlinked = now - timedelta(days=periods.linked), now - timedelta(days=periods.unlinked)
    expired = or_(
        DecisionTrailSession.updated_at < linked,
        and_(DecisionTrailSession.linked_at.is_(None), DecisionTrailSession.updated_at < unlinked),
    )
    deleted = 0
    while True:
        # Locked, and checked again under the lock: a session that got a part or a link meanwhile stays.
        gone = session.execute(
            select(DecisionTrailSession.id, DecisionTrailSession.linked_at)
            .where(DecisionTrailSession.tenant_id == tenant, expired)
            .order_by(DecisionTrailSession.updated_at)
            .limit(PURGE_BATCH)
            .with_for_update()
        ).all()
        if not gone:
            session.commit()
            return deleted
        ids = [row.id for row in gone]
        session.execute(delete(DecisionTrailSessionPart).where(DecisionTrailSessionPart.trail_id.in_(ids)))
        session.execute(delete(DecisionTrailSession).where(DecisionTrailSession.id.in_(ids)))
        audit.record(
            session,
            tenant_id=tenant,
            actor=PURGE_ACTOR,
            action=audit.Action.DECISION_TRAIL_PURGE,
            target=tenant,
            channel="job",
            details={
                "retention_days": periods.linked,
                "unlinked_retention_days": periods.unlinked,
                "sessions": [str(key) for key in ids],
                "unlinked": sum(row.linked_at is None for row in gone),
            },
        )
        session.commit()
        deleted += len(ids)
