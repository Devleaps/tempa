/* Generated from schema/ by `make schema`. Do not edit. */

export type EventType =
  "session.start" | "prompt.submit" | "tool.pre" | "tool.post" | "turn.stop" | "session.end";
export type Harness = "claude-code" | "codex" | "gemini-cli" | "copilot" | "antigravity";
/**
 * Tempa's harness-neutral tool vocabulary. Unset on events from CLI 0.1.x: the server derives it from the Claude Code name.
 */
export type ToolKind = "shell" | "read" | "write" | "edit" | "search" | "fetch" | "mcp" | "agent" | "other";

/**
 * One harness event in Tempa's own normalised model. Harness adapters translate to and from it.
 */
export interface TempaEvent {
  type: EventType;
  harness: Harness;
  harness_version: string;
  session_id: string;
  /**
   * Working directory of the session
   */
  cwd: string;
  /**
   * Normalised git remote, for example github.com/Devleaps/shop. Null outside a git repo.
   */
  repo?: string | null;
  timestamp?: string;
  tool?: Tool;
  /**
   * The user prompt. Redacted to null by default; only sent when the profile turns prompt capture on.
   */
  prompt?: string | null;
  /**
   * Why a session ended or a turn stopped, when the harness reports it
   */
  reason?: string | null;
}
export interface Tool {
  /**
   * Harness tool name, for example Bash, Edit or mcp__brain__search
   */
  name: string;
  kind?: ToolKind;
  mcp?: McpTool;
  /**
   * The tool's arguments as the harness sent them. For kind shell the adapter puts the command line in `command`.
   */
  input: {
    [k: string]: unknown;
  };
  /**
   * Tool result, only on tool.post
   */
  response?: {
    [k: string]: unknown;
  } | null;
}
/**
 * An MCP tool call, parsed from the harness's tool name. Only with kind mcp.
 */
export interface McpTool {
  /**
   * The MCP server as the harness names it, for example tempa, plugin_tempa_tempa or github
   */
  server: string;
  /**
   * For the tempa proxy: the profile's MCP endpoint. Null for the proxy's own tools and for other servers.
   */
  endpoint?: string | null;
  /**
   * The tool on the server (on the endpoint, for the tempa proxy)
   */
  tool: string;
}
