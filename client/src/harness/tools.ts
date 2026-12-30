// Tempa's harness-neutral tool vocabulary (TEMPA-125): every harness tool name maps onto one kind, so policies
// are written once. One table per harness, as data next to the capability matrices. Claude Code's table is used
// by the hook today; the Codex, Gemini CLI and Copilot tables come from the research in TEMPA-E14, TEMPA-E15 and
// TEMPA-E16 (2026-10-31) and are wired up by each harness's hook adapter story. See docs/harnesses.md.
import type { HarnessId } from "./adapter.js";
import type { McpTool, Tool, ToolKind } from "../generated/index.js";

export const TOOL_KINDS = [
  "shell",
  "read",
  "write",
  "edit",
  "search",
  "fetch",
  "mcp",
  "agent",
  "other",
] as const satisfies readonly ToolKind[];

/**
 * How a harness names MCP tools: `mcp__<server>__<tool>` (Claude Code, Codex), `mcp_<server>_<tool>` (Gemini) or
 * `<server>-<tool>` (Copilot's camelCase payloads, recorded in TEMPA-167; `<server>/<tool>` and
 * `mcp__<server>__<tool>` are read too, TEMPA-164).
 */
export type McpNaming = "mcp__server__tool" | "mcp_server_tool" | "server-tool" | "antigravity";

export interface ToolTable {
  harness: HarnessId;
  /** Raw tool name → kind. Names not in the table are `other`, MCP names (see `mcpNaming`) are `mcp`. */
  tools: Readonly<Record<string, ToolKind>>;
  /** Names in `tools` that the vendor's docs do not confirm yet (verify when the harness's epic starts). */
  unverified: readonly string[];
  /** Tools that only change the harness's own session state (a todo list, a plan): read-only for the fast path. */
  sessionTools: readonly string[];
  /** Null while nothing is known about the harness's MCP tool names: no name is taken for MCP. */
  mcpNaming: McpNaming | null;
  /** The vendor's docs do not confirm `mcpNaming` yet. */
  mcpNamingUnverified?: boolean;
  /** Input keys that may hold a shell command, in order; the adapter copies the first into `input.command`. */
  commandKeys: readonly string[];
  /**
   * The Claude Code tool with the same meaning, per name: profiles name Claude Code's tools (the offline rules'
   * `allow_tools`), so `bash` is allowed offline where `Bash` is.
   */
  claudeCodeNames?: Readonly<Record<string, string>>;
  /** Where the names come from. */
  source: string;
}

/** The local proxy's server name. Claude Code may also qualify plugin servers as plugin_<plugin>_<server>. */
export const TEMPA_MCP_SERVERS = new Set(["tempa", "plugin_tempa_tempa"]);

/** Tools the proxy offers itself, without an endpoint (the same list as the server's). */
export const TEMPA_OWN_TOOLS = new Set(["work_item", "work_step"]);

export const CLAUDE_CODE_TOOLS: ToolTable = {
  harness: "claude-code",
  tools: {
    Bash: "shell",
    Read: "read",
    NotebookRead: "read",
    Write: "write",
    Edit: "edit",
    MultiEdit: "edit",
    NotebookEdit: "edit",
    Glob: "search",
    Grep: "search",
    LS: "search",
    WebFetch: "fetch",
    WebSearch: "fetch",
    Task: "agent",
    Agent: "agent",
    TodoWrite: "other",
  },
  unverified: [],
  sessionTools: ["TodoWrite"],
  mcpNaming: "mcp__server__tool",
  commandKeys: ["command"],
  source: "Claude Code hook payloads (TEMPA-004 spike)",
};

export const CODEX_TOOLS: ToolTable = {
  harness: "codex",
  tools: {
    // Hooks report shell commands (unified exec) as `Bash` and file edits as `apply_patch`, both with the
    // text in `tool_input.command`; `Edit` and `Write` are only matcher aliases of `apply_patch`, as `Agent` is
    // of `spawn_agent`. Other local function tools keep their name.
    Bash: "shell",
    apply_patch: "edit",
    update_plan: "other",
    spawn_agent: "agent",
    // Codex 0.157.1 (multi-agent, TEMPA-149) reports its collaboration tools with the namespace glued on.
    collaborationspawn_agent: "agent",
    collaborationwait_agent: "other",
    view_image: "read",
    // The model-facing function names, in case a payload carries them instead (in code mode the hook still
    // reports `Bash`, TEMPA-149).
    exec_command: "shell",
    shell: "shell",
    local_shell: "shell",
    // A hosted tool: the docs say hosted tools (web search) do not reach hooks at all.
    web_search: "fetch",
  },
  unverified: ["spawn_agent", "exec_command", "shell", "local_shell", "web_search"],
  sessionTools: ["update_plan", "collaborationwait_agent"],
  mcpNaming: "mcp__server__tool",
  commandKeys: ["command", "cmd"],
  claudeCodeNames: {
    apply_patch: "Edit",
    spawn_agent: "Task",
    collaborationspawn_agent: "Task",
    exec_command: "Bash",
    shell: "Bash",
    local_shell: "Bash",
    view_image: "Read",
  },
  source:
    "Codex hooks docs (learn.chatgpt.com/docs/hooks) and codex-rs/hooks, 2026-11-02; payloads of Codex CLI 0.157.1, 2026-11-05 (TEMPA-149)",
};

export const GEMINI_CLI_TOOLS: ToolTable = {
  harness: "gemini-cli",
  tools: {
    run_shell_command: "shell",
    read_file: "read",
    read_many_files: "read",
    write_file: "write",
    replace: "edit",
    glob: "search",
    grep_search: "search",
    search_file_content: "search",
    list_directory: "search",
    web_fetch: "fetch",
    google_web_search: "fetch",
    get_internal_docs: "read",
    // Subagents are also offered as tools named after the agent, which Tempa cannot know: those are `other`.
    invoke_agent: "agent",
    codebase_investigator: "agent",
    cli_help: "agent",
    write_todos: "other",
    update_topic: "other",
    enter_plan_mode: "other",
    exit_plan_mode: "other",
  },
  unverified: ["codebase_investigator", "cli_help"],
  sessionTools: ["write_todos", "update_topic", "enter_plan_mode", "exit_plan_mode"],
  mcpNaming: "mcp_server_tool",
  commandKeys: ["command"],
  claudeCodeNames: {
    run_shell_command: "Bash",
    read_file: "Read",
    read_many_files: "Read",
    write_file: "Write",
    replace: "Edit",
    glob: "Glob",
    grep_search: "Grep",
    search_file_content: "Grep",
    list_directory: "LS",
    web_fetch: "WebFetch",
    google_web_search: "WebSearch",
    invoke_agent: "Task",
    write_todos: "TodoWrite",
  },
  source:
    "Gemini CLI source (packages/core/src/tools/definitions/base-declarations.ts, tool-names.ts) and hooks reference, 2026-11-04",
};

export const COPILOT_TOOLS: ToolTable = {
  harness: "copilot",
  tools: {
    bash: "shell",
    powershell: "shell",
    view: "read",
    create: "write",
    edit: "edit",
    // What GPT models edit with instead of `edit` (1.0.114): the patch is in `command`, as in Codex.
    apply_patch: "edit",
    glob: "search",
    grep: "search",
    web_fetch: "fetch",
    task: "agent",
    ask_user: "other",
    // What the Copilot CLI 1.0.105 offers besides (TEMPA-167): reading, listing and stopping its shell sessions,
    // skills, its session database, background agents and workflows.
    read_bash: "other",
    list_bash: "other",
    stop_bash: "other",
    skill: "other",
    sql: "other",
    session_store_sql: "other",
    fetch_copilot_cli_documentation: "other",
    read_agent: "other",
    list_agents: "other",
    write_agent: "agent",
    run_dynamic_workflow: "agent",
    dynamic_workflows_manage: "agent",
  },
  // Not offered in the recorded prompt-mode sessions: Windows only, web tools off offline, no ask_user in `-p`.
  unverified: ["powershell", "web_fetch", "ask_user"],
  sessionTools: [
    "read_bash",
    "list_bash",
    "skill",
    "sql",
    "session_store_sql",
    "fetch_copilot_cli_documentation",
    "read_agent",
    "list_agents",
  ],
  // Recorded: `tempa-company-docs__list_collections`, `tempa-work_item` (TEMPA-167).
  mcpNaming: "server-tool",
  commandKeys: ["command"],
  claudeCodeNames: {
    bash: "Bash",
    view: "Read",
    create: "Write",
    edit: "Edit",
    apply_patch: "Edit",
    glob: "Glob",
    grep: "Grep",
    web_fetch: "WebFetch",
    task: "Task",
  },
  source:
    "GitHub Docs, hooks configuration: tool names for hook matching (camelCase payloads), 2026-10-31; " +
    "the Copilot CLI 1.0.105's tool list and hook payloads, recorded 2026-11-05 (TEMPA-167)",
};

export const ANTIGRAVITY_TOOLS: ToolTable = {
  harness: "antigravity",
  tools: {
    run_command: "shell",
    view_file: "read",
    write_to_file: "write",
    replace_file_content: "edit",
    multi_replace_file_content: "edit",
    // What `agy -p` 1.5.2 gave Gemini 3.8 Flash instead of the three above, recorded in TEMPA-185: `read_file`
    // (`Path`), `write_file` (`Content`, `Path`), `edit_file` (`Path`, `Target`, `Replacement`).
    read_file: "read",
    write_file: "write",
    edit_file: "edit",
    sed_file: "edit",
    notebook_edit: "edit",
    list_dir: "search",
    find_by_name: "search",
    grep_search: "search",
    search_web: "fetch",
    read_url_content: "fetch",
    invoke_subagent: "agent",
    define_subagent: "agent",
    send_message: "agent",
    manage_subagents: "agent",
    browser_subagent: "agent",
    // The CLI's own bookkeeping (in the 1.5.2 tool list, TEMPA-185): a running command's status, waiting,
    // ending the turn, asking the developer, listing the permission rules.
    command_status: "other",
    wait: "other",
    wait_5_seconds: "other",
    finish: "other",
    ask_question: "other",
    list_permissions: "other",
  },
  // In the 1.5.2 tool list, never seen in a recorded payload.
  unverified: ["sed_file", "notebook_edit", "browser_subagent"],
  sessionTools: ["command_status", "wait", "wait_5_seconds", "finish", "ask_question", "list_permissions"],
  // Recorded on 1.5.2 (TEMPA-185): every MCP tool is called through `call_mcp_tool` with `ServerName`
  // (`tempa_tempa`), `ToolName` (`company-docs__list_collections`, unsanitised) and `Arguments`, see
  // `antigravityMcpCall`. The three name forms below are still read, never one of Antigravity's own tools.
  mcpNaming: "antigravity",
  // run_command's arguments are PascalCase (`CommandLine`, `Cwd`).
  commandKeys: ["CommandLine", "command"],
  claudeCodeNames: {
    run_command: "Bash",
    view_file: "Read",
    read_file: "Read",
    write_to_file: "Write",
    write_file: "Write",
    edit_file: "Edit",
    replace_file_content: "Edit",
    multi_replace_file_content: "MultiEdit",
    list_dir: "LS",
    find_by_name: "Glob",
    grep_search: "Grep",
    search_web: "WebSearch",
    read_url_content: "WebFetch",
    invoke_subagent: "Task",
  },
  source:
    "Antigravity hooks and subagents docs (antigravity.google/docs), TEMPA-176 spike, 2026-11-05; " +
    "the agy 1.5.2 tool list and hook payloads, recorded 2026-11-06 (TEMPA-185)",
};

export const TOOL_TABLES: Record<HarnessId, ToolTable> = {
  "claude-code": CLAUDE_CODE_TOOLS,
  codex: CODEX_TOOLS,
  "gemini-cli": GEMINI_CLI_TOOLS,
  copilot: COPILOT_TOOLS,
  antigravity: ANTIGRAVITY_TOOLS,
};

/**
 * Copilot: `<server>-<tool>` (recorded, TEMPA-167); `mcp__<server>__<tool>` or `<server>/<tool>` when a payload
 * uses them. Server names may contain `-`: the proxy's names are tried first, otherwise the last `-`
 * splits (tool names are mostly snake_case). The harness's own tools are never MCP tools.
 */
function splitCopilotMcpName(table: ToolTable, name: string): [string, string] | undefined {
  if (Object.hasOwn(table.tools, name)) return undefined;
  const qualified = /^mcp__(.+?)__(.+)$/.exec(name) ?? /^([^/]+)\/(.+)$/.exec(name);
  if (qualified) return [qualified[1] as string, qualified[2] as string];
  const proxy = [...TEMPA_MCP_SERVERS].find((s) => name.startsWith(`${s}-`) && name.length > s.length + 1);
  const sep = proxy ? proxy.length : name.lastIndexOf("-");
  if (sep <= 0 || sep === name.length - 1) return undefined;
  return [name.slice(0, sep), name.slice(sep + 1)];
}

/** Antigravity names a plugin's servers `<plugin>_<server>`: Tempa's plugin server is the tempa proxy. */
const ANTIGRAVITY_PROXY = "tempa_tempa";

/**
 * Antigravity (unverified, TEMPA-185): `mcp__<server>__<tool>`, `<server>/<tool>` (its permission rules' form) or
 * `mcp_<server>_<tool>` (the Gemini CLI's). In the last a server name with `_` is ambiguous: the proxy's names are
 * tried first, longest first, otherwise the first `_` splits. The harness's own tools are never MCP tools.
 */
function splitAntigravityMcpName(table: ToolTable, name: string): [string, string] | undefined {
  if (Object.hasOwn(table.tools, name)) return undefined;
  const qualified = /^mcp__(.+?)__(.+)$/.exec(name) ?? /^([^/]+)\/(.+)$/.exec(name);
  if (qualified) return [qualified[1] as string, qualified[2] as string];
  if (!name.startsWith("mcp_")) return undefined;
  const body = name.slice("mcp_".length);
  const proxy = [ANTIGRAVITY_PROXY, ...TEMPA_MCP_SERVERS]
    .sort((a, b) => b.length - a.length)
    .find((s) => body.startsWith(`${s}_`) && body.length > s.length + 1);
  const sep = proxy ? proxy.length : body.indexOf("_");
  if (sep <= 0 || sep === body.length - 1) return undefined;
  return [body.slice(0, sep), body.slice(sep + 1)];
}

/** Server and tool from an MCP tool name; for the tempa proxy also the endpoint (`<endpoint>__<tool>`). */
export function parseMcpName(table: ToolTable, name: string): McpTool | undefined {
  let server: string;
  let rest: string;
  if (table.mcpNaming === "mcp__server__tool") {
    const m = /^mcp__(.+?)__(.+)$/.exec(name);
    if (!m) return undefined;
    server = m[1] as string;
    rest = m[2] as string;
  } else if (table.mcpNaming === "mcp_server_tool") {
    if (!name.startsWith("mcp_")) return undefined;
    const body = name.slice("mcp_".length);
    // Server names may contain `_` too: the proxy's names are tried first, otherwise the first `_` splits.
    const proxy = [...TEMPA_MCP_SERVERS].find((s) => body.startsWith(`${s}_`) && body.length > s.length + 1);
    const sep = proxy ? proxy.length : body.indexOf("_");
    if (sep <= 0 || sep === body.length - 1) return undefined;
    server = body.slice(0, sep);
    rest = body.slice(sep + 1);
  } else if (table.mcpNaming === "server-tool") {
    const split = splitCopilotMcpName(table, name);
    if (!split) return undefined;
    [server, rest] = split;
  } else if (table.mcpNaming === "antigravity") {
    const split = splitAntigravityMcpName(table, name);
    if (!split) return undefined;
    // The plugin's server, renamed by Antigravity, is the proxy policies know as `tempa`.
    [server, rest] = split[0] === ANTIGRAVITY_PROXY ? ["tempa", split[1]] : split;
  } else {
    return undefined;
  }
  if (!TEMPA_MCP_SERVERS.has(server)) return { server, endpoint: null, tool: rest };
  const sep = rest.indexOf("__");
  if (sep === -1) return { server, endpoint: null, tool: rest };
  return { server, endpoint: rest.slice(0, sep), tool: rest.slice(sep + 2) };
}

const SHELLS = new Set(["sh", "bash", "zsh", "dash", "ksh"]);

function quote(word: string): string {
  return /^[\w@%+=:,./-]+$/.test(word) ? word : `'${word.replace(/'/g, "'\\''")}'`;
}

/**
 * A command line from a string or an argv array. `["bash", "-lc", "<script>"]` is the script itself, other
 * arrays are joined with shell quoting. Undefined for anything else.
 */
export function commandLine(value: unknown): string | undefined {
  if (typeof value === "string") return value;
  if (!Array.isArray(value) || value.length === 0 || !value.every((w) => typeof w === "string"))
    return undefined;
  const argv = value as string[];
  const shell = (argv[0] as string).split("/").pop() as string;
  if (argv.length === 3 && SHELLS.has(shell) && /^-l?c$/.test(argv[1] as string)) return argv[2];
  return argv.map(quote).join(" ");
}

export type NormalisedTool = Pick<Tool, "name" | "kind" | "mcp" | "input"> & { kind: ToolKind };

/**
 * Antigravity calls every MCP tool through one tool of its own (recorded on agy 1.5.2, TEMPA-185):
 * `call_mcp_tool` with `ServerName` (a plugin's server as `<plugin>_<server>`), `ToolName` and `Arguments`. The
 * MCP tool's input is `Arguments`. Undefined for any other call, or one without both names.
 */
function antigravityMcpCall(
  table: ToolTable,
  name: string,
  input: Record<string, unknown>,
): NormalisedTool | undefined {
  if (table.mcpNaming !== "antigravity" || name !== "call_mcp_tool") return undefined;
  const { ServerName: server, ToolName: tool, Arguments: args } = input;
  if (typeof server !== "string" || typeof tool !== "string" || !server || !tool) return undefined;
  const mcp = parseMcpName(table, `${server}/${tool}`);
  if (!mcp) return undefined;
  const isArgs = typeof args === "object" && args !== null && !Array.isArray(args);
  return { name, kind: "mcp", mcp, input: isArgs ? (args as Record<string, unknown>) : {} };
}

/**
 * A harness tool call in Tempa's vocabulary: its kind, the structured MCP tool, and for a shell the command
 * line in `input.command` (the input is returned as is when it already has one).
 */
export function normaliseTool(
  table: ToolTable,
  name: string,
  input: Record<string, unknown>,
): NormalisedTool {
  const viaCall = antigravityMcpCall(table, name, input);
  if (viaCall) return viaCall;
  const mcp = parseMcpName(table, name);
  if (mcp) return { name, kind: "mcp", mcp, input };
  const kind = Object.hasOwn(table.tools, name) ? (table.tools[name] as ToolKind) : "other";
  if (kind !== "shell" || typeof input.command === "string") return { name, kind, input };
  for (const key of table.commandKeys) {
    const command = commandLine(input[key]);
    if (command !== undefined) return { name, kind, input: { ...input, command } };
  }
  return { name, kind, input };
}

/** The local fast path: reads and searches, and tools that only touch the harness's session state. */
export function isReadOnly(table: ToolTable, tool: { name: string; kind?: ToolKind }): boolean {
  return tool.kind === "read" || tool.kind === "search" || table.sessionTools.includes(tool.name);
}

/** The tool tables as the markdown table in docs/harnesses.md (a test keeps the two in line). */
export function toolKindTable(): string {
  const tables = Object.values(TOOL_TABLES);
  const row = (cells: string[]) => `| ${cells.join(" | ")} |`;
  const names = (table: ToolTable, kind: ToolKind) => {
    const list = Object.entries(table.tools)
      .filter(([name, k]) => k === kind && !table.sessionTools.includes(name))
      .map(([name]) => `\`${name}\`${table.unverified.includes(name) ? "*" : ""}`);
    if (kind === "mcp") {
      if (!table.mcpNaming) return "unverified";
      const star = table.mcpNamingUnverified ? "*" : "";
      if (table.mcpNaming === "antigravity")
        return "`call_mcp_tool` (`ServerName`, `ToolName`); also `mcp__<server>__<tool>`*, `<server>/<tool>`*, `mcp_<server>_<tool>`*";
      return `\`${table.mcpNaming.replace("server", "<server>").replace("tool", "<tool>")}\`${star}`;
    }
    if (kind === "other") list.push("anything else");
    return list.join(", ") || "–";
  };
  return [
    row(["Kind", ...tables.map((t) => `\`${t.harness}\``)]),
    row(["---", ...tables.map(() => "---")]),
    ...TOOL_KINDS.map((kind) => row([`\`${kind}\``, ...tables.map((t) => names(t, kind))])),
    row([
      "session-only (read-only)",
      ...tables.map((t) => t.sessionTools.map((n) => `\`${n}\``).join(", ") || "–"),
    ]),
    row(["shell command in", ...tables.map((t) => t.commandKeys.map((k) => `\`${k}\``).join(", "))]),
  ].join("\n");
}
