# Generated from schema/event.json by `make schema`. Do not edit.

from __future__ import annotations

from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class McpTool(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    server: str = Field(
        ...,
        description="The MCP server as the harness names it, for example tempa, plugin_tempa_tempa or github",
    )
    endpoint: str | None = Field(
        None,
        description="For the tempa proxy: the profile's MCP endpoint. Null for the proxy's own tools and for other servers.",
    )
    tool: str = Field(..., description="The tool on the server (on the endpoint, for the tempa proxy)")


class Tool(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    name: str = Field(..., description="Harness tool name, for example Bash, Edit or mcp__brain__search")
    kind: Literal["shell", "read", "write", "edit", "search", "fetch", "mcp", "agent", "other"] | None = (
        Field(
            None,
            description="Tempa's harness-neutral tool vocabulary. Unset on events from CLI 0.1.x: the server derives it from the Claude Code name.",
        )
    )
    mcp: McpTool | None = None
    input: dict[str, Any] = Field(
        ...,
        description="The tool's arguments as the harness sent them. For kind shell the adapter puts the command line in `command`.",
    )
    response: dict[str, Any] | None = Field(None, description="Tool result, only on tool.post")


class TempaEvent(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    type: Literal["session.start", "prompt.submit", "tool.pre", "tool.post", "turn.stop", "session.end"]
    harness: Literal["claude-code", "codex", "gemini-cli", "copilot", "antigravity"]
    harness_version: str
    session_id: str = Field(..., min_length=1)
    cwd: str = Field(..., description="Working directory of the session")
    repo: str | None = Field(
        None,
        description="Normalised git remote, for example github.com/Devleaps/shop. Null outside a git repo.",
    )
    timestamp: AwareDatetime | None = None
    tool: Tool | None = None
    prompt: str | None = Field(
        None,
        description="The user prompt. Redacted to null by default; only sent when the profile turns prompt capture on.",
    )
    reason: str | None = Field(
        None, description="Why a session ended or a turn stopped, when the harness reports it"
    )
