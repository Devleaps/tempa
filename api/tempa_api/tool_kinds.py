"""Tempa's harness-neutral tool vocabulary on the server (TEMPA-125). Pure.

The CLI's harness adapter puts each tool call in the vocabulary (`tool.kind`, `tool.mcp`, the shell command in
`tool.input.command`; tables in client/src/harness/tools.ts, docs/harnesses.md). Events from CLI 0.1.x have no
kind: those only come from Claude Code, so the kind is derived from the Claude Code name.
"""

import re
import shlex
from dataclasses import dataclass
from typing import Any, Literal, get_args

from tempa_api.schema.event import McpTool, Tool

ToolKind = Literal["shell", "read", "write", "edit", "search", "fetch", "mcp", "agent", "other"]
TOOL_KINDS: tuple[ToolKind, ...] = get_args(ToolKind)

# The same table as CLAUDE_CODE_TOOLS in client/src/harness/tools.ts.
CLAUDE_CODE_TOOL_KINDS: dict[str, ToolKind] = {
    "Bash": "shell",
    "Read": "read",
    "NotebookRead": "read",
    "Write": "write",
    "Edit": "edit",
    "MultiEdit": "edit",
    "NotebookEdit": "edit",
    "Glob": "search",
    "Grep": "search",
    "LS": "search",
    "WebFetch": "fetch",
    "WebSearch": "fetch",
    "Task": "agent",
    "Agent": "agent",
}

# Tools that only change the harness's own session state (kind `other`), allowed like reads: Claude Code's
# TodoWrite, Codex's update_plan, Gemini's write_todos.
SESSION_TOOLS = frozenset({"TodoWrite", "update_plan", "write_todos"})

READ_ONLY_KINDS: frozenset[str] = frozenset({"read", "search"})
FILE_EDIT_KINDS: frozenset[str] = frozenset({"write", "edit"})

MCP_PROXY_SERVER = "tempa"
# Claude Code names a plugin's MCP server plugin_<plugin>_<server>, so the proxy may show up either way.
MCP_PROXY_NAMES = frozenset({MCP_PROXY_SERVER, f"plugin_tempa_{MCP_PROXY_SERVER}"})

_CLAUDE_MCP = re.compile(r"^mcp__(.+?)__(.*)$", re.DOTALL)
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})


@dataclass(frozen=True)
class Classified:
    kind: ToolKind
    mcp: McpTool | None = None


def parse_claude_mcp_name(name: str) -> McpTool | None:
    """`mcp__<server>__<rest>`; for the tempa proxy the rest is `<endpoint>__<tool>` (or an own tool)."""
    match = _CLAUDE_MCP.match(name)
    if match is None:
        return None
    server, rest = match.group(1), match.group(2)
    if server in MCP_PROXY_NAMES and "__" in rest:
        endpoint, tool = rest.split("__", 1)
        return McpTool(server=server, endpoint=endpoint, tool=tool)
    return McpTool(server=server, endpoint=None, tool=rest)


def classify(tool: Tool) -> Classified:
    """The event's kind and MCP tool, or derived from the Claude Code name when the event has none."""
    if tool.kind is not None:
        mcp = tool.mcp if tool.mcp is not None or tool.kind != "mcp" else parse_claude_mcp_name(tool.name)
        return Classified(tool.kind, mcp if tool.kind == "mcp" else None)
    mcp = parse_claude_mcp_name(tool.name)
    if mcp is not None:
        return Classified("mcp", mcp)
    return Classified(CLAUDE_CODE_TOOL_KINDS.get(tool.name, "other"))


def command_line(value: object) -> str | None:
    """A command line from a string or an argv list (`["bash", "-lc", script]` is the script itself)."""
    if isinstance(value, str):
        return value
    if not isinstance(value, list) or not value or not all(isinstance(w, str) for w in value):
        return None
    shell = value[0].rsplit("/", 1)[-1]
    if len(value) == 3 and shell in _SHELLS and value[1] in ("-c", "-lc"):
        return str(value[2])
    return shlex.join(value)


def shell_command(tool_input: dict[str, Any]) -> str | None:
    """The command of a shell call: `command` as the adapter normalised it, else Codex's `cmd`."""
    for key in ("command", "cmd"):
        command = command_line(tool_input.get(key))
        if command is not None:
            return command
    return None
