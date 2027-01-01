"""From a commit to its sessions (docs/telemetry.md "From a commit to its sessions"): which commits an agent
session made, and which commits a pull request has.

**What is reported.** The developer's machine reports both, after the fact and from git's own records: a
session's links (`store_links`) and a pull request's commits (`store_pull_commits`). Nothing is stored in the
repo or in a commit message. A report is a statement of that machine, not a signature on the commit.

**What is derived.** A link is found by the commit's id, or by its patch id when the same change has another
id (a rebase elsewhere, the "update branch" button). A squash or merge commit leads to the sessions of the
pull request's commits. A commit without either is unlinked: nothing here guesses.

Both tables are append-only and hash-chained per trail, like the transcripts.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from tempa_api.db.models import (
    DecisionTrail,
    DecisionTrailCommit,
    DecisionTrailPullCommits,
    DecisionTrailSegment,
    DecisionTrailSession,
    User,
)
from tempa_api.services import decision_trail, session_trail
from tempa_api.services.trail_chain import GENESIS, Label, Name, TrailError, Verification, digest, repo_key
from tempa_api.services.trail_declarations import declaration_json, declarations_of

MAX_COMMITS = 250
"""The most commits one report carries."""
MAX_FOUND = 20
"""The most commits one search answers with (a short id can match several)."""

How = Literal["tool_call", "content", "same_change"]
MergeHow = Literal["merge", "squash", "rebase"]
Sha = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
_STRENGTH = {"tool_call": 0, "content": 1, "same_change": 2}
UNKNOWN = {"code": "unknown_trail"}
"""Tells the CLI that the trail itself has not arrived yet: try again later."""


class Link(BaseModel):
    """One commit a session is linked to."""

    model_config = ConfigDict(extra="forbid")

    sha: Sha
    how: How
    branch: Label = Field(default=None, max_length=300)
    source_sha: Sha | None = Field(default=None, description="of `same_change`: the commit with that change")
    patch_id: Sha | None = None
    files_matched: int | None = Field(default=None, ge=1, le=1_000_000)
    files_changed: int | None = Field(default=None, ge=1, le=1_000_000)
    committed_at: AwareDatetime | None = None
    part_seq: int | None = Field(
        default=None,
        ge=1,
        le=1_000_000_000,
        description="the session's last part when the link was made: the trail covers the commit once every "
        "part up to it is there",
    )

    @model_validator(mode="after")
    def _fits_its_way(self) -> "Link":
        if (self.how == "same_change") != (self.source_sha is not None):
            raise ValueError("only a link of the same change names its source commit")
        counted = self.files_matched is not None and self.files_changed is not None
        if (self.how == "content") != counted:
            raise ValueError("only a link by content counts files")
        if counted and (self.files_matched or 0) > (self.files_changed or 0):
            raise ValueError("more files match than the commit changed")
        return self


class Links(BaseModel):
    """`POST /v1/session-trails/commits`: commits of one repo that a session made, from the CLI."""

    model_config = ConfigDict(extra="forbid")

    session_id: Name = Field(min_length=1, max_length=200)
    harness: str = Field(pattern=r"^[a-z][a-z0-9-]{1,31}$")
    repo: Name = Field(min_length=1, max_length=500)
    commits: list[Link] = Field(min_length=1, max_length=MAX_COMMITS)


class PullCommit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sha: Sha
    patch_id: Sha | None = None
    merge: bool = False
    committed_at: AwareDatetime | None = None
    source_sha: Sha | None = Field(
        default=None, description="of a pull request merged by rebase: the commit on its branch"
    )


class PullCommits(BaseModel):
    """`POST /v1/decision-trails/commits`: the commits of a pull request, or the ones it was merged as."""

    model_config = ConfigDict(extra="forbid")

    repo: Name = Field(min_length=1, max_length=500)
    pr_number: int = Field(gt=0, lt=1_000_000_000)
    harness: str = Field(pattern=r"^[a-z][a-z0-9-]{1,31}$")
    kind: Literal["commits", "merged"] = "commits"
    head_sha: Sha
    base: Label = Field(default=None, max_length=300)
    how: MergeHow | None = None
    truncated: bool = False
    commits: list[PullCommit] = Field(max_length=MAX_COMMITS)

    @model_validator(mode="after")
    def _fits_its_kind(self) -> "PullCommits":
        if (self.kind == "merged") != (self.how is not None):
            raise ValueError("only a merge says how the pull request was merged")
        if self.kind == "merged" and not self.commits:
            raise ValueError("a merge names its commits")
        if self.how == "rebase" and any(commit.source_sha is None for commit in self.commits):
            raise ValueError("a commit merged by rebase names the commit it came from")
        return self


# --- the hash chains ----------------------------------------------------------------------------------------


def _at(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


def link_fields(link: DecisionTrailCommit) -> dict[str, Any]:
    """What a link's hash covers, after `prev_hash`."""
    return {
        "trail_id": str(link.trail_id),
        "position": link.position,
        "repo": link.repo,
        "sha": link.sha,
        "branch": link.branch,
        "how": link.how,
        "source_sha": link.source_sha,
        "patch_id": link.patch_id,
        "files_matched": link.files_matched,
        "files_changed": link.files_changed,
        "part_seq": link.part_seq,
        "committed_at": _at(link.committed_at),
        "created_by": link.created_by,
        "created_at": _at(link.created_at),
    }


def pull_fields(row: DecisionTrailPullCommits) -> dict[str, Any]:
    """What the hash of a report about a pull request covers, after `prev_hash`."""
    return {
        "trail_id": str(row.trail_id),
        "position": row.position,
        "kind": row.kind,
        "head_sha": row.head_sha,
        "base": row.base,
        "how": row.how,
        "truncated": row.truncated,
        "commits": row.commits,
        "created_by": row.created_by,
        "created_at": _at(row.created_at),
    }


def verify(rows: Sequence[DecisionTrailCommit | DecisionTrailPullCommits]) -> Verification:
    """Recompute a chain over rows in the order of `position`. Pure."""
    expected = GENESIS
    for checked, row in enumerate(rows):
        fields = link_fields(row) if isinstance(row, DecisionTrailCommit) else pull_fields(row)
        reason = None
        if row.position != checked + 1:
            reason = "a record is missing before this one"
        elif row.prev_hash != expected:
            reason = "prev_hash does not match the previous record"
        elif digest(expected, fields) != row.hash:
            reason = "the record's fields do not match its hash"
        if reason:
            return Verification(False, checked, row.position, reason)
        expected = row.hash
    return Verification(True, len(rows))


# --- storing ------------------------------------------------------------------------------------------------


def store_links(
    session: Session, *, tenant: str, actor: str, user_id: uuid.UUID, upload: Links, now: datetime
) -> int:
    """Add the links that are not there yet to this person's session, and keep that session as long as one
    with a pull request: what it made is in a repo. Returns how many were new. 409 `unknown_trail` when
    nothing of the session has arrived. Not committed."""
    session_trail.lock(session, tenant, upload.session_id)
    trail = session_trail.find(session, tenant, user_id, upload.session_id)
    if trail is None:
        raise TrailError(409, "this session has no trail yet", UNKNOWN)
    repo = repo_key(upload.repo)
    rows = links_of(session, trail.id)
    there = {(row.repo, row.sha, row.how) for row in rows}
    last = rows[-1] if rows else None
    created = 0
    for commit in upload.commits:
        if (repo, commit.sha, commit.how) in there:
            continue
        there.add((repo, commit.sha, commit.how))
        row = DecisionTrailCommit(
            tenant_id=tenant,
            trail_id=trail.id,
            position=(last.position if last else 0) + 1,
            repo=repo,
            **commit.model_dump(),
            prev_hash=last.hash if last else GENESIS,
            created_by=actor,
            created_at=now,
        )
        row.hash = digest(row.prev_hash, link_fields(row))
        session.add(row)
        last = row
        created += 1
    if trail.linked_at is None:
        trail.linked_at = now
    session.flush()
    return created


def _owns_segment(session: Session, trail: DecisionTrail, actor: str) -> bool:
    return (
        session.scalar(
            select(DecisionTrailSegment.id)
            .where(DecisionTrailSegment.trail_id == trail.id, DecisionTrailSegment.created_by == actor)
            .limit(1)
        )
        is not None
    )


def store_pull_commits(
    session: Session, *, tenant: str, actor: str, upload: PullCommits, now: datetime
) -> bool:
    """Add what is known now of the pull request's commits, unless the last report of that kind says the same.
    Only from someone whose session is in the pull request's trail (409 `unknown_trail` otherwise). Returns
    whether it was new. Not committed."""
    repo = repo_key(upload.repo)
    decision_trail.lock(session, tenant, repo, upload.pr_number)
    trail = session.scalar(
        select(DecisionTrail).where(
            DecisionTrail.tenant_id == tenant,
            DecisionTrail.repo == repo,
            DecisionTrail.pr_number == upload.pr_number,
        )
    )
    if trail is None or not _owns_segment(session, trail, actor):
        raise TrailError(409, "you have no trail of this pull request yet", UNKNOWN)
    rows = reports_of(session, trail.id)
    commits = [_commit_json(commit, upload.kind) for commit in upload.commits]
    before = next((row for row in reversed(rows) if row.kind == upload.kind), None)
    if before and (before.head_sha, before.how, before.commits) == (upload.head_sha, upload.how, commits):
        return False
    last = rows[-1] if rows else None
    row = DecisionTrailPullCommits(
        tenant_id=tenant,
        trail_id=trail.id,
        position=(last.position if last else 0) + 1,
        kind=upload.kind,
        head_sha=upload.head_sha,
        base=upload.base,
        how=upload.how,
        truncated=upload.truncated,
        commits=commits,
        prev_hash=last.hash if last else GENESIS,
        created_by=actor,
        created_at=now,
    )
    row.hash = digest(row.prev_hash, pull_fields(row))
    session.add(row)
    session.flush()
    return True


def _commit_json(commit: PullCommit, kind: str) -> dict[str, Any]:
    if kind == "merged":
        return {"sha": commit.sha, "source_sha": commit.source_sha}
    return {
        "sha": commit.sha,
        "patch_id": commit.patch_id,
        "merge": commit.merge,
        "committed_at": _at(commit.committed_at),
    }


# --- reading ------------------------------------------------------------------------------------------------


def links_of(session: Session, trail_id: uuid.UUID) -> list[DecisionTrailCommit]:
    query = select(DecisionTrailCommit).where(DecisionTrailCommit.trail_id == trail_id)
    return list(session.scalars(query.order_by(DecisionTrailCommit.position)))


def reports_of(session: Session, trail_id: uuid.UUID) -> list[DecisionTrailPullCommits]:
    query = select(DecisionTrailPullCommits).where(DecisionTrailPullCommits.trail_id == trail_id)
    return list(session.scalars(query.order_by(DecisionTrailPullCommits.position)))


def link_json(link: DecisionTrailCommit) -> dict[str, Any]:
    """A link as a session's page shows it, with its hash."""
    return {
        "repo": link.repo,
        "sha": link.sha,
        "branch": link.branch,
        "how": link.how,
        "source_sha": link.source_sha,
        "files_matched": link.files_matched,
        "files_changed": link.files_changed,
        "committed_at": _at(link.committed_at),
        "hash": link.hash,
    }


@dataclass(frozen=True)
class Change:
    """A commit as it is looked up: its id, and its patch id where that is known."""

    sha: str
    patch_id: str | None = None


@dataclass(frozen=True)
class Found:
    link: DecisionTrailCommit
    trail: DecisionTrailSession
    email: str | None


def _found(session: Session, tenant: str, repo: str, where: ColumnElement[bool]) -> list[Found]:
    rows = session.execute(
        select(DecisionTrailCommit, DecisionTrailSession, User.email)
        .join(DecisionTrailSession, DecisionTrailSession.id == DecisionTrailCommit.trail_id)
        .outerjoin(User, User.id == DecisionTrailSession.user_id)
        .where(DecisionTrailCommit.tenant_id == tenant, DecisionTrailCommit.repo == repo, where)
        .order_by(DecisionTrailCommit.id)
    )
    return [Found(link, trail, email) for link, trail, email in rows]


def _session_json(found: Found, sha: str, now: datetime) -> dict[str, Any]:
    link, trail = found.link, found.trail
    direct = link.sha == sha
    return {
        "trail_id": str(trail.id),
        "session_id": trail.session_id,
        "harness": trail.harness,
        "captured_by": found.email,
        "work_item": trail.work_item,
        "status": session_trail.completeness(trail, now),
        "how": link.how if direct else "same_change",
        "source_sha": link.source_sha if direct else link.sha,
        "files_matched": link.files_matched if direct else None,
        "files_changed": link.files_changed if direct else None,
    }


def links_to(session: Session, tenant: str, repo: str, changes: Iterable[Change]) -> dict[str, list[Found]]:
    """Per commit every link to it, or to another commit with the same change; an empty list when there is
    none."""
    wanted = list(changes)
    if not wanted:
        return {}
    patches = {change.patch_id for change in wanted if change.patch_id}
    where = or_(
        DecisionTrailCommit.sha.in_({change.sha for change in wanted}),
        DecisionTrailCommit.patch_id.in_(patches),
    )
    found = _found(session, tenant, repo, where)
    return {
        change.sha: [
            one
            for one in found
            if one.link.sha == change.sha
            or (change.patch_id is not None and one.link.patch_id == change.patch_id)
        ]
        for change in wanted
    }


def sessions_of(
    session: Session, tenant: str, repo: str, changes: Iterable[Change], now: datetime
) -> dict[str, list[dict[str, Any]]]:
    """Per commit the sessions it is linked to, each once with its strongest link; a commit that nothing
    links to has an empty list."""
    out: dict[str, list[dict[str, Any]]] = {}
    for sha, found in links_to(session, tenant, repo, changes).items():
        best: dict[uuid.UUID, dict[str, Any]] = {}
        for one in found:
            entry = _session_json(one, sha, now)
            known = best.get(one.trail.id)
            if known is None or _STRENGTH[entry["how"]] < _STRENGTH[known["how"]]:
                best[one.trail.id] = entry
        out[sha] = list(best.values())
    return out


def pull_request_commits(session: Session, trail: DecisionTrail, now: datetime) -> dict[str, Any]:
    """The pull request's commits as last reported, each with its sessions and a person's declaration, how
    many have no session, and what it was merged as. `reported` is false when no machine told
    which commits there are: then nothing is known."""
    rows = reports_of(session, trail.id)
    last = next((row for row in reversed(rows) if row.kind == "commits"), None)
    commits = last.commits if last else []
    changes = [Change(commit["sha"], commit["patch_id"]) for commit in commits]
    linked = sessions_of(session, trail.tenant_id, trail.repo, changes, now)
    declared = declarations_of(session, trail.tenant_id, trail.repo, [change.sha for change in changes])
    listed = [
        commit
        | {
            "sessions": linked.get(commit["sha"], []),
            "declaration": declaration_json(declared[commit["sha"]]) if commit["sha"] in declared else None,
        }
        for commit in commits
    ]
    return {
        "reported": last is not None,
        "head_sha": last.head_sha if last else None,
        "base": last.base if last else None,
        "truncated": last.truncated if last else False,
        "reported_at": _at(last.created_at) if last else None,
        "commits": listed,
        "unlinked": sum(not commit["sessions"] for commit in listed),
        "merged_as": [
            {"how": row.how, "sha": commit["sha"], "source_sha": commit["source_sha"]}
            for row in rows
            if row.kind == "merged"
            for commit in row.commits
        ],
        "verification": verify(rows).json(),
    }


@dataclass(frozen=True)
class _Report:
    trail: DecisionTrail
    row: DecisionTrailPullCommits
    commit: dict[str, Any]


def _reports_with(session: Session, tenant: str, repo: str | None, sha: str) -> list[_Report]:
    """The reports about pull requests that name a commit whose id starts with `sha`."""
    if len(sha) >= 40:
        named = DecisionTrailPullCommits.commits.contains([{"sha": sha}])
    else:
        listed = func.jsonb_array_elements(DecisionTrailPullCommits.commits).table_valued("value")
        named = (
            select(listed.c.value)
            .where(listed.c.value.op("->>")("sha").startswith(sha, autoescape=True))
            .correlate(DecisionTrailPullCommits)
            .exists()
        )
    query = (
        select(DecisionTrailPullCommits, DecisionTrail)
        .join(DecisionTrail, DecisionTrail.id == DecisionTrailPullCommits.trail_id)
        .where(DecisionTrailPullCommits.tenant_id == tenant, named)
        .order_by(DecisionTrailPullCommits.id)
    )
    if repo:
        query = query.where(DecisionTrail.repo == repo)
    return [
        _Report(trail, row, commit)
        for row, trail in session.execute(query)
        for commit in row.commits
        if commit["sha"].startswith(sha)
    ]


def _merged_from(session: Session, report: _Report) -> list[Change]:
    """The pull request's own commits that a commit it was merged as stands for."""
    rows = reports_of(session, report.trail.id)
    last = next((row for row in reversed(rows) if row.kind == "commits"), None)
    source = report.commit.get("source_sha")
    return [
        Change(commit["sha"], commit["patch_id"])
        for commit in (last.commits if last else [])
        if source is None or commit["sha"] == source
    ]


def find(session: Session, tenant: str, sha: str, repo: str | None, now: datetime) -> list[dict[str, Any]]:
    """Every commit whose id starts with `sha` that a session or a pull request names, with its sessions and
    its pull requests. A merged commit has the sessions of the commits it stands for."""
    key = repo_key(repo) if repo else None
    links = select(DecisionTrailCommit.repo, DecisionTrailCommit.sha, DecisionTrailCommit.patch_id).where(
        DecisionTrailCommit.tenant_id == tenant, DecisionTrailCommit.sha.startswith(sha, autoescape=True)
    )
    if key:
        links = links.where(DecisionTrailCommit.repo == key)
    patches: dict[tuple[str, str], str | None] = {}
    for row in session.execute(links):
        patches[(row.repo, row.sha)] = row.patch_id or patches.get((row.repo, row.sha))
    reports: dict[tuple[str, str], list[_Report]] = {}
    for report in _reports_with(session, tenant, key, sha):
        at = (report.trail.repo, report.commit["sha"])
        reports.setdefault(at, []).append(report)
        patches[at] = patches.get(at) or report.commit.get("patch_id")
    return [
        _commit_answer(session, tenant, at, patch_id, reports.get(at, []), now)
        for at, patch_id in sorted(patches.items())[:MAX_FOUND]
    ]


def _commit_answer(
    session: Session,
    tenant: str,
    at: tuple[str, str],
    patch_id: str | None,
    reports: list[_Report],
    now: datetime,
) -> dict[str, Any]:
    repo, sha = at
    direct = sessions_of(session, tenant, repo, [Change(sha, patch_id)], now)[sha]
    sessions = {one["trail_id"]: one for one in direct}
    pulls: dict[uuid.UUID, dict[str, Any]] = {}
    for report in reports:
        trail = report.trail
        role = report.row.how or "commit"
        pulls[trail.id] = {
            "trail_id": str(trail.id),
            "repo": trail.repo,
            "pr_number": trail.pr_number,
            "pr_url": trail.pr_url,
            "role": role,
        }
        if report.row.kind == "merged":
            stands_for = _merged_from(session, report)
            for found in sessions_of(session, tenant, repo, stands_for, now).values():
                for one in found:
                    sessions.setdefault(one["trail_id"], one)
    return {
        "repo": repo,
        "sha": sha,
        "linked": bool(sessions),
        "sessions": list(sessions.values()),
        "pull_requests": list(pulls.values()),
    }
