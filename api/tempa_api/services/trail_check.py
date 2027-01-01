"""The decision trail check (docs/trail-check.md): is every commit of a pull request accounted for?

A commit is accounted for when it is linked to a session whose trail is there up to that commit, or when a
person declared it. What follows from a commit that is not, the node's setting `decision_trail_check` decides:
`block` fails the check, `warn` only names the commit, `off` means no check.

`verdict` and `outcome` are pure. The rest reads what the developers' machines reported, stores what the check
said (`trail_check_results`, a row per change) and the declarations. Talking to the Git host is
`services.trail_check_sync`'s.
"""

import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.db.models import (
    DecisionTrail,
    DecisionTrailCommit,
    DecisionTrailSessionPart,
    TrailCheckPull,
    TrailCheckResult,
    TrailDeclaration,
)
from tempa_api.services import session_trail, trail_commits
from tempa_api.services.git_hosts import State
from tempa_api.services.trail_chain import Name, TrailError
from tempa_api.services.trail_commits import Change, Found, Sha
from tempa_api.services.trail_declarations import declaration_json, declarations_of

Value = Literal["block", "warn", "off"]
Outcome = Literal["trail", "declared", "arriving", "incomplete", "missing"]
"""What is known of one commit: its trail is there, a person declared it, its trail is still on its way, its
trail has a gap, or nothing links to it."""

GRACE = timedelta(minutes=15)
"""How long after a push a commit without a link may still get one: the developer's machine reports it after
the agent's turn."""
NAMED = 3
"""How many commits a status names; the page behind it lists them all."""
MAX_LISTED = 200
JOB = "tempa:decision-trail-check"
"""The audit log's actor for what the check saw on the Git host."""


# --- the rules (pure) ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Verdict:
    state: State
    description: str
    commits: dict[str, Outcome]


def outcome(links: Sequence[Outcome], *, declared: bool, fresh: bool) -> Outcome:
    """The best of what a commit's links say; a declaration counts only when no trail is complete."""
    if "trail" in links:
        return "trail"
    if declared:
        return "declared"
    if "arriving" in links or (not links and fresh):
        return "arriving"
    return "incomplete" if links else "missing"


def _named(commits: Sequence[str]) -> str:
    shown = ", ".join(sha[:8] for sha in commits[:NAMED])
    more = len(commits) - NAMED
    return f"{shown} and {more} more" if more > 0 else shown


def verdict(value: Value, commits: Mapping[str, Outcome], *, truncated: bool = False) -> Verdict:
    """What the check says about a pull request with these commits. `warn` always passes."""
    found = dict(commits)
    if value == "off":
        return Verdict("off", "The decision trail check is off for this repo", found)
    total = f"{len(found)} commit{'s' if len(found) != 1 else ''}"
    gaps = [sha for sha, what in found.items() if what in ("missing", "incomplete")]
    arriving = [sha for sha, what in found.items() if what == "arriving"]
    if truncated:
        state: State = "failed"
        text = f"More than {total}: too many to account for"
    elif gaps:
        state, text = "failed", f"{len(gaps)} of {total} not accounted for: {_named(gaps)}"
    elif arriving:
        state, text = "pending", f"Waiting for the trail of {len(arriving)} of {total}: {_named(arriving)}"
    else:
        declared = Counter(found.values())["declared"]
        state = "passed"
        text = f"{total} accounted for" + (f", {declared} by declaration" if declared else "")
    if value == "warn" and state != "passed":
        return Verdict("passed", f"Warning only. {text}", found)
    return Verdict(state, text, found)


# --- what is known of the commits ---------------------------------------------------------------------------


def _covered(session: Session, links: Sequence[DecisionTrailCommit]) -> dict[int, tuple[int, int]]:
    """Per link that names a part: how many parts up to that one are there, and how many of them are gaps."""
    wanted = [link.id for link in links if link.part_seq is not None]
    if not wanted:
        return {}
    part = DecisionTrailSessionPart
    rows = session.execute(
        select(DecisionTrailCommit.id, func.count(part.id), func.count(part.id).filter(part.kind == "gap"))
        .join(
            part,
            and_(part.trail_id == DecisionTrailCommit.trail_id, part.seq <= DecisionTrailCommit.part_seq),
        )
        .where(DecisionTrailCommit.id.in_(wanted))
        .group_by(DecisionTrailCommit.id)
    )
    return {key: (parts, gaps) for key, parts, gaps in rows}


def _link_outcome(found: Found, covered: Mapping[int, tuple[int, int]], now: datetime) -> Outcome:
    """Whether the trail is there up to the commit: a session that is still open does not hold up its pull
    request. Parts that never come make it incomplete once the session has been quiet for days."""
    whole = session_trail.completeness(found.trail, now)
    if whole == "complete":
        return "trail"
    if found.link.part_seq is None:
        return "arriving" if whole == "in_progress" else "incomplete"
    parts, gaps = covered.get(found.link.id, (0, 0))
    if gaps:
        return "incomplete"
    if parts >= found.link.part_seq:
        return "trail"
    quiet = now - found.trail.updated_at > timedelta(days=session_trail.QUIET_DAYS)
    return "incomplete" if quiet else "arriving"


def _changes(session: Session, pull: TrailCheckPull) -> list[Change]:
    """The pull request's commits as the host lists them, with the patch ids a developer's machine sent."""
    trail = session.scalar(
        select(DecisionTrail).where(
            DecisionTrail.tenant_id == pull.tenant_id,
            DecisionTrail.repo == pull.repo,
            DecisionTrail.pr_number == pull.number,
        )
    )
    reports = trail_commits.reports_of(session, trail.id) if trail else []
    patches = {c["sha"]: c["patch_id"] for row in reports if row.kind == "commits" for c in row.commits}
    return [Change(sha, patches.get(sha)) for sha in pull.commits]


def judge(session: Session, pull: TrailCheckPull, value: Value, now: datetime) -> Verdict:
    """What the check says now about the commits as last seen on the host."""
    links = trail_commits.links_to(session, pull.tenant_id, pull.repo, _changes(session, pull))
    covered = _covered(session, [one.link for found in links.values() for one in found])
    declared = declarations_of(session, pull.tenant_id, pull.repo, pull.commits)
    fresh = pull.head_seen_at is not None and now - pull.head_seen_at < GRACE
    commits = {
        sha: outcome(
            [_link_outcome(one, covered, now) for one in links.get(sha, [])],
            declared=sha in declared,
            fresh=fresh,
        )
        for sha in pull.commits
    }
    return verdict(value, commits, truncated=pull.truncated)


# --- what the check said ------------------------------------------------------------------------------------


def last_result(session: Session, pull_id: uuid.UUID) -> TrailCheckResult | None:
    return session.scalar(
        select(TrailCheckResult)
        .where(TrailCheckResult.pull_id == pull_id)
        .order_by(TrailCheckResult.id.desc())
        .limit(1)
    )


def record(
    session: Session, pull: TrailCheckPull, said: Verdict, value: Value, set_by: str | None, now: datetime
) -> TrailCheckResult:
    """Keep what the check said, with the value that applied and the node that set it, unless it says the same
    as before. Not committed."""
    last = last_result(session, pull.id)
    row = TrailCheckResult(
        tenant_id=pull.tenant_id,
        pull_id=pull.id,
        head_sha=pull.head_sha,
        iteration=pull.iteration,
        state=said.state,
        description=said.description,
        value=value,
        set_by=set_by,
        commits=said.commits,
        created_at=now,
    )
    same = ("head_sha", "iteration", "state", "description", "value", "set_by", "commits")
    if last is not None and all(getattr(last, name) == getattr(row, name) for name in same):
        return last
    session.add(row)
    session.flush()
    return row


def audit_merge(session: Session, pull: TrailCheckPull, result: TrailCheckResult) -> None:
    """The pull request was merged: what every commit rested on at that moment, whether the check stood in the
    way, and whether somebody used their right to bypass the branch policies. Not committed."""
    by: dict[str, list[str]] = {}
    for sha, what in result.commits.items():
        by.setdefault(what, []).append(sha)
    gaps = [*by.get("missing", []), *by.get("incomplete", []), *by.get("arriving", [])]
    audit.record(
        session,
        tenant_id=pull.tenant_id,
        actor=JOB,
        action=audit.Action.DECISION_TRAIL_MERGE,
        target=str(pull.id),
        channel="job",
        details={
            "repo": pull.repo,
            "pr_number": pull.number,
            "head_sha": pull.head_sha,
            "state": result.state,
            "value": result.value,
            "set_by": result.set_by,
            "with_trail": len(by.get("trail", [])),
            "declared": by.get("declared", [])[:MAX_LISTED],
            "not_accounted_for": gaps[:MAX_LISTED],
            "bypassed": bool(pull.bypassed),
            "against_check": result.value == "block" and result.state != "passed",
        },
    )


# --- declarations -------------------------------------------------------------------------------------------


class Declaration(BaseModel):
    """`POST /v1/trail-checks/{id}/declarations`: what a person states about commits of a pull request."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["no_agent", "trail_missing"] = Field(
        description="`no_agent`: made without a coding agent; `trail_missing`: made with one, and the reason "
        "says why there is no trail"
    )
    reason: Annotated[Name, StringConstraints(strip_whitespace=True)] = Field(min_length=5, max_length=1000)
    commits: list[Sha] = Field(min_length=1, max_length=250)


def declare(
    session: Session,
    pull: TrailCheckPull,
    body: Declaration,
    *,
    actor: str,
    user_id: uuid.UUID,
    now: datetime,
) -> TrailDeclaration:
    """Keep a person's declaration and audit it. Only for commits that are in the pull request now (409): one
    that is pushed later needs its own. Not committed."""
    commits = list(dict.fromkeys(body.commits))
    unknown = [sha[:8] for sha in commits if sha not in pull.commits]
    if unknown:
        raise TrailError(409, f"not a commit of this pull request now: {', '.join(unknown[:5])}")
    row = TrailDeclaration(
        id=uuid.uuid4(),
        tenant_id=pull.tenant_id,
        repo=pull.repo,
        number=pull.number,
        kind=body.kind,
        reason=body.reason,
        commits=commits,
        user_id=user_id,
        created_by=actor,
        created_at=now,
    )
    session.add(row)
    session.flush()
    audit.record(
        session,
        tenant_id=pull.tenant_id,
        actor=actor,
        action=audit.Action.DECISION_TRAIL_DECLARE,
        target=str(pull.id),
        details={
            "repo": pull.repo,
            "pr_number": pull.number,
            "declaration": str(row.id),
            "kind": body.kind,
            "reason": body.reason,
            "commits": commits,
        },
    )
    return row


# --- reading ------------------------------------------------------------------------------------------------


def result_json(row: TrailCheckResult) -> dict[str, Any]:
    return {
        "head_sha": row.head_sha,
        "state": row.state,
        "description": row.description,
        "value": row.value,
        "set_by": row.set_by,
        "created_at": row.created_at.isoformat(),
    }


def pull_json(pull: TrailCheckPull, last: TrailCheckResult | None) -> dict[str, Any]:
    return {
        "id": str(pull.id),
        "repo": pull.repo,
        "pr_number": pull.number,
        "pr_url": pull.url,
        "base": pull.base,
        "node": pull.node,
        "status": pull.status,
        "head_sha": pull.head_sha,
        "commit_count": len(pull.commits),
        "truncated": pull.truncated,
        "bypassed": pull.bypassed,
        "closed_at": pull.closed_at.isoformat() if pull.closed_at else None,
        "checked_at": pull.checked_at.isoformat(),
        "result": result_json(last) if last else None,
    }


def detail_json(session: Session, pull: TrailCheckPull, now: datetime) -> dict[str, Any]:
    """A pull request's check as its author sees it: per commit what is known, never a word of a transcript or
    whose session it was. An open one is judged again now; a closed one keeps what the check said then."""
    last = last_result(session, pull.id)
    commits: Mapping[str, Outcome] = last.commits if last else {}
    shown = pull_json(pull, last)
    if last and pull.status == "open" and last.value != "off":
        said = judge(session, pull, last.value, now)  # type: ignore[arg-type]  # a CHECK keeps it a Value
        commits = said.commits
        shown["result"] |= {"state": said.state, "description": said.description}
    declared = declarations_of(session, pull.tenant_id, pull.repo, pull.commits)
    history = session.scalars(
        select(TrailCheckResult)
        .where(TrailCheckResult.pull_id == pull.id)
        .order_by(TrailCheckResult.id.desc())
    )
    return shown | {
        "commits": [
            {
                "sha": sha,
                "outcome": commits.get(sha, "missing"),
                "declaration": str(declared[sha].id) if sha in declared else None,
            }
            for sha in pull.commits
        ],
        "declarations": [declaration_json(row) for row in {r.id: r for r in declared.values()}.values()],
        "history": [result_json(row) for row in history.fetchmany(50)],
    }


def listing(
    session: Session, tenant: str, repo: str | None, status: str | None, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """The pull requests the check knows, the last checked first, and how many there are."""
    where = [TrailCheckPull.tenant_id == tenant]
    if repo:
        where.append(TrailCheckPull.repo == repo)
    if status:
        where.append(TrailCheckPull.status == status)
    total = session.scalar(select(func.count()).select_from(TrailCheckPull).where(*where)) or 0
    pulls = session.scalars(
        select(TrailCheckPull)
        .where(*where)
        .order_by(TrailCheckPull.created_at.desc(), TrailCheckPull.id)
        .limit(limit)
    ).all()
    newest = select(func.max(TrailCheckResult.id)).where(
        TrailCheckResult.pull_id.in_([pull.id for pull in pulls])
    )
    rows = session.scalars(
        select(TrailCheckResult).where(TrailCheckResult.id.in_(newest.group_by(TrailCheckResult.pull_id)))
    )
    last = {row.pull_id: row for row in rows}
    return [pull_json(pull, last.get(pull.id)) for pull in pulls], total
