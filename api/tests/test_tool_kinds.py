"""Policies on Tempa's tool vocabulary (TEMPA-125): one rule for every harness, old events still work."""

from typing import Any

import pytest

from tempa_api.policy_engine import decide
from tempa_api.schema.event import TempaEvent, Tool
from tempa_api.tool_kinds import CLAUDE_CODE_TOOL_KINDS, classify, command_line, parse_claude_mcp_name
from tests.test_policy_engine import BUNDLES, profile


def event(
    harness: str,
    name: str,
    tool_input: dict[str, Any],
    kind: str | None = None,
    mcp: dict[str, Any] | None = None,
    type_: str = "tool.pre",
    response: dict[str, Any] | None = None,
) -> TempaEvent:
    tool: dict[str, Any] = {"name": name, "input": tool_input, "response": response}
    if kind is not None:
        tool["kind"] = kind
    if mcp is not None:
        tool["mcp"] = mcp
    return TempaEvent.model_validate(
        {
            "type": type_,
            "harness": harness,
            "harness_version": "1",
            "session_id": "s1",
            "cwd": "/workspace",
            "repo": "github.com/devleaps/shop",
            "tool": tool,
        }
    )


# One shell call per harness, as each adapter sends it: Claude Code from CLI 0.1.x (no kind) and today,
# Gemini's run_shell_command, Codex's hook name (Bash) and its exec_command function (cmd, normalised into
# command by the adapter, or not).
SHELL_CALLS = [
    pytest.param("claude-code", "Bash", "command", None, id="claude-code-0.1.x"),
    pytest.param("claude-code", "Bash", "command", "shell", id="claude-code"),
    pytest.param("gemini-cli", "run_shell_command", "command", "shell", id="gemini-cli"),
    pytest.param("codex", "Bash", "command", "shell", id="codex-hook"),
    pytest.param("codex", "exec_command", "cmd+command", "shell", id="codex-exec_command"),
    pytest.param("codex", "exec_command", "cmd", "shell", id="codex-exec_command-raw"),
    pytest.param("copilot", "bash", "command", "shell", id="copilot"),
]


def shell(harness: str, name: str, keys: str, kind: str | None, command: str, default: str = "ask") -> Any:
    tool_input = {key: command for key in keys.split("+")}
    return decide(
        event(harness, name, tool_input, kind), profile(["universal", "python_uv"], default), BUNDLES
    )


@pytest.mark.parametrize(("harness", "name", "keys", "kind"), SHELL_CALLS)
def test_one_shell_policy_blocks_the_same_command_in_every_harness(
    harness: str, name: str, keys: str, kind: str | None
) -> None:
    d = shell(harness, name, keys, kind, "git push --force origin main")
    assert d.decision == "deny"
    assert d.reason and "force" in d.reason.lower()
    assert d.policy_ids == ["universal"]
    assert shell(harness, name, keys, kind, "pip install requests").policy_ids == ["python_uv"]


@pytest.mark.parametrize(("harness", "name", "keys", "kind"), SHELL_CALLS)
def test_shell_rules_allow_and_default_alike(harness: str, name: str, keys: str, kind: str | None) -> None:
    assert shell(harness, name, keys, kind, "git status").decision == "allow"
    d = shell(harness, name, keys, kind, "frobnicate --hard", default="deny")
    assert (d.decision, d.policy_ids) == ("deny", ["tempa/default-decision"])


def test_codex_argv_command_is_one_command_line() -> None:
    e = event("codex", "shell", {"command": ["bash", "-lc", "git push --force origin main"]}, "shell")
    assert decide(e, profile(["universal"]), BUNDLES).decision == "deny"


def test_an_event_without_kind_is_read_with_claude_code_names() -> None:
    # CLI 0.1.x only speaks Claude Code; a non-Claude name without a kind is `other`: no opinion.
    e = event("gemini-cli", "run_shell_command", {"command": "git push --force"})
    assert decide(e, profile(["universal"]), BUNDLES).decision == "defer"


@pytest.mark.parametrize(
    ("harness", "name", "kind"),
    [
        ("claude-code", "Grep", None),
        ("claude-code", "Read", "read"),
        ("claude-code", "TodoWrite", None),
        ("gemini-cli", "read_file", "read"),
        ("gemini-cli", "grep_search", "search"),
        ("copilot", "view", "read"),
    ],
)
def test_read_and_search_kinds_are_allowed(harness: str, name: str, kind: str | None) -> None:
    d = decide(event(harness, name, {}, kind), profile(["universal"]), BUNDLES)
    assert (d.decision, d.policy_ids) == ("allow", [])


@pytest.mark.parametrize(
    ("harness", "name", "kind"),
    [
        ("claude-code", "WebFetch", None),
        ("gemini-cli", "web_fetch", "fetch"),
        ("copilot", "web_fetch", "fetch"),
    ],
)
def test_fetch_rules_by_kind(harness: str, name: str, kind: str | None) -> None:
    p = profile(["universal"])
    docs = decide(event(harness, name, {"url": "https://docs.anthropic.com/x"}, kind), p, BUNDLES)
    other = decide(event(harness, name, {"url": "https://example.org"}, kind), p, BUNDLES)
    assert (docs.decision, other.decision) == ("allow", "defer")


PYTHON_EDIT = {
    "structuredPatch": [
        {
            "oldStart": 1,
            "oldLines": 0,
            "newStart": 1,
            "newLines": 8,
            "lines": ["+# a", "+a = 1", "+# b", "+b = 2", "+# c", "+c = 3", "+# d", "+print(a + b + c)"],
        }
    ]
}


@pytest.mark.parametrize(
    ("harness", "name", "kind"),
    [
        ("claude-code", "Edit", None),
        ("claude-code", "Write", "write"),
        ("gemini-cli", "replace", "edit"),
        ("gemini-cli", "write_file", "write"),
    ],
)
def test_edit_guidance_for_write_and_edit_kinds(harness: str, name: str, kind: str | None) -> None:
    e = event(
        harness, name, {"file_path": "/workspace/app.py"}, kind, type_="tool.post", response=PYTHON_EDIT
    )
    d = decide(e, profile(["universal"]), BUNDLES)
    assert (d.decision, d.policy_ids) == ("guidance", ["universal"])


def test_other_kinds_have_no_opinion() -> None:
    for harness, name, kind in [
        ("claude-code", "Task", None),
        ("copilot", "task", "agent"),
        ("codex", "x", "other"),
    ]:
        e = event(harness, name, {"command": "git push --force"}, kind)
        assert decide(e, profile(["universal"]), BUNDLES).decision == "defer"


def mcp_tool(server: str, endpoint: str | None, tool: str) -> dict[str, Any]:
    return {"server": server, "endpoint": endpoint, "tool": tool}


@pytest.mark.parametrize(
    ("harness", "name", "mcp", "expected", "words"),
    [
        (
            "gemini-cli",
            "mcp_tempa_company-docs__search",
            mcp_tool("tempa", "company-docs", "search"),
            "allow",
            "in your Tempa profile",
        ),
        (
            "gemini-cli",
            "mcp_tempa_company-docs__delete",
            mcp_tool("tempa", "company-docs", "delete"),
            "deny",
            "not on the allowlist",
        ),
        (
            "gemini-cli",
            "mcp_tempa_work_item",
            mcp_tool("tempa", None, "work_item"),
            "allow",
            "Tempa's own tool",
        ),
        (
            "gemini-cli",
            "mcp_github_create_issue",
            {"server": "github", "tool": "create_issue"},
            "deny",
            "not part of your Tempa profile",
        ),
        (
            "codex",
            "mcp__tempa__crm__search",
            mcp_tool("tempa", "crm", "search"),
            "deny",
            "not in your profile",
        ),
        ("claude-code", "mcp__tempa__x", mcp_tool("tempa", None, "x"), "deny", "does not name"),
        ("copilot", "github-create_issue", None, "deny", "cannot place"),
    ],
)
def test_mcp_allowlist_on_the_structured_tool(
    harness: str, name: str, mcp: dict[str, Any] | None, expected: str, words: str
) -> None:
    p = profile(["universal"], mcp=[{"name": "company-docs", "tools": ["search"]}])
    d = decide(event(harness, name, {}, "mcp", mcp), p, BUNDLES)
    assert (d.decision, d.policy_ids) == (expected, ["tempa/mcp-allowlist"])
    assert d.reason and words in d.reason


def test_an_mcp_tool_tempa_cannot_place_is_left_to_the_harness_when_external_mcp_is_allowed() -> None:
    p = profile(["universal"])
    p.policies.allow_external_mcp = True
    assert decide(event("copilot", "github-create_issue", {}, "mcp"), p, BUNDLES).decision == "defer"


# --- the pure parts ----------------------------------------------------------------------------------------


def test_claude_code_table_matches_the_old_hard_coded_lists() -> None:
    read_only = {n for n, k in CLAUDE_CODE_TOOL_KINDS.items() if k in ("read", "search")}
    assert read_only | {"TodoWrite"} == {"Read", "Glob", "Grep", "LS", "NotebookRead", "TodoWrite"}
    assert CLAUDE_CODE_TOOL_KINDS["Bash"] == "shell"
    assert {"Edit", "Write", "MultiEdit"} <= {
        n for n, k in CLAUDE_CODE_TOOL_KINDS.items() if k in ("write", "edit")
    }


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("mcp__tempa__company-docs__search", ("tempa", "company-docs", "search")),
        ("mcp__tempa__crm__deals__list", ("tempa", "crm", "deals__list")),
        ("mcp__tempa__work_item", ("tempa", None, "work_item")),
        ("mcp__tempa__", ("tempa", None, "")),
        ("mcp__github__create_issue", ("github", None, "create_issue")),
        ("mcp__tempa", None),
        ("Bash", None),
    ],
)
def test_parse_claude_mcp_name(name: str, expected: tuple[str, str | None, str] | None) -> None:
    parsed = parse_claude_mcp_name(name)
    assert (None if parsed is None else (parsed.server, parsed.endpoint, parsed.tool)) == expected


def test_classify_prefers_the_events_kind_and_derives_it_otherwise() -> None:
    assert classify(Tool(name="Bash", input={})).kind == "shell"
    assert classify(Tool(name="run_shell_command", input={}, kind="shell")).kind == "shell"
    assert classify(Tool(name="run_shell_command", input={})).kind == "other"
    derived = classify(Tool(name="mcp__tempa__a__b", input={}))
    assert derived.kind == "mcp" and derived.mcp and derived.mcp.endpoint == "a"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("git status", "git status"),
        (["bash", "-lc", "ls | wc -l"], "ls | wc -l"),
        (["git", "commit", "-m", "a b"], "git commit -m 'a b'"),
        ([], None),
        (3, None),
    ],
)
def test_command_line(value: object, expected: str | None) -> None:
    assert command_line(value) == expected
