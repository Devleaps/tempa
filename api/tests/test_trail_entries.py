"""What each coding harness's records become in a timeline. Pure; the records have the shapes that Claude Code
2.1, Copilot CLI 1.0 and Codex write, with made-up content."""

import time
from typing import Any

import pytest

from tempa_api.services.trail_entries import Entry, SessionReader, describe_call, time_of

PERSON = "robin@example.com"
DENIED = "Tempa (universal): only workspace-relative paths are allowed"


def read(harness: str, *records: Any, limit: int | None = None) -> tuple[list[Entry], SessionReader]:
    reader = SessionReader(harness, PERSON, limit)
    made = [entry for n, one in enumerate(records, 1) for entry in reader.read(one, f"s.x.1.{n}")]
    return made, reader


def shown(entries: list[Entry]) -> list[tuple[str, str, str]]:
    return [(entry.kind, entry.actor, entry.text) for entry in entries]


def claude(role: str, *blocks: Any, **fields: Any) -> dict[str, Any]:
    content = blocks[0] if len(blocks) == 1 and isinstance(blocks[0], str) else list(blocks)
    return {
        "type": role,
        "timestamp": "2026-12-01T10:00:00.000Z",
        "message": {"role": role, "content": content},
    } | fields


def use(call: str, name: str, **args: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": call, "name": name, "input": args}


def result(call: str, content: Any, error: bool = False) -> dict[str, Any]:
    return {"type": "tool_result", "tool_use_id": call, "content": content, "is_error": error}


def copilot(kind: str, agent: str | None = None, **data: Any) -> dict[str, Any]:
    event = {"type": kind, "timestamp": "2026-12-01T10:00:00.000Z", "data": data}
    return event | ({"agentId": agent} if agent else {})


def codex(**payload: Any) -> dict[str, Any]:
    return {"type": "response_item", "timestamp": "2026-12-01T10:00:00.000Z", "payload": payload}


# --- Claude Code --------------------------------------------------------------------------------------------


def test_a_claude_code_turn() -> None:
    made, reader = read(
        "claude-code",
        {"type": "mode", "mode": "normal"},
        claude("user", "Fix the total"),
        claude("assistant", {"type": "thinking", "thinking": "Look at the rounding", "signature": "x"}),
        claude("assistant", {"type": "text", "text": "On it."}, use("1", "Bash", command="pytest -q")),
        claude("user", result("1", [{"type": "text", "text": "1 failed"}], error=True)),
        claude(
            "assistant", use("2", "Edit", file_path="a.py", old_string="x = 1", new_string="x = 2\ny = 3")
        ),
        claude("user", result("2", "ok")),
    )
    assert shown(made) == [
        ("prompt", "person", "Fix the total"),
        ("reasoning", "agent", "Look at the rounding"),
        ("answer", "agent", "On it."),
        ("command", "agent", "pytest -q"),
        ("edit", "agent", "a.py\n- x = 1\n+ x = 2\n+ y = 3"),
    ]
    assert made[0].name == PERSON and made[1].reasoning == "recorded"
    failed = made[3].result
    assert failed is not None and (failed.text, failed.error, failed.id) == ("1 failed", True, "s.x.1.5")
    assert made[3].id == "s.x.1.4.1"
    assert reader.skipped == 1  # the harness's own record, counted


def test_reasoning_without_its_text_says_so() -> None:
    made, reader = read(
        "claude-code", claude("assistant", {"type": "thinking", "thinking": "", "signature": "x"})
    )
    assert [(entry.reasoning, entry.text) for entry in made] == [("withheld", "")]
    assert reader.reasoning == {"withheld": 1}


def test_a_refusal_by_tempa_is_tempas_entry_and_the_call_was_not_carried_out() -> None:
    made, _ = read(
        "claude-code",
        claude("assistant", use("1", "Bash", command="cat /etc/hosts")),
        claude("user", result("1", f"PreToolUse:Bash hook error: x\n{DENIED}", error=True)),
    )
    assert [(entry.kind, entry.actor, entry.refused) for entry in made] == [
        ("command", "agent", True),
        ("decision", "tempa", False),
    ]
    assert made[1].tool == "Bash" and made[1].facts == {"decision": "deny"}


@pytest.mark.parametrize(
    "text",
    [
        DENIED,
        f"PreToolUse:Bash hook error: {DENIED}",
        "PreToolUse:Bash hook error: [tempa-launch hook]: tempa-launch: tempa exited with status 127",
        "Tempa: MCP endpoint 'x' is not in your profile.",
        "Tempa is not running: Node.js is missing.",
        "Tempa control plane unreachable; offline rules of cached profile 1: confirm Bash",
        "Tempa rate limit reached, no profile cached: this login never had a profile",
    ],
)
def test_every_form_of_tempas_refusal_is_recognised(text: str) -> None:
    made, _ = read(
        "claude-code",
        claude("assistant", use("1", "Bash", command="make")),
        claude("user", result("1", text, error=True)),
    )
    assert [(entry.kind, entry.refused) for entry in made] == [("command", True), ("decision", False)]


@pytest.mark.parametrize(
    ("text", "error"),
    [(DENIED, False), ("Tempa is a control plane", True), ("see Tempa (git): x", True)],
)
def test_output_that_only_looks_like_tempa_is_just_output(text: str, error: bool) -> None:
    made, _ = read(
        "claude-code",
        claude("assistant", use("1", "Bash", command="cat notes")),
        claude("user", result("1", text, error=error)),
    )
    assert [entry.kind for entry in made] == ["command"]


def test_what_tempa_asked_or_advised_on_a_call_that_went_on_is_shown_once() -> None:
    def hook(event: str, output: str) -> dict[str, Any]:
        about = {"type": "hook_success", "hookEvent": event, "toolUseID": "1", "stdout": output}
        return {"type": "attachment", "attachment": about}

    asked = (
        '{"hookSpecificOutput": {"permissionDecision": "ask", '
        '"permissionDecisionReason": "Tempa (git): push to main?"}}'
    )
    made, reader = read(
        "claude-code",
        claude("assistant", use("1", "Bash", command="git push")),
        hook("PreToolUse", "{}\n"),
        hook("PreToolUse", asked),
        hook("PreToolUse", asked),
        hook("SessionStart", asked),
    )
    assert [(entry.kind, entry.facts) for entry in made[1:]] == [("decision", {"decision": "ask"})]
    assert reader.skipped == 3


def test_a_question_and_the_developers_answer() -> None:
    asked = {"question": "Which rounding?", "options": [{"label": "Half up", "description": "as invoiced"}]}
    made, _ = read(
        "claude-code",
        claude("assistant", use("1", "AskUserQuestion", questions=[asked])),
        claude("user", result("1", "Half up")),
        claude("assistant", use("2", "Bash", command="rm a")),
        claude("user", result("2", "The user doesn't want to proceed with this tool use.", error=True)),
    )
    assert shown(made) == [
        ("question", "agent", "Which rounding?\n- Half up: as invoiced"),
        ("reply", "person", "Half up"),
        ("command", "agent", "rm a"),
        ("reply", "person", "The user doesn't want to proceed with this tool use."),
    ]
    assert made[2].refused


def test_what_claude_code_adds_to_a_turn_is_not_the_developers() -> None:
    made, _ = read(
        "claude-code",
        claude("user", "caveat", isMeta=True),
        claude("user", "summary of before", isCompactSummary=True),
        claude("user", "a task ended", origin={"kind": "task-notification"}),
        claude("user", "<local-command-stdout>Compacted</local-command-stdout>"),
        claude("user", "mine", origin={"kind": "human"}),
    )
    assert [entry.actor for entry in made] == ["harness"] * 4 + ["person"]


def test_a_subagents_prompt_comes_from_the_agent() -> None:
    reader = SessionReader("claude-code", PERSON)
    [task] = reader.read(claude("user", "Find the callers"), "s.x.2.1", "Explore")
    [answer] = reader.read(claude("assistant", {"type": "text", "text": "Two"}), "s.x.2.2", "Explore")
    assert (task.actor, answer.actor, answer.name) == ("agent", "subagent", "Explore")


# --- Copilot ------------------------------------------------------------------------------------------------


def test_a_copilot_turn_with_a_subagent() -> None:
    call = {"toolCallId": "1", "name": "bash", "arguments": {"command": "cat a"}}
    made, _ = read(
        "copilot",
        copilot("session.start", sessionId="x"),
        copilot("user.message", content="Fix the total", transformedContent="<date/> Fix the total"),
        copilot("assistant.message", content="", reasoningText="**Plan**", toolRequests=[call]),
        copilot("tool.execution_start", toolCallId="1", toolName="bash", arguments={"command": "cat a"}),
        copilot(
            "tool.execution_complete",
            toolCallId="1",
            success=True,
            shellExecution={"exitCode": 1},
            result={"content": "no such file"},
        ),
        copilot("assistant.message", content="Not there", reasoningOpaque="x" * 20, toolRequests=[]),
        copilot("subagent.started", "a1", agentDisplayName="history"),
        copilot("user.message", "a1", content="Read the log", source="agent-a1"),
        copilot("assistant.message", "a1", content="Three commits"),
    )
    assert shown(made) == [
        ("prompt", "person", "Fix the total"),
        ("reasoning", "agent", "**Plan**"),
        ("command", "agent", "cat a"),
        ("reasoning", "agent", ""),
        ("answer", "agent", "Not there"),
        ("prompt", "agent", "Read the log"),
        ("answer", "subagent", "Three commits"),
    ]
    assert [entry.reasoning for entry in made if entry.kind == "reasoning"] == ["summary", "withheld"]
    assert made[2].result is not None and made[2].result.error
    assert made[6].name == "history"


def test_only_what_tempa_says_about_a_call_is_a_decision() -> None:
    said = {"additionalContext": "Tempa: first profile for this directory"}
    advice = {"permissionDecision": "allow", "permissionDecisionReason": "Tempa (git): mind the branch"}
    made, _ = read(
        "copilot",
        copilot("hook.end", hookType="sessionStart", success=True, output=said),
        copilot("hook.end", hookType="preToolUse", success=True, output=advice),
    )
    assert [(entry.text, entry.facts) for entry in made] == [
        ("Tempa (git): mind the branch", {"decision": "allow"})
    ]


def test_copilot_says_who_refused_a_call() -> None:
    made, _ = read(
        "copilot",
        copilot("tool.execution_start", toolCallId="1", toolName="apply_patch", arguments="*** Begin Patch"),
        copilot(
            "tool.execution_complete",
            toolCallId="1",
            success=False,
            error={"message": f"Denied by preToolUse hook: {DENIED}", "code": "denied"},
        ),
    )
    assert [(entry.kind, entry.refused) for entry in made] == [("edit", True), ("decision", False)]


# --- Codex --------------------------------------------------------------------------------------------------


def test_a_codex_turn() -> None:
    made, reader = read(
        "codex",
        codex(type="message", role="user", content=[{"type": "input_text", "text": "<environment_context>"}]),
        codex(type="message", role="user", content=[{"type": "input_text", "text": "Fix it"}]),
        {"type": "event_msg", "payload": {"type": "user_message", "message": "Fix it"}},
        codex(type="reasoning", summary=[], encrypted_content="x"),
        codex(type="function_call", call_id="1", name="exec_command", arguments='{"cmd": "ls"}'),
        codex(
            type="function_call_output",
            call_id="1",
            output='{"output": "a.py", "metadata": {"exit_code": 2}}',
        ),
        codex(type="message", role="assistant", content=[{"type": "output_text", "text": "Done"}]),
    )
    assert shown(made) == [
        ("note", "harness", "<environment_context>"),
        ("prompt", "person", "Fix it"),
        ("reasoning", "agent", ""),
        ("command", "agent", "ls"),
        ("answer", "agent", "Done"),
    ]
    assert made[3].result is not None and (made[3].result.text, made[3].result.error) == ("a.py", True)
    assert reader.skipped == 1


# --- any harness --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "record",
    [
        None,
        7,
        [],
        {},
        {"type": "user"},
        {"type": "assistant", "message": {"content": [None, 3, {"type": "tool_use"}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": {"a": [1]}}]}},
        {"type": "assistant.message", "data": {"toolRequests": "x", "content": 3}},
        {"type": "tool.execution_complete", "data": {"success": False}},
        {"type": "response_item", "payload": {"type": "function_call", "arguments": "[" * 100_000}},
        {"type": "attachment", "attachment": {"hookEvent": "PreToolUse", "stdout": "not json"}},
        {"type": ["user"], "timestamp": {"a": 1}},
    ],
)
def test_a_record_of_an_unknown_form_never_stops_the_reading(record: Any) -> None:
    made, _ = read("claude-code", record, claude("user", "still read"))
    assert made[-1].text == "still read"


def test_a_long_text_is_cut_and_says_how_long_it_was() -> None:
    made, _ = read(
        "claude-code",
        claude("assistant", use("1", "Bash", command="x" * 50)),
        claude("user", result("1", "y" * 30)),
        limit=20,
    )
    assert (made[0].text, made[0].length) == ("x" * 20, 50)
    assert made[0].result is not None and (made[0].result.text, made[0].result.length) == ("y" * 20, 30)


def test_a_time_that_is_none_counts_as_no_time() -> None:
    assert time_of("2026-12-01T10:00:00+01:00") == time_of("2026-12-01T09:00:00Z")
    for value in ("0001-01-01T00:00:00+14:00", "2026-12-01T10:00:00", "soon", 5, None):
        assert time_of(value) is None


def test_an_unknown_tool_shows_its_input() -> None:
    assert describe_call("mcp__x__y", {"a": 1}) == ("tool", '{\n  "a": 1\n}')
    assert describe_call("Edit", {"file_path": "a", "odd": 1})[1].startswith("{")


@pytest.mark.parametrize("unit", ["\n", "\n ", "Tempa (", "hook: ", "hook error: ["])
def test_looking_for_tempa_in_a_huge_output_is_quick(unit: str) -> None:
    started = time.monotonic()
    read("claude-code", claude("user", result("1", unit * 500_000, error=True)))
    assert time.monotonic() - started < 2
