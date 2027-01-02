"""The readable timeline of a pull request and of a session, over the API against real Postgres."""

import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.services.trail_chain import compress
from tests.auth_helpers import auth
from tests.test_decision_trail import AUDITOR, DEV, LEAD, OWNER, actions, device, post, upload
from tests.test_decision_trail import trail_on as trail_on  # noqa: F401 (the config with the trail on)
from tests.test_mcp_server import call
from tests.test_repo_node_scope import signing as signing  # noqa: F401 (the signing key and token secret)
from tests.test_session_trail import marker, part, send
from tests.test_tenant_isolation import world as world  # noqa: F401 (devleaps and acme)
from tests.test_trail_check import REMOTE, World
from tests.test_trail_check import world as checked  # noqa: F401 (a tenant with the check on its pull requests)
from tests.test_trail_commits import add_links, link, report, sha

MARKUP = '<script>alert(1)</script> ![x](https://example.com/x.png) <img src=x onerror="alert(1)">'
URL = "/v1/decision-trails"


def at(minute: int) -> str:
    return f"2026-12-01T10:{minute:02}:00.000Z"


def lines(*records: dict[str, Any]) -> str:
    return "".join(f"{json.dumps(record)}\n" for record in records)


def says(minute: int, role: str, *blocks: Any) -> dict[str, Any]:
    """A Claude Code message."""
    content = blocks[0] if isinstance(blocks[0], str) else list(blocks)
    return {
        "type": role,
        "uuid": f"u{minute}",
        "timestamp": at(minute),
        "message": {"role": role, "content": content},
    }


def runs(minute: int, call_id: str, command: str) -> dict[str, Any]:
    block = {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command}}
    return says(minute, "assistant", block)


def came_back(minute: int, call_id: str, output: str, error: bool = False) -> dict[str, Any]:
    return says(
        minute,
        "user",
        {"type": "tool_result", "tool_use_id": call_id, "content": output, "is_error": error},
    )


def event(minute: int, kind: str, **data: Any) -> dict[str, Any]:
    """A Copilot event."""
    return {"type": kind, "id": f"e{minute}", "timestamp": at(minute), "data": data}


CLAUDE_ONE = lines(says(1, "user", "Fix the invoice total"), runs(2, "t1", "git commit -am fix"))
CLAUDE_TWO = lines(came_back(3, "t1", MARKUP), says(9, "assistant", {"type": "text", "text": "Done"}))
COPILOT = lines(
    event(5, "user.message", content="Add a test"),
    event(6, "assistant.message", content="", reasoningText="Use the fixture", toolRequests=[]),
    event(7, "tool.execution_start", toolCallId="c1", toolName="bash", arguments={"command": "git commit"}),
    event(8, "tool.execution_complete", toolCallId="c1", success=True, result={"content": "ok"}),
)


def get(client: TestClient, path: str, token: str = AUDITOR, **params: Any) -> Any:
    return client.get(path, headers=auth(token), params=params)


def trail_id(client: TestClient) -> str:
    found: str = get(client, URL).json()["trails"][0]["id"]
    return found


def timeline(client: TestClient, **params: Any) -> dict[str, Any]:
    response = get(client, f"{URL}/{trail_id(client)}/timeline", **params)
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def brief(answer: dict[str, Any]) -> list[tuple[str, str]]:
    return [(entry["kind"], entry["text"].split("\n")[0][:30]) for entry in answer["entries"]]


def of_transcripts(answer: dict[str, Any]) -> list[tuple[str, str]]:
    return [(kind, said) for kind, said in brief(answer) if kind != "push"]


@pytest.fixture
def token(client: TestClient, db: Session, trail_on: Settings) -> str:  # noqa: F811
    """A pull request with a Claude Code and a Copilot session, a commit of each, and one made by hand."""
    held = device(client, db, trail_on)
    second = part(1, session_id="sess-2", harness="copilot", transcript=COPILOT)
    for body in (part(1, transcript=CLAUDE_ONE), part(2, transcript=CLAUDE_TWO), second):
        assert send(client, held, body).status_code == 201
    made = add_links(client, held, link(sha("a"), committed_at=at(2), part_seq=1))
    assert made.status_code == 201
    made = add_links(client, held, link(sha("b"), committed_at=at(7), part_seq=1), session="sess-2")
    assert made.status_code == 201
    assert post(client, held, upload(transcript=CLAUDE_ONE, head_sha=sha("a"))).status_code == 201
    more = upload(
        transcript=COPILOT, session_id="sess-2", harness="copilot", trigger="push", head_sha=sha("c")
    )
    assert post(client, held, more).status_code == 201
    commits = [
        {"sha": sha("a"), "committed_at": at(2)},
        {"sha": sha("b"), "committed_at": at(7)},
        {"sha": sha("c"), "committed_at": at(8)},
    ]
    assert report(client, held, *commits).status_code == 201
    return held


# --- one timeline -------------------------------------------------------------------------------------------


def test_sessions_of_two_harnesses_and_a_commit_by_hand_are_one_timeline(
    client: TestClient, token: str
) -> None:
    answer = timeline(client)
    assert of_transcripts(answer) == [
        ("prompt", "Fix the invoice total"),
        ("command", "git commit -am fix"),
        ("commit", f"Commit {sha('a')}"[:30]),
        ("prompt", "Add a test"),
        ("reasoning", "Use the fixture"),
        ("command", "git commit"),
        ("commit", f"Commit {sha('b')}"[:30]),
        ("commit", f"Commit {sha('c')}"[:30]),
        ("answer", "Done"),
    ]
    assert answer["entries"][-1]["text"].startswith("Pushed, last commit cccccccc")
    by_hand = next(
        one for one in answer["entries"] if one["commits"] == [sha("c")] and one["kind"] == "commit"
    )
    assert (by_hand["actor"], by_hand["facts"]["linked"]) == ("unknown", False)
    assert by_hand["text"].endswith("no session is linked to it")
    assert [(s["harness"], s["captured_by"]) for s in answer["sessions"]] == [
        ("claude-code", "platform@example.com"),
        ("copilot", "platform@example.com"),
    ]
    assert answer["verification"]["ok"] is True
    assert answer["commits_reported"] is True
    # A transcript that is in the session's trail and in the pull request's is shown once.
    assert answer["kinds"]["prompt"] == 2


def test_a_result_of_a_later_part_goes_with_its_command(client: TestClient, token: str) -> None:
    command = timeline(client, kind="command")["entries"][0]
    assert command["result"]["text"] == MARKUP  # as it was written: the page shows it as text
    assert command["id"].split(".")[2:] == ["1", "2", "0"] and command["result"]["id"].endswith(".2.1")


def test_the_filters_and_the_pages(client: TestClient, token: str) -> None:
    whole = timeline(client)
    assert {entry["kind"] for entry in timeline(client, kind=["prompt", "commit"])["entries"]} == {
        "prompt",
        "commit",
    }
    second = whole["sessions"][1]["key"]
    only = timeline(client, session=second)
    assert [kind for kind, _ in of_transcripts(only)] == ["prompt", "reasoning", "command", "commit"]
    first = timeline(client, limit=4)
    rest = timeline(client, limit=100, after=first["next_after"])
    assert first["entries"] + rest["entries"] == whole["entries"]
    assert (first["total"], rest["next_after"]) == (whole["total"], None)
    assert get(client, f"{URL}/{trail_id(client)}/timeline", kind="nonsense").status_code == 422


def test_a_commit_shows_the_work_of_its_session_since_the_commit_before_it(
    client: TestClient, token: str
) -> None:
    later = lines(says(20, "user", "Also round down"), runs(21, "t2", "git commit -am round"))
    assert send(client, token, part(3, transcript=later)).status_code == 201
    assert add_links(client, token, link(sha("d"), committed_at=at(21))).status_code == 201
    listed = [{"sha": sha(x), "committed_at": at(m)} for x, m in (("a", 2), ("d", 21))]
    assert report(client, token, *listed).status_code == 201
    assert of_transcripts(timeline(client, commit=sha("a")[:8])) == [
        ("prompt", "Fix the invoice total"),
        ("command", "git commit -am fix"),
        ("commit", f"Commit {sha('a')}"[:30]),
    ]
    assert of_transcripts(timeline(client, commit=sha("d"))) == [
        ("answer", "Done"),
        ("prompt", "Also round down"),
        ("command", "git commit -am round"),
        ("commit", f"Commit {sha('d')}"[:30]),
    ]
    assert timeline(client, commit="9999999")["total"] == 0


def test_a_squashed_commit_opens_the_work_of_the_commits_it_stands_for(
    client: TestClient, token: str
) -> None:
    merged = report(
        client, token, {"sha": sha("f")}, kind="merged", how="squash", head_sha=sha("c"), base="main"
    )
    assert merged.status_code == 201, merged.text
    found = of_transcripts(timeline(client, commit=sha("f")))
    assert ("prompt", "Fix the invoice total") in found and ("prompt", "Add a test") in found
    assert found[-1] == ("merge", "Found on the base branch as ff")


# --- gaps ---------------------------------------------------------------------------------------------------


def test_what_is_missing_stands_where_it_belongs(client: TestClient, token: str) -> None:
    gap = marker(3, "gap", reason="line_too_long", lost_bytes=90)
    last = part(5, transcript=lines(says(30, "user", "Last")))
    for body in (gap, last, marker(6, "end")):
        assert send(client, token, body).status_code == 201
    answer = timeline(client, session=timeline(client)["sessions"][0]["key"])
    assert of_transcripts(answer)[-5:] == [
        ("answer", "Done"),
        ("missing", "Part 3 is missing: line too lo"),
        ("missing", "Part 4 never arrived"),
        ("prompt", "Last"),
        ("note", "The session ended"),
    ]
    assert answer["sessions"][0]["status"] == "incomplete"


def test_the_pull_requests_trail_fills_in_what_the_sessions_trail_lacks(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    held = device(client, db, trail_on)
    assert send(client, held, marker(1, "gap", reason="before_capture")).status_code == 201
    later = says(9, "user", "Go on")
    assert send(client, held, part(2, transcript=lines(later))).status_code == 201
    whole = lines(says(1, "user", "From before"), later)
    assert post(client, held, upload(transcript=whole)).status_code == 201
    # And a session of an older CLI, which has no trail of its own.
    old = upload(transcript=lines(says(4, "user", "Old")), session_id="sess-9", trigger="push")
    assert post(client, held, old).status_code == 201
    answer = timeline(client, kind="prompt")
    assert [said for _, said in brief(answer)] == ["From before", "Old", "Go on"]
    assert [one["status"] for one in answer["sessions"]] == ["incomplete", "pull_request_only"]


def test_a_broken_hash_chain_is_shown_with_its_place(
    client: TestClient, token: str, admin_engine: Engine
) -> None:
    changed = compress(lines(says(3, "user", "Something else")))
    with admin_engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(
            text(
                "UPDATE decision_trail_session_parts SET content = :c WHERE seq = 2 AND trail_id = "
                "(SELECT id FROM decision_trail_sessions WHERE session_id = 'sess-1')"
            ),
            {"c": changed},
        )
    answer = timeline(client)
    assert answer["verification"]["ok"] is False
    [broken] = [chain for chain in answer["verification"]["chains"] if not chain["ok"]]
    assert (broken["chain"], broken["broken_at"]) == ("session", 2)
    [entry] = [one for one in answer["entries"] if one["kind"] == "missing"]
    assert entry["text"].startswith("The hash chain breaks at part 2")
    exported = get(client, f"{URL}/{trail_id(client)}/timeline/export", format="text").text
    assert "HASH CHAIN BROKEN (session, session 1) at 2" in exported


# --- checks, declarations and the merge ---------------------------------------------------------------------


def test_check_results_declarations_and_the_merge_are_in_it(checked: World) -> None:  # noqa: F811
    client = checked.client
    held = device(client, checked.db, checked.settings)
    assert send(client, held, part(1, repo=REMOTE, transcript=CLAUDE_ONE)).status_code == 201
    assert add_links(client, held, link(sha("a"), part_seq=1), repo=REMOTE).status_code == 201
    url = "https://dev.azure.com/example/Web%20Shop/_git/shop/pullrequest/7"
    assert post(client, held, upload(repo=REMOTE, pr_number=7, pr_url=url)).status_code == 201
    checked.azure.push(7, sha("a"), sha("b"))
    checked.look()
    checked.declare(sha("b"), reason="Typo by hand")
    checked.azure.close(7, bypassPolicy=True)
    checked.look()
    found = {entry["kind"]: entry for entry in timeline(client)["entries"]}
    assert found["check"]["actor"] == "tempa" and found["check"]["facts"]["value"] == "block"
    declared = found["declaration"]
    assert (declared["name"], declared["text"], declared["commits"]) == (
        "platform@example.com",
        "Typo by hand",
        [sha("b")],
    )
    assert found["merge"]["text"] == "Merged, by somebody who bypassed the branch policies"
    assert (found["merge"]["actor"], found["merge"]["clock"]) == ("host", "host")
    # The commits come from the Git host: no computer reported them here.
    by_hand = next(one for one in timeline(client, kind="commit")["entries"] if one["commits"] == [sha("b")])
    assert by_hand["facts"]["declared"] is True and by_hand["at"] is None


# --- one entry, and the export ------------------------------------------------------------------------------


def test_an_entry_opens_in_full_with_its_original_records(client: TestClient, token: str) -> None:
    long = "x" * 5000
    body = part(3, transcript=lines(runs(20, "t9", "make"), came_back(21, "t9", long)))
    assert send(client, token, body).status_code == 201
    cut = timeline(client, kind="command")["entries"][-1]
    assert (len(cut["result"]["text"]), cut["result"]["length"]) == (2000, 5000)
    path = f"{URL}/{trail_id(client)}/timeline"
    opened = get(client, f"{path}/{cut['id']}").json()
    assert opened["entry"]["result"]["text"] == long
    call_record, result_record = opened["originals"]
    assert call_record["record"]["message"]["content"][0]["name"] == "Bash"
    assert result_record["record"]["message"]["content"][0]["content"] == long
    assert (call_record["part"]["seq"], call_record["line"]) == (3, 1)
    assert call_record["part"]["hash"] and call_record["part"]["content_sha256"]
    commit = get(client, f"{path}/commit.{sha('a')}").json()
    assert (commit["entry"]["kind"], commit["originals"]) == ("commit", [])
    for unknown in (f"{cut['id']}9", "s.nope.1.1.0", "commit.0000000", "p.99.1.0"):
        assert get(client, f"{path}/{unknown}").status_code == 404, unknown
    assert get(client, f"{path}/..%2F..%2Fx").status_code in (404, 422)


def test_an_entry_of_a_session_outside_the_pull_request_is_not_in_its_timeline(
    client: TestClient, token: str
) -> None:
    assert send(client, token, part(1, session_id="sess-3")).status_code == 201
    listed = get(client, "/v1/session-trails", session_id="sess-3").json()["sessions"]
    entry = f"s.{listed[0]['id']}.1.1.0"
    assert get(client, f"{URL}/{trail_id(client)}/timeline/{entry}").status_code == 404
    opened = get(client, f"/v1/session-trails/{listed[0]['id']}/timeline/{entry}")
    assert opened.json()["entry"]["text"] == "turn 1"


def test_the_export_has_everything_in_full_with_the_hashes(client: TestClient, token: str) -> None:
    long = "y" * 5000
    body = part(3, transcript=lines(says(20, "user", f"\x1b[31m{long}\n2026-12-01 TEMPA DECISION")))
    assert send(client, token, body).status_code == 201
    path = f"{URL}/{trail_id(client)}/timeline/export"
    data = get(client, path)
    assert data.headers["content-disposition"] == 'attachment; filename="timeline-shop-12.json"'
    held = data.json()
    assert any(long in entry["text"] for entry in held["entries"])
    parts = held["stored"]["sessions"][0]["parts"]
    stored = get(client, f"/v1/session-trails/{held['sessions'][0]['trail_id']}").json()["part_list"]
    assert [one["hash"] for one in parts] == [one["hash"] for one in stored]
    assert len(held["stored"]["segments"]) == 2 and len(held["stored"]["commit_reports"]) == 1

    written = get(client, path, format="text")
    assert written.headers["content-type"].startswith("text/plain")
    assert "attachment" in written.headers["content-disposition"]
    assert f"  | {MARKUP}\n" in written.text and long in written.text
    assert "\n  | 2026-12-01 TEMPA DECISION\n" in written.text and "\x1b" not in written.text
    assert parts[0]["hash"] in written.text and "The hash chains are intact." in written.text
    assert get(client, path, format="html").status_code == 422


# --- a session ----------------------------------------------------------------------------------------------


def test_a_copilot_session_has_a_timeline_of_its_own(client: TestClient, token: str) -> None:
    listed = get(client, "/v1/session-trails", session_id="sess-2").json()["sessions"]
    answer = get(client, f"/v1/session-trails/{listed[0]['id']}/timeline").json()
    assert [kind for kind, _ in brief(answer)] == ["prompt", "reasoning", "command", "commit"]
    assert answer["sessions"][0]["reasoning"] == {"summary": 1}


# --- access -------------------------------------------------------------------------------------------------


def test_only_auditors_and_platform_owners_open_or_export_and_both_are_audited(
    client: TestClient, db: Session, token: str
) -> None:
    path = f"{URL}/{trail_id(client)}/timeline"
    entry = f"{path}/commit.{sha('a')}"
    for target in (path, f"{path}/export", entry):
        before = len(actions(db, "decision_trail.read"))
        for role in (DEV, LEAD, token):
            assert get(client, target, role).status_code == 403
        refused = actions(db, "decision_trail.read")[before:]
        assert [one.details["refused"] for one in refused] == [True] * 3
        for role in (AUDITOR, OWNER):
            assert get(client, target, role).status_code == 200
        db.expire_all()
    done = [
        one.details["what"] for one in actions(db, "decision_trail.read") if not one.details.get("refused")
    ]
    assert {what: done.count(what) for what in ("timeline", "timeline_export", "timeline_entry")} == {
        "timeline": 2,
        "timeline_export": 2,
        "timeline_entry": 2,
    }


def test_the_mcp_tools_page_open_and_export(client: TestClient, token: str) -> None:
    trail = trail_id(client)
    ok, page = call(client, AUDITOR, "get_trail_timeline", trail_id=trail, kinds=["commit"], limit=2)
    assert ok, page
    assert (len(page["entries"]), page["total"]) == (2, 3)
    ok, opened = call(client, AUDITOR, "get_trail_timeline", trail_id=trail, entry=page["entries"][0]["id"])
    assert ok and opened["entry"]["kind"] == "commit"
    ok, data = call(client, AUDITOR, "export_trail_timeline", trail_id=trail)
    assert ok and data["format"] == "tempa-timeline/1"


# --- size ---------------------------------------------------------------------------------------------------


def test_many_long_sessions_stay_quick(client: TestClient, token: str) -> None:
    """Ten sessions of 2000 calls with 2 KB of output each: 40 MB of transcript."""
    for number in range(10):
        records = [
            record
            for n in range(2000)
            for record in (runs(10, f"c{n}", f"make {n}"), came_back(10, f"c{n}", "line of output\n" * 140))
        ]
        made = send(client, token, part(1, session_id=f"big-{number}", transcript=lines(*records)))
        assert made.status_code == 201, made.text
        assert add_links(client, token, link(sha("c")), session=f"big-{number}").status_code == 201
    started = time.monotonic()
    answer = timeline(client, after=10_000)
    took = time.monotonic() - started
    assert answer["total"] > 20_000 and len(answer["entries"]) == 100
    print(f"{took:.1f} s")
    assert took < 15
