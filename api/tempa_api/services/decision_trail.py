"""Decision trails (#678, docs/telemetry.md "Decision trail"): the agent's complete history per pull request.

**One record per (tenant, repo, pull request)** (`decision_trails`), its transcript in segments
(`decision_trail_segments`): the CLI uploads the session's transcript when the agent creates the pull request,
and the part since then when it pushes to the pull request's branch again. Each segment is the redacted JSONL,
gzip-compressed, with its sha256, and `prev_hash` and `hash`: a hash chain per trail like the audit log's, so
a changed, removed or re-ordered segment shows (`verify`). Segments are never updated (a trigger refuses it).

**Redaction twice.** The CLI redacts before it uploads; `store` redacts again with `tempa_api.redaction`
before anything is written, so no secret reaches storage even from a CLI that missed one.

**Postgres, not object storage** (for now): the bytes stay out of every list and detail answer (`has_content`,
size and hash; the transcript only through `content`). Moving them to encrypted object storage is a
follow-up.

**Retention** is the tenant's `decision_trail_retention_days` (default 365, 183 to 2555), counted from a
trail's last segment; `purge_everywhere` deletes what is older and audits it.
"""

import asyncio
import gzip
import hashlib
import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker, undefer

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import DecisionTrail, DecisionTrailSegment, User
from tempa_api.db.rls import bind_tenant
from tempa_api.profile import normalize_remote
from tempa_api.redaction import redact_jsonl
from tempa_api.services import tenant_settings
from tempa_api.services.telemetry_retention import tenants_to_purge

log = logging.getLogger(__name__)

GENESIS = "0" * 64
PURGE_ACTOR = "tempa:decision-trail-purge"
MAX_LIST = 100
_CHAIN_LOCK = 7_402_678
"""With the pull request's hash, serialises the writers of one trail so its chain never forks."""

Trigger = Literal["pull_request", "push"]


class TrailError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class Upload(BaseModel):
    """`POST /v1/decision-trails`: one segment of a pull request's decision trail, from the CLI."""

    model_config = ConfigDict(extra="forbid")

    repo: str = Field(min_length=1, max_length=500, description="the repo's remote, as the profile names it")
    pr_number: int = Field(gt=0, lt=1_000_000_000)
    pr_url: str = Field(min_length=9, max_length=500, pattern=r"^https://\S+$")
    branch: str | None = Field(default=None, max_length=300)
    head_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,64}$")
    work_item: str | None = Field(default=None, max_length=300, description="the session's work item key")
    session_id: str = Field(min_length=1, max_length=200)
    harness: str = Field(pattern=r"^[a-z][a-z0-9-]{1,31}$")
    profile_version: str | None = Field(default=None, max_length=200)
    trigger: Trigger
    transcript: str = Field(min_length=1, description="the transcript lines (JSONL), redacted by the CLI")
    redactions: int = Field(default=0, ge=0, le=10_000_000, description="what the CLI redacted, counted")


CHAINED_FIELDS = (
    "trail_id",
    "seq",
    "trigger",
    "session_id",
    "harness",
    "profile_version",
    "head_sha",
    "entries",
    "size_bytes",
    "redactions",
    "content_sha256",
    "created_by",
    "created_at",
)
"""What a segment's hash covers, after `prev_hash`; the content through its sha256."""


def chained_fields(segment: DecisionTrailSegment) -> dict[str, Any]:
    return {
        "trail_id": str(segment.trail_id),
        "seq": segment.seq,
        "trigger": segment.trigger,
        "session_id": segment.session_id,
        "harness": segment.harness,
        "profile_version": segment.profile_version,
        "head_sha": segment.head_sha,
        "entries": segment.entries,
        "size_bytes": segment.size_bytes,
        "redactions": segment.redactions,
        "content_sha256": segment.content_sha256,
        "created_by": segment.created_by,
        "created_at": segment.created_at.astimezone(UTC).isoformat(),
    }


def digest(prev_hash: str, fields: dict[str, Any]) -> str:
    """sha256 of the previous hash and the canonical JSON of the chained fields. Pure."""
    canonical = json.dumps(
        {k: fields.get(k) for k in CHAINED_FIELDS}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256((prev_hash + canonical).encode()).hexdigest()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compress(text_: str) -> bytes:
    """gzip, without a timestamp, so the same transcript compresses to the same bytes."""
    return gzip.compress(text_.encode(), mtime=0)


def decompress(data: bytes) -> str:
    return gzip.decompress(data).decode()


# --- storing ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stored:
    trail: DecisionTrail
    segment: DecisionTrailSegment
    created: bool
    """False when the same content was stored for this trail before (a retried upload)."""


def repo_key(repo: str) -> str:
    """The repo as the profile and the work board name it (`github.com/org/repo`)."""
    return normalize_remote(repo) or repo.strip().lower()


def _lock(session: Session, tenant: str, repo: str, pr_number: int) -> None:
    session.execute(
        text("SELECT pg_advisory_xact_lock(:k, hashtext(:t))"),
        {"k": _CHAIN_LOCK, "t": f"{tenant}\n{repo}\n{pr_number}"},
    )


def _trail(
    session: Session, tenant: str, repo: str, upload: Upload, user_id: uuid.UUID | None, node: str | None
) -> DecisionTrail:
    """The pull request's trail, created on its first segment."""
    trail = session.scalar(
        select(DecisionTrail)
        .where(
            DecisionTrail.tenant_id == tenant,
            DecisionTrail.repo == repo,
            DecisionTrail.pr_number == upload.pr_number,
        )
        .with_for_update()
    )
    if trail is not None:
        return trail
    trail = DecisionTrail(
        tenant_id=tenant,
        repo=repo,
        pr_number=upload.pr_number,
        pr_url=upload.pr_url,
        branch=upload.branch,
        work_item=upload.work_item,
        node=node,
        harness=upload.harness,
        user_id=user_id,
        segments=0,
        size_bytes=0,
    )
    session.add(trail)
    session.flush()
    return trail


def store(
    session: Session,
    *,
    tenant: str,
    actor: str,
    user_id: uuid.UUID | None,
    node: str | None,
    upload: Upload,
    now: datetime,
) -> Stored:
    """Redact `upload`'s transcript again and append it to its pull request's trail as the next segment,
    chained to the last one, and audit it. The same content again for the same trail stores nothing and
    answers the segment it has (idempotent). Not committed."""
    redacted = redact_jsonl(upload.transcript)
    if redacted.entries == 0:
        raise TrailError(422, "the transcript has no lines")
    repo = repo_key(upload.repo)
    _lock(session, tenant, repo, upload.pr_number)
    trail = _trail(session, tenant, repo, upload, user_id, node)
    data = redacted.text.encode()
    content_sha = sha256(data)
    existing = session.scalar(
        select(DecisionTrailSegment).where(
            DecisionTrailSegment.trail_id == trail.id, DecisionTrailSegment.content_sha256 == content_sha
        )
    )
    if existing is not None:
        return Stored(trail, existing, False)
    last = session.scalar(
        select(DecisionTrailSegment)
        .where(DecisionTrailSegment.trail_id == trail.id)
        .order_by(DecisionTrailSegment.seq.desc())
        .limit(1)
    )
    segment = DecisionTrailSegment(
        tenant_id=tenant,
        trail_id=trail.id,
        seq=(last.seq if last else 0) + 1,
        trigger=upload.trigger,
        session_id=upload.session_id,
        harness=upload.harness,
        profile_version=upload.profile_version,
        head_sha=upload.head_sha,
        entries=redacted.entries,
        size_bytes=len(data),
        redactions=upload.redactions + redacted.redactions,
        content=compress(redacted.text),
        content_sha256=content_sha,
        prev_hash=last.hash if last else GENESIS,
        created_by=actor,
        created_at=now,
    )
    segment.hash = digest(segment.prev_hash, chained_fields(segment))
    session.add(segment)
    trail.segments = segment.seq
    trail.size_bytes = trail.size_bytes + len(data)
    trail.updated_at = now
    trail.work_item = trail.work_item or upload.work_item
    trail.branch = trail.branch or upload.branch
    session.flush()
    audit.record(
        session,
        tenant_id=tenant,
        actor=actor,
        action=audit.Action.DECISION_TRAIL_CAPTURE,
        target=str(trail.id),
        details={
            "repo": repo,
            "pr_number": trail.pr_number,
            "seq": segment.seq,
            "trigger": segment.trigger,
            "session_id": segment.session_id,
            "size_bytes": segment.size_bytes,
            "redactions": segment.redactions,
        },
    )
    return Stored(trail, segment, True)


# --- reading ------------------------------------------------------------------------------------------------


def retention_days(session: Session, settings: Settings, tenant: str) -> int:
    return tenant_settings.load(session, settings, tenant).decision_trail_retention_days


def trail_json(session: Session, trail: DecisionTrail, retention: int) -> dict[str, Any]:
    """A trail's metadata, never its transcript."""
    by = session.scalar(select(User.email).where(User.id == trail.user_id)) if trail.user_id else None
    return {
        "id": str(trail.id),
        "repo": trail.repo,
        "pr_number": trail.pr_number,
        "pr_url": trail.pr_url,
        "branch": trail.branch,
        "work_item": trail.work_item,
        "node": trail.node,
        "harness": trail.harness,
        "captured_by": by,
        "segments": trail.segments,
        "size_bytes": trail.size_bytes,
        "has_content": trail.segments > 0,
        "created_at": trail.created_at.isoformat(),
        "updated_at": trail.updated_at.isoformat(),
        "retain_until": (trail.updated_at + timedelta(days=retention)).isoformat(),
    }


def segment_json(segment: DecisionTrailSegment) -> dict[str, Any]:
    """A segment's metadata: `has_content`, the size and the hashes; never the bytes."""
    return {
        "seq": segment.seq,
        "trigger": segment.trigger,
        "session_id": segment.session_id,
        "harness": segment.harness,
        "profile_version": segment.profile_version,
        "head_sha": segment.head_sha,
        "entries": segment.entries,
        "size_bytes": segment.size_bytes,
        "redactions": segment.redactions,
        "content_sha256": segment.content_sha256,
        "prev_hash": segment.prev_hash,
        "hash": segment.hash,
        "has_content": True,
        "created_by": segment.created_by,
        "created_at": segment.created_at.isoformat(),
    }


def get(session: Session, tenant: str, trail_id: str) -> DecisionTrail:
    try:
        key = uuid.UUID(trail_id)
    except ValueError:
        raise TrailError(404, "no such decision trail") from None
    trail = session.scalar(
        select(DecisionTrail).where(DecisionTrail.tenant_id == tenant, DecisionTrail.id == key)
    )
    if trail is None:
        raise TrailError(404, "no such decision trail")
    return trail


def segments(session: Session, trail: DecisionTrail, *, content: bool = False) -> list[DecisionTrailSegment]:
    query = (
        select(DecisionTrailSegment)
        .where(DecisionTrailSegment.trail_id == trail.id)
        .order_by(DecisionTrailSegment.seq)
    )
    if content:
        query = query.options(undefer(DecisionTrailSegment.content))
    return list(session.scalars(query))


@dataclass(frozen=True)
class Verification:
    ok: bool
    checked: int
    broken_at: int | None = None
    """The first segment (its `seq`) that does not continue the chain."""
    reason: str | None = None

    def json(self) -> dict[str, Any]:
        return {"ok": self.ok, "checked": self.checked, "broken_at": self.broken_at, "reason": self.reason}


def verify(rows: Sequence[DecisionTrailSegment]) -> Verification:
    """Recompute the chain over a trail's segments in order, each segment's content hash included: an edited,
    removed or re-ordered segment breaks it from there on. The segments must have their content loaded."""
    expected = GENESIS
    for checked, segment in enumerate(rows):
        reason = None
        if segment.seq != checked + 1:
            reason = "a segment is missing before this one"
        elif segment.prev_hash != expected:
            reason = "prev_hash does not match the previous segment"
        elif digest(expected, chained_fields(segment)) != segment.hash:
            reason = "the segment's fields do not match its hash"
        elif sha256(gzip.decompress(segment.content)) != segment.content_sha256:
            reason = "the segment's content does not match its hash"
        if reason:
            return Verification(False, checked, segment.seq, reason)
        expected = segment.hash
    return Verification(True, len(rows))


def entries(segment: DecisionTrailSegment) -> list[Any]:
    """The segment's transcript records, parsed (a line that is not JSON as `{"text": line}`)."""
    out: list[Any] = []
    for line in decompress(segment.content).splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append({"text": line})
    return out


def jsonl(rows: Sequence[DecisionTrailSegment]) -> str:
    """The whole transcript as one JSONL text, segments in order."""
    return "".join(decompress(segment.content) for segment in rows)


@dataclass(frozen=True)
class Filters:
    repo: str | None = None
    pr_number: int | None = None
    work_item: str | None = None
    before: datetime | None = None
    limit: int = 50


def listing(session: Session, tenant: str, filters: Filters) -> tuple[list[DecisionTrail], int]:
    """The tenant's trails matching `filters`, newest activity first (a page of at most `limit`, older than
    `before`), and how many match in all."""
    conditions = [DecisionTrail.tenant_id == tenant]
    if filters.repo:
        conditions.append(DecisionTrail.repo == repo_key(filters.repo))
    if filters.pr_number is not None:
        conditions.append(DecisionTrail.pr_number == filters.pr_number)
    if filters.work_item:
        conditions.append(DecisionTrail.work_item == filters.work_item)
    total = int(session.scalar(select(func.count()).select_from(DecisionTrail).where(*conditions)) or 0)
    if filters.before is not None:
        conditions.append(DecisionTrail.updated_at < filters.before)
    rows = session.scalars(
        select(DecisionTrail)
        .where(*conditions)
        .order_by(DecisionTrail.updated_at.desc(), DecisionTrail.id)
        .limit(min(max(filters.limit, 1), MAX_LIST))
    )
    return list(rows), total


# --- the retention purge ------------------------------------------------------------------------------------


def expired(session: Session, tenant: str, days: int, now: datetime) -> list[DecisionTrail]:
    cutoff = now - timedelta(days=days)
    return list(
        session.scalars(
            select(DecisionTrail)
            .where(DecisionTrail.tenant_id == tenant, DecisionTrail.updated_at < cutoff)
            .order_by(DecisionTrail.updated_at)
        )
    )


def purge_tenant(session: Session, settings: Settings, tenant: str, now: datetime) -> list[dict[str, Any]]:
    """Delete the tenant's trails whose last segment is older than its retention, with their segments, and
    audit what went (ids, repos and pull requests). Commits. Returns what was deleted."""
    days = retention_days(session, settings, tenant)
    gone = expired(session, tenant, days, now)
    if not gone:
        session.commit()
        return []
    ids = [trail.id for trail in gone]
    trails = [{"id": str(t.id), "repo": t.repo, "pr_number": t.pr_number} for t in gone]
    session.execute(delete(DecisionTrailSegment).where(DecisionTrailSegment.trail_id.in_(ids)))
    session.execute(delete(DecisionTrail).where(DecisionTrail.id.in_(ids)))
    audit.record(
        session,
        tenant_id=tenant,
        actor=PURGE_ACTOR,
        action=audit.Action.DECISION_TRAIL_PURGE,
        target=tenant,
        channel="job",
        details={"retention_days": days, "trails": trails},
    )
    session.commit()
    return trails


def purge_everywhere(settings: Settings, now: datetime | None = None) -> dict[str, int]:
    """One run over every tenant that is not being deleted, each in a session bound to it. One tenant's
    failure is logged and the run goes on. Returns the trails deleted per tenant (only where any were)."""
    at = now or datetime.now(UTC)
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    with factory() as session:
        tenants = tenants_to_purge(session)
        session.commit()
    deleted: dict[str, int] = {}
    for tenant in tenants:
        with factory() as session:
            bind_tenant(session, tenant)
            try:
                gone = purge_tenant(session, settings, tenant, at)
            except SQLAlchemyError:
                session.rollback()
                log.warning("decision trail purge of tenant %s failed", tenant, exc_info=True)
                continue
        if gone:
            deleted[tenant] = len(gone)
    return deleted


async def purge_loop(settings: Settings, first_delay: float = 900.0) -> None:
    """Every `decision_trail_purge_hours`, one purge over every tenant (`purge_everywhere`)."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            await asyncio.to_thread(purge_everywhere, settings)
        except Exception:
            log.exception("the decision trail purge failed")
        await asyncio.sleep(max(3600.0, settings.decision_trail_purge_hours * 3600.0))
