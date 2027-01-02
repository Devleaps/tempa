"""What a transcript's records say, as the entries of a timeline (docs/telemetry.md "The timeline"). Pure.

Every harness writes its own JSONL. A `SessionReader` reads the records of one session in order and returns
entries of the same shape for all of them: who or what an entry came from, what it is, its text, and the id of
the record it was read from. It reads Claude Code's records, Copilot's events and Codex's rollout items, told
apart by their shape.

Only what was recorded: nothing is summarised or guessed. A record that is the harness's own bookkeeping makes
no entry and is counted (`SessionReader.skipped`). The text is what the developer and the agent wrote: data,
never markup or instructions.
"""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

Kind = Literal[
    "prompt",
    "answer",
    "reasoning",
    "question",
    "reply",
    "edit",
    "command",
    "tool",
    "decision",
    "commit",
    "push",
    "check",
    "declaration",
    "merge",
    "missing",
    "note",
]
Actor = Literal["person", "agent", "subagent", "harness", "tempa", "host", "unknown"]
Reasoning = Literal["recorded", "summary", "withheld"]
"""What the harness kept of the reasoning: its text, a summary of it, or only that there was some."""


@dataclass
class Result:
    """What came back from a tool call."""

    id: str
    text: str
    error: bool = False
    at: datetime | None = None
    length: int | None = None
    """How long the text is in full, where it was cut."""


@dataclass
class Entry:
    id: str
    kind: Kind
    text: str
    actor: Actor
    name: str | None = None
    """The person, the subagent or the harness."""
    at: datetime | None = None
    length: int | None = None
    tool: str | None = None
    result: Result | None = None
    refused: bool = False
    """The call was not carried out."""
    reasoning: Reasoning | None = None
    session: str | None = None
    commits: list[str] = field(default_factory=list)
    sessions: list[str] = field(default_factory=list)
    """A commit's sessions."""
    facts: dict[str, Any] = field(default_factory=dict)


COMMANDS = frozenset(
    ("Bash", "PowerShell", "bash", "powershell", "shell", "local_shell", "exec_command", "run_shell_command")
)
EDITS = frozenset(
    (
        "Edit",
        "MultiEdit",
        "Write",
        "NotebookEdit",
        "edit",
        "create",
        "str_replace_editor",
        "str_replace_based_edit_tool",
        "apply_patch",
        "write_file",
        "replace",
    )
)
QUESTIONS = frozenset(("AskUserQuestion", "ExitPlanMode", "ask_user", "request_user_input"))

_TEMPA = re.compile(
    r"(?:^|\n|hook: |hook error: (?:\[[^\]\n]{0,200}\]: )?)[ \t]{0,8}"
    r"(?:Tempa(?: \([^)\n]{0,100}\)| offline| is not running)?:"
    r"|Tempa (?:control plane (?:unreachable|rejected|failed)|rate limit reached|organisation suspended)"
    r"|tempa-launch(?:\.mjs)?: )"
)
"""Tempa's own word on a tool call: how the reasons of its hook and its launcher start, a policy's and those
of a call it could not check. The harness may put "Denied by preToolUse hook: " or "PreToolUse:Bash hook
error: " before it."""
_TOOL_HOOKS = ("PreToolUse", "PostToolUse", "preToolUse", "postToolUse")
_ADDED = ("<system-reminder>", "<local-command-stdout>", "<local-command-stderr>", "<local-command-caveat>")
"""How what Claude Code itself puts in the developer's turn starts."""
_PERSON_REFUSED = "The user doesn't want to"
"""How Claude Code starts the result of a call that the developer turned down."""


def time_of(value: Any) -> datetime | None:
    """A record's own time; None without one, without a zone, or when it is no time at all."""
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(UTC) if at.tzinfo else None
    except (ValueError, OverflowError):
        return None


def as_text(value: Any) -> str:
    """Content as text: a string, the text blocks of a list, or JSON."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n".join(_block_text(item) for item in value)
    return json.dumps(value, ensure_ascii=False, indent=2)


def _block_text(block: Any) -> str:
    if isinstance(block, Mapping) and isinstance(block.get("text"), str):
        return str(block["text"])
    return block if isinstance(block, str) else json.dumps(block, ensure_ascii=False)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _first(args: Mapping[str, Any], *names: str) -> str | None:
    return next((args[name] for name in names if isinstance(args.get(name), str)), None)


def _marked(text: str, mark: str) -> str:
    return "\n".join(f"{mark} {line}" for line in text.split("\n"))


def _command_text(args: Mapping[str, Any]) -> str | None:
    command = args.get("command", args.get("cmd"))
    if isinstance(command, list):
        return " ".join(str(word) for word in command)
    return command if isinstance(command, str) else None


def _edit_text(args: Mapping[str, Any]) -> str | None:
    """A file with what was taken out and put in; None for a form this does not know."""
    path = _first(args, "file_path", "path", "notebook_path")
    if path is None:
        return None
    changes = args.get("edits")
    lines = [path]
    for change in changes if isinstance(changes, list) else [args]:
        known = _mapping(change)
        old = _first(known, "old_string", "old_str")
        new = _first(known, "new_string", "new_str", "content", "file_text", "new_source")
        if old is None and new is None:
            return None
        lines += [_marked(old, "-")] if old else []
        lines += [_marked(new, "+")] if new else []
    return "\n".join(lines)


def _question_text(args: Mapping[str, Any]) -> str | None:
    asked = args.get("questions")
    if not isinstance(asked, list):
        return _first(args, "question", "plan")
    lines: list[str] = []
    for one in map(_mapping, asked):
        lines.append(str(one.get("question", "")))
        options = one.get("options")
        for option in options if isinstance(options, list) else []:
            known = _mapping(option)
            about = known.get("description")
            label = str(known.get("label", option))
            lines.append(f"- {label}: {about}" if about else f"- {label}")
    return "\n".join(lines)


_CALLS: tuple[tuple[frozenset[str], Kind, Callable[[Mapping[str, Any]], str | None]], ...] = (
    (COMMANDS, "command", _command_text),
    (EDITS, "edit", _edit_text),
    (QUESTIONS, "question", _question_text),
)


def _arguments(value: Any) -> Any:
    """A call's arguments; Codex writes them as JSON in a string, a patch is a string of its own."""
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except (ValueError, RecursionError):
        return value
    return parsed if isinstance(parsed, dict) else value


def describe_call(tool: str, arguments: Any) -> tuple[Kind, str]:
    """What kind of call it is and its input as readable text, in full."""
    args = _arguments(arguments)
    for names, kind, read in _CALLS:
        if tool in names:
            text = args if isinstance(args, str) else read(_mapping(args))
            return kind, text if text is not None else as_text(args)
    return "tool", as_text(args)


@dataclass
class _Record:
    """One record while it is read: its own id, the next entry's number, and who its entries come from."""

    id: str
    at: datetime | None
    agent: str | None
    made: list[Entry] = field(default_factory=list)


class SessionReader:
    """Reads one session's records in order. `person` is who the session belongs to; texts are cut after
    `limit` characters (None: never)."""

    def __init__(self, harness: str, person: str | None, limit: int | None = None) -> None:
        self.harness = harness
        self.person = person
        self.limit = limit
        self.skipped = 0
        self.reasoning: dict[Reasoning, int] = {}
        self._calls: dict[str, Entry] = {}
        self._agents: dict[str, str] = {}
        self._told: set[tuple[str, str]] = set()

    def read(self, record: Any, record_id: str, agent: str | None = None) -> list[Entry]:
        """The entries of one record, in its order; `agent` is the subagent whose file it is from."""
        if not isinstance(record, Mapping):
            self.skipped += 1
            return []
        now = _Record(record_id, time_of(record.get("timestamp")), agent)
        known = len(self._told)
        handled = self._read(record, now)
        if not now.made and not handled and len(self._told) == known:
            self.skipped += 1
        return now.made

    def _read(self, record: Mapping[str, Any], now: _Record) -> bool:
        """Whether the record said something, also when that belongs to an earlier entry (a result)."""
        kind = record.get("type")
        if kind == "tempa.omitted":
            size = record.get("bytes")
            self._add(now, "missing", f"One line of {size} bytes was too long to upload", "harness")
        elif kind in ("user", "assistant"):
            return self._claude_message(record, now)
        elif kind == "attachment":
            self._claude_hook(_mapping(record.get("attachment")), now)
        elif kind == "system":
            self._claude_system(record, now)
        elif isinstance(record.get("data"), Mapping):
            return self._copilot(str(kind), record, now)
        elif isinstance(record.get("payload"), Mapping):
            return self._codex(record["payload"], now)
        elif kind is None and isinstance(record.get("text"), str):
            self._add(now, "note", record["text"], "harness")
        return False

    # --- entries --------------------------------------------------------------------------------------------

    def _cut(self, text: str) -> tuple[str, int | None]:
        if self.limit is None or len(text) <= self.limit:
            return text, None
        return text[: self.limit], len(text)

    def _came_back(self, now: _Record, text: str, error: bool) -> Result:
        shown, length = self._cut(text)
        return Result(now.id, shown, error, now.at, length)

    def _add(self, now: _Record, kind: Kind, text: str, actor: Actor, **more: Any) -> Entry:
        names: dict[str, str | None] = {"person": self.person, "subagent": now.agent, "harness": self.harness}
        if actor == "agent" and now.agent:
            actor = "subagent"
        name = names.get(actor, self.harness if actor == "agent" else None)
        shown, length = self._cut(text)
        entry = Entry(f"{now.id}.{len(now.made)}", kind, shown, actor, name, now.at, length, **more)
        now.made.append(entry)
        return entry

    def _reason(self, now: _Record, text: str | None, kept: Reasoning) -> None:
        state: Reasoning = kept if text and text.strip() else "withheld"
        self.reasoning[state] = self.reasoning.get(state, 0) + 1
        self._add(now, "reasoning", text or "", "agent", reasoning=state)

    def _call(self, now: _Record, call_id: Any, tool: Any, arguments: Any) -> None:
        """A tool call, once: Copilot writes it in the answer and again when it starts."""
        key = str(call_id)
        if call_id is not None and key in self._calls:
            return
        name = str(tool or "tool")
        kind, text = describe_call(name, arguments)
        entry = self._add(now, kind, text, "agent", tool=name)
        if call_id is not None:
            self._calls[key] = entry

    def _result(self, now: _Record, call_id: Any, text: str, error: bool) -> None:
        """A call's result goes with the call; what Tempa or the developer said about it is its own entry."""
        call = self._calls.get(str(call_id))
        tool = call.tool if call else None
        if error and _TEMPA.search(text):
            self._add(now, "decision", text, "tempa", tool=tool, facts={"decision": "deny"})
            if call:
                call.refused = True
            return
        refused = error and text.startswith(_PERSON_REFUSED)
        if refused or (call is not None and call.kind == "question"):
            self._add(now, "reply", text, "person", tool=tool)
            if call and refused:
                call.refused = True
            return
        if call is None:
            self._add(now, "tool", "", "agent", result=self._came_back(now, text, error))
        else:
            call.result = self._came_back(now, text, error)

    def _hook_output(self, now: _Record, call_id: Any, output: Mapping[str, Any]) -> None:
        """What Tempa's hook said about a call that went on: an ask, an allow with a reason, or guidance. A
        refusal is in the call's result, where the agent read it."""
        decision = output.get("permissionDecision")
        said = _string(output.get("permissionDecisionReason")) or _string(output.get("additionalContext"))
        if said is None or decision == "deny" or not _TEMPA.search(said):
            return
        key = (str(call_id), said)
        if key in self._told:
            return
        self._told.add(key)
        call = self._calls.get(str(call_id))
        facts = {"decision": decision if decision in ("ask", "allow") else "guidance"}
        self._add(now, "decision", said, "tempa", tool=call.tool if call else None, facts=facts)

    # --- Claude Code ----------------------------------------------------------------------------------------

    def _claude_message(self, record: Mapping[str, Any], now: _Record) -> bool:
        message = _mapping(record.get("message"))
        role = message.get("role", record.get("type"))
        content = message.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        known = False
        for block in map(_mapping, blocks if isinstance(blocks, list) else []):
            known = self._claude_block(record, str(role), block, now) or known
        return known

    def _claude_block(
        self, record: Mapping[str, Any], role: str, block: Mapping[str, Any], now: _Record
    ) -> bool:
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            if role == "assistant":
                self._add(now, "answer", block["text"], "agent")
            else:
                self._claude_prompt(record, block["text"], now)
        elif kind in ("thinking", "redacted_thinking"):
            self._reason(now, _string(block.get("thinking")), "recorded")
        elif kind == "tool_use":
            self._call(now, block.get("id"), block.get("name"), block.get("input"))
        elif kind == "tool_result":
            text = as_text(block.get("content"))
            self._result(now, block.get("tool_use_id"), text, block.get("is_error") is True)
        elif role == "user" and kind in ("image", "document"):
            self._add(now, "prompt", f"[{kind}, in the original record]", "person")
        else:
            return False
        return True

    def _claude_prompt(self, record: Mapping[str, Any], text: str, now: _Record) -> None:
        """What is in the developer's turn: theirs, the agent's task for a subagent, or Claude Code's."""
        origin = _mapping(record.get("origin")).get("kind")
        added = record.get("isMeta") is True or record.get("isCompactSummary") is True
        added = added or text.startswith(_ADDED)
        if added or (isinstance(origin, str) and origin != "human"):
            self._add(now, "note", text, "harness")
        elif now.agent or record.get("isSidechain") is True:
            self._add(now, "prompt", text, "agent").actor = "agent"
            now.made[-1].name = self.harness
        else:
            self._add(now, "prompt", text, "person")

    def _claude_hook(self, attachment: Mapping[str, Any], now: _Record) -> None:
        if attachment.get("hookEvent") not in _TOOL_HOOKS:
            return
        said = _mapping(_arguments(attachment.get("stdout")))
        self._hook_output(now, attachment.get("toolUseID"), _mapping(said.get("hookSpecificOutput")))

    def _claude_system(self, record: Mapping[str, Any], now: _Record) -> None:
        if text := _string(record.get("content")):
            self._add(now, "note", text, "harness")

    # --- Copilot --------------------------------------------------------------------------------------------

    def _copilot(self, kind: str, record: Mapping[str, Any], now: _Record) -> bool:
        data = _mapping(record.get("data"))
        agent = _string(record.get("agentId"))
        if kind == "subagent.started" and agent:
            self._agents[agent] = _string(data.get("agentDisplayName")) or agent
            return False
        if agent:
            now.agent = self._agents.get(agent, now.agent or agent)
        if kind == "user.message":
            self._copilot_prompt(data, now)
        elif kind == "assistant.message":
            self._copilot_answer(data, now)
            return True
        elif kind == "tool.execution_start":
            self._call(now, data.get("toolCallId"), data.get("toolName"), data.get("arguments"))
            return True
        elif kind == "tool.execution_complete":
            self._copilot_result(data, now)
            return True
        elif kind == "hook.end" and data.get("hookType") in _TOOL_HOOKS:
            self._hook_output(now, data.get("toolCallId"), _mapping(data.get("output")))
        elif kind in ("session.error", "abort", "session.compaction_complete"):
            said = _first(data, "message", "reason", "summaryContent")
            self._add(now, "note", said or kind, "harness")
        return False

    def _copilot_prompt(self, data: Mapping[str, Any], now: _Record) -> None:
        text = as_text(data.get("content"))
        source = _string(data.get("source")) or ""
        if now.agent or source.startswith("agent-"):
            self._add(now, "prompt", text, "agent").actor = "agent"
            now.made[-1].name = self.harness
        elif source and source != "user":
            self._add(now, "note", text, "harness")
        else:
            self._add(now, "prompt", text, "person")

    def _copilot_answer(self, data: Mapping[str, Any], now: _Record) -> None:
        text = _string(data.get("reasoningText"))
        if text or data.get("reasoningOpaque") or data.get("encryptedContent"):
            self._reason(now, text, "summary")
        if answer := _string(data.get("content")):
            self._add(now, "answer", answer, "agent")
        requests = data.get("toolRequests")
        for request in map(_mapping, requests if isinstance(requests, list) else []):
            self._call(now, request.get("toolCallId"), request.get("name"), request.get("arguments"))

    def _copilot_result(self, data: Mapping[str, Any], now: _Record) -> None:
        failed = data.get("success") is False
        error, result = _mapping(data.get("error")), _mapping(data.get("result"))
        said = error.get("message") if failed and error else result.get("content", data.get("result"))
        code = _mapping(data.get("shellExecution")).get("exitCode")
        wrong = failed or (isinstance(code, int) and code != 0)
        self._result(now, data.get("toolCallId"), as_text(said), wrong)

    # --- Codex ----------------------------------------------------------------------------------------------

    def _codex(self, item: Mapping[str, Any], now: _Record) -> bool:
        """The items sent to and by the model. Codex's `event_msg` records repeat them and are not read."""
        kind = item.get("type")
        if kind == "message":
            return self._codex_message(item, now)
        if kind == "reasoning":
            self._reason(now, as_text(item.get("summary") or None), "summary")
        elif kind in ("function_call", "custom_tool_call"):
            self._call(now, item.get("call_id"), item.get("name"), item.get("arguments", item.get("input")))
        elif kind == "local_shell_call":
            self._call(now, item.get("call_id"), "local_shell", item.get("action"))
        elif kind in ("function_call_output", "custom_tool_call_output"):
            text, error = _codex_output(item.get("output"))
            self._result(now, item.get("call_id"), text, error)
        else:
            return False
        return True

    def _codex_message(self, item: Mapping[str, Any], now: _Record) -> bool:
        text, role = as_text(item.get("content")), item.get("role")
        if role == "assistant":
            self._add(now, "answer", text, "agent")
        elif role == "user":
            added = text.startswith(("<", "# AGENTS.md"))
            self._add(now, "note" if added else "prompt", text, "harness" if added else "person")
        else:
            return False
        return True


def _codex_output(output: Any) -> tuple[str, bool]:
    """A call's output and whether it failed: Codex wraps a command's in JSON with its exit code."""
    parsed = _arguments(output)
    if not isinstance(parsed, Mapping) or "output" not in parsed:
        text = as_text(output)
        return text, _TEMPA.search(text) is not None
    code = _mapping(parsed.get("metadata")).get("exit_code")
    return as_text(parsed["output"]), isinstance(code, int) and code != 0
