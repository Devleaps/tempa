"""A pull request's timeline as a file (docs/telemetry.md "The timeline"): as data, or as plain text to read.

Both have every entry in full and the hashes to check them against the stored trail. The text form is plain
text on purpose: what the developer and the agent wrote can hold markup, and nothing may render it. Their
lines start with a bar, so no text can pass for an entry, and control characters are replaced.
"""

import re
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from tempa_api.db.models import DecisionTrail
from tempa_api.services import decision_trail, session_trail, trail_commits
from tempa_api.services.trail_entries import Entry
from tempa_api.services.trail_timeline import SessionInfo, Timeline, entry_json, summary_json

FORMAT = "tempa-timeline/1"
REASONING = (
    "Reasoning is what the coding harness recorded, often a summary. It does not prove why the model did "
    "something."
)
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
"""Control characters but tab and newline, and those that change the direction of text."""
_LABELS = {
    "answer": "MESSAGE",
    "reply": "ANSWER TO THE AGENT",
    "decision": "TEMPA DECISION",
    "tool": "TOOL CALL",
}


def stored_hashes(db: Session, trail: DecisionTrail, timeline: Timeline) -> dict[str, Any]:
    """The hash chains of everything the timeline was read from, link by link."""
    return {
        "sessions": [
            {
                "key": info.key,
                "parts": [session_trail.part_json(part) for part in session_trail.parts(db, info.trail)],
                "commits": [
                    trail_commits.link_json(link) for link in trail_commits.links_of(db, info.trail.id)
                ],
            }
            for info in timeline.sessions
            if info.trail is not None
        ],
        "segments": [decision_trail.segment_json(row) for row in decision_trail.segments(db, trail)],
        "commit_reports": [
            {
                "position": row.position,
                "kind": row.kind,
                "head_sha": row.head_sha,
                "created_by": row.created_by,
                "created_at": row.created_at.isoformat(),
                "prev_hash": row.prev_hash,
                "hash": row.hash,
            }
            for row in trail_commits.reports_of(db, trail.id)
        ],
    }


def as_data(
    about: dict[str, Any], timeline: Timeline, hashes: dict[str, Any], now: datetime
) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "exported_at": now.isoformat(),
        "trail": about,
        "reasoning": REASONING,
        **summary_json(timeline),
        "entries": [entry_json(one.entry) for one in timeline.placed],
        "stored": hashes,
    }


def _plain(text: str) -> str:
    return _CONTROL.sub("\ufffd", text.replace("\r\n", "\n"))


def _line(text: str) -> str:
    """A value on one line."""
    return _plain(text).replace("\n", " ")


def _body(text: str) -> Iterator[str]:
    for line in _plain(text).split("\n"):
        yield f"  | {line}\n"


def _session_lines(number: int, info: SessionInfo) -> Iterator[str]:
    yield f"  {number}. {info.harness}, {_line(info.person or 'unknown')}, session {_line(info.session_id)}\n"
    kept = ", ".join(f"{count} {state}" for state, count in info.reasoning.items())
    yield f"     {info.status.replace('_', ' ')}; reasoning: {kept or 'none recorded'}; "
    yield f"{info.skipped} records of the harness itself are not shown\n"


def _who(entry: Entry, numbers: dict[str, int]) -> str:
    name = f" {_line(entry.name)}" if entry.name else ""
    session = f", session {numbers[entry.session]}" if entry.session in numbers else ""
    return f"{entry.actor}{name}{session}"


def _notes(entry: Entry) -> Iterator[str]:
    if entry.tool:
        yield f"tool: {_line(entry.tool)}"
    if entry.refused:
        yield "not carried out"
    if entry.reasoning == "withheld":
        yield "the harness recorded that there was reasoning, not what it said"
    for name, value in entry.facts.items():
        if name != "links" and value is not None:
            yield f"{name.replace('_', ' ')}: {_line(str(value))}"


def _entry_lines(entry: Entry, numbers: dict[str, int]) -> Iterator[str]:
    at = entry.at.strftime("%Y-%m-%d %H:%M:%S UTC") if entry.at else "no time recorded"
    label = _LABELS.get(entry.kind, entry.kind.upper())
    yield f"\n{at}  {label}  ({_who(entry, numbers)})  [{entry.id}]\n"
    for note in _notes(entry):
        yield f"  {note}\n"
    if entry.text:
        yield from _body(entry.text)
    if entry.result:
        yield f"  {'failed' if entry.result.error else 'result'}  [{entry.result.id}]\n"
        yield from _body(entry.result.text)


def _hash_lines(hashes: dict[str, Any], numbers: dict[str, int]) -> Iterator[str]:
    yield "\nHashes\n\n"
    yield "An entry's id ends its line above: s.<session trail>.<part>.<line> or p.<segment>.<line>.\n"
    for held in hashes["sessions"]:
        yield f"\nSession {numbers[held['key']]}, trail {held['key']}\n"
        for part in held["parts"]:
            yield f"  part {part['seq']}  content {part['content_sha256']}  chain {part['hash']}\n"
    yield "\nThe pull request's trail\n"
    for segment in hashes["segments"]:
        yield f"  segment {segment['seq']}  content {segment['content_sha256']}  chain {segment['hash']}\n"
    for report in hashes["commit_reports"]:
        yield f"  commits, record {report['position']}  chain {report['hash']}\n"


def as_text(
    about: dict[str, Any], timeline: Timeline, hashes: dict[str, Any], now: datetime
) -> Iterator[str]:
    numbers = {info.key: number for number, info in enumerate(timeline.sessions, start=1)}
    yield f"Timeline of {_line(about['repo'])} pull request {about['pr_number']}\n"
    yield f"{_line(about['pr_url'])}\n"
    exported = now.strftime("%Y-%m-%d %H:%M:%S UTC")
    yield f"Exported {exported}, {len(timeline.placed)} entries, oldest first\n\n"
    yield "Recorded facts only; nothing here is summarised or generated. " + REASONING + "\n"
    yield "Lines that start with a bar are what the developer, the agent and the tools wrote.\n\n"
    broken = [chain for chain in timeline.chains if not chain["ok"]]
    for chain in broken:
        where = f"session {numbers[chain['session']]}" if chain["session"] else "the pull request"
        yield f"HASH CHAIN BROKEN ({chain['chain']}, {where}) at {chain['broken_at']}: {chain['reason']}\n"
    if not broken:
        yield "The hash chains are intact.\n"
    if not timeline.reported:
        yield "No computer reported which commits the pull request has, so they are not known.\n"
    yield "\nSessions\n"
    for number, info in enumerate(timeline.sessions, start=1):
        yield from _session_lines(number, info)
    yield "\nTimeline\n"
    for one in timeline.placed:
        yield from _entry_lines(one.entry, numbers)
    yield from _hash_lines(hashes, numbers)
