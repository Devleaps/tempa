"""The timeline of a pull request, or of one session (docs/telemetry.md "The timeline"): what happened, in
order of time, across every session, harness and person, from the stored trails.

It is derived on every read and never stored, so it cannot say anything else than the trail does. The
transcripts come from the session trails; a pull request's own segments fill in what those do not have. The
commits, pushes, check results, declarations and the merge come from their own records. Each entry's `id`
leads back to the record it was read from (`open_entry`).

**Places.** An entry without a time of its own (a gap, for one) stands after the one before it in its session.
Times come from different clocks: the developer's computer for a transcript and a commit, tempa-api's for what
it received or did, the Git host's for a merge (`clock`).
"""

import hashlib
import json
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import (
    DecisionTrail,
    DecisionTrailCommit,
    DecisionTrailPullCommits,
    DecisionTrailSegment,
    DecisionTrailSession,
    DecisionTrailSessionPart,
    TrailCheckPull,
    TrailCheckResult,
    User,
)
from tempa_api.services import decision_trail, session_trail, trail_commits
from tempa_api.services.trail_chain import TrailError, Verification, decompress, records
from tempa_api.services.trail_commits import Change, Found
from tempa_api.services.trail_declarations import declarations_of
from tempa_api.services.trail_entries import Entry, Kind, SessionReader

PREVIEW = 2000
"""A page cuts a text after this many characters; `open_entry` and the export have it in full."""
MAX_PAGE = 500
_WITHIN_SECOND = timedelta(milliseconds=999)
"""Git keeps whole seconds: a commit stands after what happened in its second."""


@dataclass(frozen=True)
class Placed:
    at: datetime
    entry: Entry


@dataclass
class SessionInfo:
    """One session as the timeline's reader sees it: what there is, and what is not."""

    key: str
    session_id: str
    harness: str
    person: str | None
    trail: DecisionTrailSession | None
    status: str
    reasoning: dict[str, int] = field(default_factory=dict)
    skipped: int = 0
    entries: int = 0


@dataclass
class Timeline:
    placed: list[Placed]
    sessions: list[SessionInfo]
    chains: list[dict[str, Any]]
    commits: list[str]
    reported: bool
    """Whether it is known which commits there are."""
    merged_as: dict[str, list[str]] = field(default_factory=dict)
    """Per commit the pull request was merged as, the commits it stands for."""
    windows: dict[str, dict[str, tuple[datetime | None, datetime | None]]] = field(default_factory=dict)
    """Per commit, per session: after which moment, and until which, its work was done."""


@dataclass(frozen=True)
class Filters:
    kinds: frozenset[Kind] = frozenset()
    session: str | None = None
    commit: str | None = None
    after: int = 0
    limit: int = 100


# --- one session --------------------------------------------------------------------------------------------


class _Collector:
    """Puts one session's entries in their place while its records are read."""

    def __init__(self, info: SessionInfo, limit: int | None, start: datetime) -> None:
        self.info = info
        self.reader = SessionReader(info.harness, info.person, limit)
        self.last = start
        self.placed: list[Placed] = []
        self.seen: set[str] | None = None
        """What was read, where the same records can come twice."""

    def put(self, entry: Entry) -> None:
        entry.session = self.info.key
        self.last = entry.at or self.last
        self.placed.append(Placed(self.last, entry))

    def missing(self, entry_id: str, text: str) -> None:
        self.put(Entry(entry_id, "missing", text, "tempa"))

    def read(self, text: str, prefix: str, agent: str | None = None) -> None:
        for line, record in enumerate(records(text), start=1):
            if self.seen is not None:
                identity = _identity(record)
                if identity in self.seen:
                    continue
                self.seen.add(identity)
            for entry in self.reader.read(record, f"{prefix}.{line}", agent):
                self.put(entry)

    def done(self) -> list[Placed]:
        self.info.reasoning = {str(key): count for key, count in self.reader.reasoning.items()}
        self.info.skipped = self.reader.skipped
        self.info.entries = len(self.placed)
        return self.placed


def _identity(record: Any) -> str:
    """A record's own id, or its content's hash."""
    if isinstance(record, dict):
        for name in ("uuid", "id"):
            if isinstance(record.get(name), str):
                return f"{name}:{record[name]}"
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def _gap_text(part: DecisionTrailSessionPart) -> str:
    size = f", {part.lost_bytes} bytes" if part.lost_bytes else ""
    return f"Part {part.seq} is missing: {(part.reason or 'unknown').replace('_', ' ')}{size}"


def _read_parts(
    into: _Collector,
    trail: DecisionTrailSession,
    rows: Sequence[DecisionTrailSessionPart],
    chain: Verification,
) -> None:
    expected = 1
    for part in rows:
        prefix = f"s.{trail.id}.{part.seq}"
        if part.seq > expected:
            last = part.seq - 1
            named = f"Part {expected}" if last == expected else f"Parts {expected} to {last}"
            into.missing(f"{prefix}.before", f"{named} never arrived")
        expected = part.seq + 1
        if not chain.ok and chain.broken_at == part.seq:
            into.missing(f"{prefix}.chain", f"The hash chain breaks at part {part.seq}: {chain.reason}")
        if part.kind == "gap":
            into.missing(f"{prefix}.gap", _gap_text(part))
        elif part.kind == "end":
            into.put(Entry(f"{prefix}.end", "note", "The session ended", "harness", trail.harness))
        elif part.content is not None:
            agent = (part.agent_type or part.agent_id) if part.agent_id else None
            into.read(decompress(part.content), prefix, agent)


def _read_segments(into: _Collector, rows: Iterable[DecisionTrailSegment]) -> None:
    for segment in rows:
        into.read(decompress(segment.content), f"p.{segment.seq}")


def _email(db: Session, trail: DecisionTrailSession) -> str | None:
    return db.scalar(select(User.email).where(User.id == trail.user_id)) if trail.user_id else None


def _read_session(
    db: Session,
    trail: DecisionTrailSession,
    segments: Sequence[DecisionTrailSegment],
    limit: int | None,
    now: datetime,
) -> tuple[SessionInfo, list[Placed], Verification]:
    """A session with a trail of its own; its pull request's segments only add what that trail lacks."""
    status = session_trail.completeness(trail, now)
    info = SessionInfo(str(trail.id), trail.session_id, trail.harness, _email(db, trail), trail, status)
    rows = session_trail.parts(db, trail, content=True)
    chain = session_trail.verify(trail, rows)
    into = _Collector(info, limit, rows[0].created_at if rows else trail.created_at)
    lacking = bool(segments) and (trail.gaps > 0 or trail.parts < trail.last_seq)
    into.seen = set() if lacking else None
    _read_parts(into, trail, rows, chain)
    if lacking:
        _read_segments(into, segments)
    return info, into.done(), chain


# --- the pull request's own records -------------------------------------------------------------------------


def _pushes(segments: Sequence[DecisionTrailSegment], keys: dict[tuple[str, str], str]) -> Iterator[Placed]:
    for segment in segments:
        what = "Created the pull request" if segment.trigger == "pull_request" else "Pushed"
        head = f", last commit {segment.head_sha[:8]}" if segment.head_sha else ""
        yield Placed(
            segment.created_at,
            Entry(
                f"push.{segment.seq}",
                "push",
                f"{what}{head}",
                "agent",
                segment.harness,
                segment.created_at,
                session=keys.get((segment.session_id, segment.created_by)),
                commits=[segment.head_sha] if segment.head_sha else [],
                facts={"reported_by": segment.created_by},
            ),
        )


def _checks(db: Session, pull: TrailCheckPull) -> Iterator[Placed]:
    rows = db.scalars(
        select(TrailCheckResult).where(TrailCheckResult.pull_id == pull.id).order_by(TrailCheckResult.id)
    )
    for row in rows:
        facts = {"state": row.state, "value": row.value, "set_by": row.set_by}
        entry = Entry(f"check.{row.id}", "check", row.description, "tempa", None, row.created_at, facts=facts)
        entry.commits = [row.head_sha]
        yield Placed(row.created_at, entry)


def _declarations(db: Session, trail: DecisionTrail, commits: Sequence[str]) -> Iterator[Placed]:
    found = declarations_of(db, trail.tenant_id, trail.repo, commits)
    for row in {row.id: row for row in found.values()}.values():
        facts = {"kind": row.kind}
        entry = Entry(
            f"declaration.{row.id}",
            "declaration",
            row.reason,
            "person",
            row.created_by,
            row.created_at,
            facts=facts,
        )
        entry.commits = [sha for sha in row.commits if sha in commits]
        yield Placed(row.created_at, entry)


def _merges(pull: TrailCheckPull | None, reports: Sequence[DecisionTrailPullCommits]) -> Iterator[Placed]:
    if pull is not None and pull.status in ("merged", "abandoned"):
        at = pull.closed_at or pull.checked_at
        done = "Merged" if pull.status == "merged" else "Closed without a merge"
        text = f"{done}, by somebody who bypassed the branch policies" if pull.bypassed else done
        yield Placed(at, Entry("merge.host", "merge", text, "host", None, pull.closed_at))
    for row in reports:
        if row.kind == "merged":
            named = ", ".join(commit["sha"][:8] for commit in row.commits)
            entry = Entry(
                f"merge.{row.position}",
                "merge",
                f"Found on the base branch as {named} ({row.how})",
                "tempa",
                None,
                row.created_at,
                facts={"reported_by": row.created_by},
            )
            yield Placed(row.created_at, entry)


def _second(at: datetime | None) -> datetime | None:
    return at + _WITHIN_SECOND if at else None


def _commit(
    sha: str, committed_at: datetime | None, found: Sequence[Found], after: datetime, declared: bool
) -> Placed:
    """A commit with the sessions it is linked to; `after` places one without a time."""
    at = committed_at or next((one.link.committed_at for one in found if one.link.committed_at), None)
    links = [
        {
            "session": str(one.trail.id),
            "how": one.link.how if one.link.sha == sha else "same_change",
            "source_sha": one.link.source_sha if one.link.sha == sha else one.link.sha,
            "files_matched": one.link.files_matched,
            "files_changed": one.link.files_changed,
        }
        for one in found
    ]
    entry = Entry(
        f"commit.{sha}",
        "commit",
        f"Commit {sha}" + ("" if links else ": no session is linked to it"),
        "agent" if links else "unknown",
        found[0].trail.harness if found else None,
        at,
        commits=[sha],
        sessions=list(dict.fromkeys(str(one.trail.id) for one in found)),
        facts={"linked": bool(links), "declared": declared, "links": links},
    )
    return Placed(_second(at) or after, entry)


def _windows(
    links: dict[str, list[Found]], all_links: dict[str, list[DecisionTrailCommit]]
) -> dict[str, dict[str, tuple[datetime | None, datetime | None]]]:
    """Per commit and session the time its work was done in: since the session's commit before it."""
    moments = {
        key: sorted({at for row in rows if (at := _second(row.committed_at))})
        for key, rows in all_links.items()
    }
    out: dict[str, dict[str, tuple[datetime | None, datetime | None]]] = {}
    for sha, found in links.items():
        for one in found:
            key, until = str(one.trail.id), _second(one.link.committed_at)
            before = moments.get(key, [])
            index = bisect_left(before, until) if until else 0
            out.setdefault(sha, {})[key] = (before[index - 1] if index else None, until)
    return out


# --- putting it together ------------------------------------------------------------------------------------


def _chain(what: str, said: Verification, session: str | None = None) -> dict[str, Any]:
    return {"chain": what, "session": session} | said.json()


def _ordered(placed: Iterable[Placed]) -> list[Placed]:
    return sorted(placed, key=lambda one: one.at)


@dataclass
class _Pull:
    """What is stored about one pull request, before any transcript is read."""

    trail: DecisionTrail
    segments: list[DecisionTrailSegment]
    reports: list[DecisionTrailPullCommits]
    check: TrailCheckPull | None
    times: dict[str, datetime | None]
    """The commits, oldest first, with when they were made where that is known."""
    links: dict[str, list[Found]]
    reported: bool

    def sessions(self, db: Session) -> dict[str, DecisionTrailSession]:
        """The sessions with a trail of their own: those of the segments, and those linked to a commit."""
        found = {str(one.trail.id): one.trail for many in self.links.values() for one in many}
        ids = {segment.session_id for segment in self.segments}
        people = {segment.created_by for segment in self.segments}
        rows = db.execute(
            select(DecisionTrailSession, User.email)
            .join(User, User.id == DecisionTrailSession.user_id)
            .where(
                DecisionTrailSession.tenant_id == self.trail.tenant_id,
                DecisionTrailSession.session_id.in_(ids),
                User.email.in_(people),
            )
        )
        held = {(segment.session_id, segment.created_by) for segment in self.segments}
        return found | {str(row.id): row for row, email in rows if (row.session_id, email) in held}


def _pull(db: Session, trail: DecisionTrail) -> _Pull:
    check = db.scalar(
        select(TrailCheckPull).where(
            TrailCheckPull.tenant_id == trail.tenant_id,
            TrailCheckPull.repo == trail.repo,
            TrailCheckPull.number == trail.pr_number,
        )
    )
    reports = trail_commits.reports_of(db, trail.id)
    last = next((row for row in reversed(reports) if row.kind == "commits"), None)
    changes = {c["sha"]: Change(c["sha"], c["patch_id"]) for c in (last.commits if last else [])}
    times = {
        c["sha"]: datetime.fromisoformat(c["committed_at"]) if c["committed_at"] else None
        for c in (last.commits if last else [])
    }
    for sha in check.commits if check else []:
        changes.setdefault(sha, Change(sha))
        times.setdefault(sha, None)
    return _Pull(
        trail=trail,
        segments=decision_trail.segments(db, trail, content=True),
        reports=reports,
        check=check,
        times=times,
        links=trail_commits.links_to(db, trail.tenant_id, trail.repo, changes.values()),
        reported=last is not None or bool(check and check.commits),
    )


def _merged_as(pull: _Pull) -> dict[str, list[str]]:
    """Per commit it was merged as, the pull request's commits that one stands for (all in a squash)."""
    return {
        commit["sha"]: [commit["source_sha"]] if commit.get("source_sha") else list(pull.times)
        for row in pull.reports
        if row.kind == "merged"
        for commit in row.commits
    }


def of_pull_request(
    db: Session,
    trail: DecisionTrail,
    now: datetime,
    limit: int | None = PREVIEW,
    only: str | None = None,
) -> Timeline:
    """The whole timeline of a pull request; `only` reads just one session's transcript ("" none)."""
    pull = _pull(db, trail)
    trails = pull.sessions(db)
    keys = {(row.session_id, _email(db, row) or ""): key for key, row in trails.items()}
    by_session: dict[str, list[DecisionTrailSegment]] = {}
    for segment in pull.segments:
        held = (segment.session_id, segment.created_by)
        by_session.setdefault(keys.setdefault(held, f"p{segment.seq}"), []).append(segment)
    out = Timeline([], [], [], list(pull.times), pull.reported, _merged_as(pull))
    for key in dict.fromkeys([*trails, *by_session]):
        if only is not None and key != only:
            continue
        _add_session(db, out, key, trails.get(key), by_session.get(key, []), limit, now)
    said = decision_trail.verify(pull.segments)
    out.chains.append(_chain("pull_request", said))
    out.chains.append(_chain("pull_request_commits", trail_commits.verify(pull.reports)))
    out.placed += _events(db, pull, keys)
    if not said.ok:
        broken = next((s for s in pull.segments if s.seq == said.broken_at), None)
        text = f"The hash chain of the pull request's trail breaks at segment {said.broken_at}: {said.reason}"
        at = broken.created_at if broken else trail.updated_at
        out.placed.append(Placed(at, Entry("chain.pull_request", "missing", text, "tempa")))
    out.windows = _windows(
        pull.links, {key: trail_commits.links_of(db, row.id) for key, row in trails.items()}
    )
    out.placed = _ordered(out.placed)
    return out


def _add_session(
    db: Session,
    out: Timeline,
    key: str,
    trail: DecisionTrailSession | None,
    segments: Sequence[DecisionTrailSegment],
    limit: int | None,
    now: datetime,
) -> None:
    if trail is not None:
        info, placed, chain = _read_session(db, trail, segments, limit, now)
        out.chains.append(_chain("session", chain, key))
        out.chains.append(
            _chain("session_commits", trail_commits.verify(trail_commits.links_of(db, trail.id)), key)
        )
    else:
        first = segments[0]
        info = SessionInfo(key, first.session_id, first.harness, first.created_by, None, "pull_request_only")
        into = _Collector(info, limit, first.created_at)
        into.seen = set()
        _read_segments(into, segments)
        placed = into.done()
    out.sessions.append(info)
    out.placed += placed


def _events(db: Session, pull: _Pull, keys: dict[tuple[str, str], str]) -> Iterator[Placed]:
    commits = list(pull.times)
    declared = declarations_of(db, pull.trail.tenant_id, pull.trail.repo, commits)
    after = (pull.check.head_seen_at if pull.check else None) or pull.trail.created_at
    yield from _pushes(pull.segments, keys)
    for sha, at in pull.times.items():
        yield _commit(sha, at, pull.links.get(sha, []), after, sha in declared)
    yield from _declarations(db, pull.trail, commits)
    yield from _merges(pull.check, pull.reports)
    if pull.check is not None:
        yield from _checks(db, pull.check)
    last = next((row for row in reversed(pull.reports) if row.kind == "commits"), None)
    if (last and last.truncated) or (pull.check and pull.check.truncated):
        text = "There are more commits than are listed here"
        yield Placed(after, Entry("commits.truncated", "missing", text, "tempa"))


def of_session(
    db: Session, trail: DecisionTrailSession, now: datetime, limit: int | None = PREVIEW
) -> Timeline:
    """The timeline of one session with the commits it is linked to."""
    links = trail_commits.links_of(db, trail.id)
    found: dict[str, list[Found]] = {}
    for link in links:
        found.setdefault(link.sha, []).append(Found(link, trail, None))
    out = Timeline([], [], [], list(found), True)
    _add_session(db, out, str(trail.id), trail, [], limit, now)
    out.placed += [_commit(sha, None, many, trail.updated_at, False) for sha, many in found.items()]
    out.windows = _windows(found, {str(trail.id): links})
    out.placed = _ordered(out.placed)
    return out


# --- filters and answers ------------------------------------------------------------------------------------


def _commits_named(timeline: Timeline, prefix: str) -> set[str]:
    """The pull request's commits that a commit id, or the start of one, stands for; also of a merged one."""
    wanted = {sha for sha in timeline.commits if sha.startswith(prefix)}
    for sha, sources in timeline.merged_as.items():
        wanted.update(sources if sha.startswith(prefix) else [])
    return wanted


def _belongs(timeline: Timeline, one: Placed, shas: set[str]) -> bool:
    entry = one.entry
    if entry.kind == "merge" or any(
        own == sha or sha.startswith(own) for own in entry.commits for sha in shas
    ):
        return True
    if entry.commits or entry.session is None:
        return False
    for sha in shas:
        window = timeline.windows.get(sha, {}).get(entry.session)
        if (
            window
            and (window[0] is None or one.at > window[0])
            and (window[1] is None or one.at <= window[1])
        ):
            return True
    return False


def select_entries(timeline: Timeline, filters: Filters) -> list[Entry]:
    chosen = timeline.placed
    if filters.session:
        key = filters.session
        chosen = [one for one in chosen if one.entry.session == key or key in one.entry.sessions]
    if filters.commit:
        shas = _commits_named(timeline, filters.commit.lower())
        chosen = [one for one in chosen if shas and _belongs(timeline, one, shas)]
    return [one.entry for one in chosen if not filters.kinds or one.entry.kind in filters.kinds]


def _clock(entry: Entry) -> str | None:
    if entry.at is None:
        return None
    if entry.id == "merge.host":
        return "host"
    return "computer" if entry.id.startswith(("s.", "p.", "commit.")) else "tempa"


def entry_json(entry: Entry) -> dict[str, Any]:
    result = entry.result
    return {
        "id": entry.id,
        "kind": entry.kind,
        "at": entry.at.isoformat() if entry.at else None,
        "clock": _clock(entry),
        "actor": entry.actor,
        "name": entry.name,
        "session": entry.session,
        "text": entry.text,
        "length": entry.length,
        "tool": entry.tool,
        "refused": entry.refused,
        "reasoning": entry.reasoning,
        "commits": entry.commits,
        "facts": entry.facts,
        "result": {
            "id": result.id,
            "text": result.text,
            "length": result.length,
            "error": result.error,
            "at": result.at.isoformat() if result.at else None,
        }
        if result
        else None,
    }


def session_json(info: SessionInfo) -> dict[str, Any]:
    return {
        "key": info.key,
        "trail_id": str(info.trail.id) if info.trail else None,
        "session_id": info.session_id,
        "harness": info.harness,
        "captured_by": info.person,
        "status": info.status,
        "entries": info.entries,
        "reasoning": info.reasoning,
        "not_shown": info.skipped,
    }


def summary_json(timeline: Timeline) -> dict[str, Any]:
    """What the timeline rests on: its sessions, the hash chains, and how many entries of each kind."""
    return {
        "sessions": [session_json(info) for info in timeline.sessions],
        "verification": {"ok": all(chain["ok"] for chain in timeline.chains), "chains": timeline.chains},
        "kinds": dict(Counter(one.entry.kind for one in timeline.placed)),
        "commits": timeline.commits,
        "commits_reported": timeline.reported,
    }


def page_json(timeline: Timeline, filters: Filters) -> dict[str, Any]:
    """One page of the entries that match; `next_after` for the next one (None: that was the last)."""
    chosen = select_entries(timeline, filters)
    until = filters.after + filters.limit
    return summary_json(timeline) | {
        "total": len(chosen),
        "entries": [entry_json(entry) for entry in chosen[filters.after : until]],
        "next_after": until if until < len(chosen) else None,
    }


# --- the original record ------------------------------------------------------------------------------------


def _source(db: Session, tenant: str, pull: DecisionTrail | None, record_id: str) -> dict[str, Any] | None:
    """The stored record an id such as `s.<session trail>.<part>.<line>` names, with what its hash covers."""
    where, _, rest = record_id.partition(".")
    if where == "s":
        trail_id, _, place = rest.partition(".")
        trail = session_trail.get(db, tenant, trail_id)
        rows: Sequence[DecisionTrailSessionPart | DecisionTrailSegment] = session_trail.parts(
            db, trail, content=True
        )
    elif where == "p" and pull is not None:
        place, rows = rest, decision_trail.segments(db, pull, content=True)
    else:
        return None
    seq, _, line = place.partition(".")
    row = next((row for row in rows if str(row.seq) == seq), None)
    if row is None:
        return None
    about = (
        session_trail.part_json(row)
        if isinstance(row, DecisionTrailSessionPart)
        else decision_trail.segment_json(row)
    )
    number = line.partition(".")[0]
    kept = records(decompress(row.content)) if row.content is not None and number.isdigit() else []
    index = int(number) if kept and len(number) < 9 else 0
    return {
        "chain": "session" if where == "s" else "pull_request",
        "part": about,
        "line": index or None,
        "record": kept[index - 1] if 0 < index <= len(kept) else None,
    }


def open_entry(
    db: Session,
    tenant: str,
    about: DecisionTrail | DecisionTrailSession,
    entry_id: str,
    now: datetime,
) -> dict[str, Any]:
    """One entry in full with the original records it was read from: the call's, and its result's. 404 when
    the timeline has no such entry."""
    pull = about if isinstance(about, DecisionTrail) else None
    if isinstance(about, DecisionTrail):
        # A record of a session's own trail needs that session only; an event needs no transcript at all.
        where, _, rest = entry_id.partition(".")
        only = {"s": rest.partition(".")[0], "p": None}.get(where, "")
        timeline = of_pull_request(db, about, now, None, only)
    else:
        timeline = of_session(db, about, now, None)
    found = next((one.entry for one in timeline.placed if one.entry.id == entry_id), None)
    if found is None:
        raise TrailError(404, "the timeline has no such entry")
    sources = [_source(db, tenant, pull, found.id)]
    if found.result and not found.id.startswith(f"{found.result.id}."):
        sources.append(_source(db, tenant, pull, found.result.id))
    return {
        "entry": entry_json(found),
        "sessions": [session_json(info) for info in timeline.sessions if info.key == found.session],
        "originals": [source for source in sources if source],
    }
