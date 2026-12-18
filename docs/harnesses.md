# Harness adapters and the capability matrix

Tempa serves one harness-neutral profile to every coding harness a developer uses: Claude Code, Codex, Gemini
CLI and GitHub Copilot (epic TEMPA-E12). Each harness plugs in through one **adapter contract**, and each
publishes a **capability matrix**: what it can enforce natively, what Tempa gets close to with a named **degrade
rule**, and what it cannot do at all. Claude Code, GitHub Copilot (hooks, TEMPA-160), Codex (hooks,
TEMPA-142), Gemini CLI (hooks, TEMPA-152) and Google Antigravity (hooks, TEMPA-178) are implemented.

## Files

| File | What |
|------|------|
| `client/src/harness/adapter.ts` | The contract: `HarnessAdapter`, `HarnessDescriptor`, `CapabilityMatrix`, `Support`, `FailMode`, `EventContext`, `CAPABILITIES` |
| `client/src/harness/matrices.ts` | One `HarnessDescriptor` per harness (`CLAUDE_CODE`, `CODEX`, `GEMINI_CLI`, `COPILOT`, `ANTIGRAVITY`), from the research in the epics |
| `client/src/harness/degrade.ts` | The degrade rules (`DEGRADE_RULES`), `askAsDeny`, `degradeDecision` and `headlessSession`; pure |
| `client/src/harness/registry.ts` | `HARNESSES` (every harness, with its adapter once implemented), `lookupHarness`, the Claude Code adapter, `capabilityTable()`, `harnessMatricesJson()` |
| `client/test/conformance.test.ts`, `conformance-kits.ts` | The [conformance suite](#conformance-suite) every adapter passes, and the per-harness kits |
| `api/tempa_api/harnesses.json`, `api/tempa_api/coverage.py` | The matrices as JSON for the control plane (generated, never edited) and the coverage per harness (see [Coverage per harness](#coverage-per-harness)) |
| `client/src/harness/tools.ts` | The tool vocabulary: `TOOL_KINDS`, one `ToolTable` per harness (`CLAUDE_CODE_TOOLS`, `CODEX_TOOLS`, `GEMINI_CLI_TOOLS`, `COPILOT_TOOLS`, `ANTIGRAVITY_TOOLS`), `normaliseTool`, `parseMcpName`, `isReadOnly`, `toolKindTable()` |
| `client/src/harness/claude-code.ts` | Claude Code payload parsing, event mapping and output formats (unchanged), plus `respond` |
| `client/src/harness/copilot.ts` | GitHub Copilot: both payload shapes into Claude Code's, Copilot's output formats, its `HookDialect` (see [hooks.md](hooks.md#github-copilot)) |
| `client/src/harness/codex.ts` | OpenAI Codex: its payload (Claude Code's shape), Codex's output formats (no allow, no ask), its `HookDialect` (see [hooks.md](hooks.md#codex)) |
| `client/src/harness/gemini.ts` | Gemini CLI: its event names onto Claude Code's, Gemini's top-level `decision` output, one answer per event, its `HookDialect` (see [hooks.md](hooks.md#gemini-cli)) |
| `client/src/hook/handler.ts` | `handleHook`: every hook event for every implemented harness, with a `HookDialect` per harness (`CLAUDE_CODE_HOOK`) |
| `client/src/commands/hook.ts` | `tempa hook --harness <id> [--event <name>]`: dispatches through the registry |
| `client/src/render/plan.ts` | The renderer interface: `Renderer`, `RenderPlan`, `PlannedFile`, `SettingsMerge`, `RenderTarget`, `RenderEnvironment`, `header` (see [Rendering](#rendering)) |
| `client/src/render/apply.ts` | `applyRender`: executes any harness's plan; manifests, `checkDrift` |
| `client/src/render/claude-code.ts` | `claudeCodeRenderer`, the Claude Code implementation |
| `client/src/lockdown/claude-code.ts` | Claude Code's lock-down pack: `managed-settings.json` (the plugin force-enabled from its marketplace, `allowManagedHooksOnly`, bypass mode off, the OTEL `env` block and headers helper, the organisation pin) and its plist and registry forms, written by `tempa lockdown claude-code` (TEMPA-287, [install.md](install.md#locking-claude-code-down)) |
| `client/src/lockdown/codex.ts` | Codex's lock-down pack: `requirements.toml` (managed hooks, MCP identity, marketplaces) and its macOS MDM payload, written by `tempa lockdown codex` (TEMPA-148, [install.md](install.md#locking-codex-down)) |
| `client/src/lockdown/gemini.ts` | The Gemini CLI's lock-down pack: system `settings.json` (system hooks, yolo off, `mcp.allowed`, the extension allowlist), admin policies and `install.sh`, written by `tempa lockdown gemini` (TEMPA-157, [install.md](install.md#locking-gemini-cli-down)) |
| `client/src/lockdown/antigravity.ts` | Antigravity's lock-down pack: the `tempa-lockdown` hook group, `permissions.deny` entries, the Gemini Enterprise MCP allowlist and the per-user merge (`install.sh`, `install.ps1`, `merge.mjs`), written by `tempa lockdown antigravity` (TEMPA-183, [install.md](install.md#locking-antigravity-down)) |
| `client/src/lockdown/copilot.ts`, `client/src/commands/lockdown.ts` | GitHub Copilot's lock-down pack: managed settings, policy hooks and MDM forms, written by `tempa lockdown copilot` for an administrator to deploy (TEMPA-166, [install.md](install.md#locking-copilot-down)) |
| `client/src/render/copilot.ts` | `copilotRenderer`, the GitHub Copilot implementation (TEMPA-162) |
| `client/src/render/codex.ts` | `codexRenderer`, the Codex implementation (TEMPA-144) |
| `client/src/render/gemini.ts` | `geminiRenderer`, the Gemini CLI implementation (TEMPA-154) |
| `client/src/render/markdown.ts`, `local-files.ts` | Shared building blocks: frontmatter, the header, marked blocks, JSON settings merges |
| `client/src/render/standards-cap.ts`, `commands-as-skills.ts` | The degrade rules `standards-within-size-cap` and `commands-as-skills` |
| `plugins/core/`, `plugins/overlays/<harness>/`, `plugins/schema/` | The one plugin source and the manifest schemas (see [Plugin packaging](#plugin-packaging)) |
| `client/plugins/build.ts`, `json-schema.ts`, `cli.ts`; `client/build-plugins.mjs` | The plugin build: `PLUGIN_SPECS`, `assemblePlugin`, `checkPlugin`, `buildPlugins`, a small JSON Schema validator, the entry point |

## The contract

```ts
interface HarnessAdapter<P> {
  descriptor: HarnessDescriptor;                       // id, name, support, epic, failMode, capabilities
  parsePayload(text: string): P;                       // stdin → the harness's payload; throws → fail closed
  toEvent(payload: P, ctx: EventContext): TempaEvent | undefined;  // undefined: an event Tempa ignores
  respond(decision: Decision, on: "tool.pre" | "tool.post"): HookOutput;  // after the degrade rules
  handle(ctx: Context, payload: P): Promise<HookOutput>;  // one hook event end to end
  renderer?: Renderer;                                 // { id, plan(profile, env?) → RenderPlan }
}
```

- **`descriptor`** holds the static facts that are known for every harness, implemented or not: the display
  name, `support` (`supported` or `planned`), the epic that builds it, how its hooks fail (`failMode`) and the
  capability matrix.
- **`parsePayload` and `toEvent`** translate the harness's hook payload into Tempa's event model
  (`schema/event.json`). `tool.name` stays the harness's own tool name; `tool.kind`, `tool.mcp` and
  `tool.input.command` put it in Tempa's [tool vocabulary](#tool-vocabulary).
- **`respond`** turns a Tempa decision (`allow`, `deny`, `ask`, `guidance`, `defer`) into the harness's hook
  response, after `degradeDecision` has applied the harness's decision-level degrade rules.
- **`handle`** answers one hook event: sync and render on session start, the secret check on prompts, the
  decision on tool calls, work tracking and telemetry. For Claude Code it is `handleClaudeCodeHook` in
  `client/src/hook/handler.ts`.
- **`renderer`** renders the profile into the harness's files and settings: a `Renderer`, described under
  [Rendering](#rendering). For Claude Code it is `claudeCodeRenderer`.

### Dispatch and failure

`tempa hook --harness <id>` looks the id up in the registry:

| `--harness` | Result |
|-------------|--------|
| missing or unknown (`emacs`) | Usage error listing the known harnesses; exit 2, nothing on stdout |
| known, planned (none since TEMPA-178) | Fails closed: nothing on stdout, `tempa: hook failed (<name> is not supported yet (<epic>); supported: ...); blocking (fail closed)` on stderr, exit 2 |
| supported, with an adapter `fail` (`antigravity`) | On any error the adapter's own answer (a deny) on stdout with exit 0, since Antigravity's docs say it ignores a failing hook's exit code, and where it blocks instead the model gets no reason ([hooks.md](hooks.md#antigravity)) |
| supported (`claude-code`, `codex`, `gemini-cli`, `copilot`, `antigravity`) | `parsePayload` (with `--event` as a hint, for Copilot's camelCase payloads and Antigravity's), then `handle`; the output contract in [hooks.md](hooks.md#output-contract) |

The registry is keyed by the event schema's `Harness` enum, so adding a harness to `schema/event.json` without
a registry entry fails the type check, and a test checks that the two match.

## Capability matrix

`native`: the harness does it itself. `degraded`: Tempa gets close with the named rule. `none`: not possible,
shown as advisory. The table is generated from `client/src/harness/matrices.ts` by `capabilityTable()`; a test
fails when this copy differs.

| Capability | Claude Code (`claude-code`) | Codex (`codex`) | Gemini CLI (`gemini-cli`) | GitHub Copilot (`copilot`) | Antigravity (`antigravity`) |
| --- | --- | --- | --- | --- | --- |
| `standards` | native | degraded: `standards-within-size-cap` | native | native | native |
| `skills` | native | native | native | native | native |
| `commands` | native | degraded: `commands-as-skills` | native | degraded: `commands-as-skills` | degraded: `commands-as-skills` |
| `subagents` | native | native | native | native | native |
| `deny` | native | native | native | native | native |
| `ask` | native | degraded: `ask-as-deny` | native | native | native |
| `mcp_proxy` | native | native | native | native | native |
| `telemetry` | native | degraded: `telemetry-without-cost` | degraded: `telemetry-without-cost` | degraded: `decisions-from-hook` | degraded: `telemetry-from-hook` |
| `lock_down` | native | native | degraded: `lock-down-advisory` | native | degraded: `lock-down-advisory` |
| hook failure | fails closed | fails open | fails open | fails open on timeout | fails closed |
| status | supported (TEMPA-E1) | supported (TEMPA-E14) | supported (TEMPA-E15) | supported (TEMPA-E16) | supported (TEMPA-E17) |

The mechanism behind each cell is the `how` field in `matrices.ts`. The research is from 2026-10-31 and is
verified again when each epic starts (epics E14, E15 and E16). In short:

- **Claude Code**: `.claude/rules`, `.claude/skills`, `.claude/commands`, `.claude/agents`; PreToolUse
  `deny`/`ask` (Tempa never answers `allow` and renders no allow rules, TEMPA-213: Claude Code's own permissions
  decide what Tempa does not block); the plugin's `.mcp.json` starts `tempa mcp`; OTEL `env` in `~/.claude/settings.json`;
  `managed-settings.json` through MDM. Fails closed (exit 2 and `onFailure: "block"`).
- **Codex**: `AGENTS.md` with a 32 KiB combined cap; skills in `.agents/skills`; custom prompts deprecated in
  favour of skills; TOML subagents in `.codex/agents`; hooks deny but have no ask and no plain allow (either is
  parsed as a failed hook and the tool runs); `[mcp_servers]` in `config.toml`; `[otel]` only in user or managed
  config, no cost field; `requirements.toml` for lock-down. Hooks fail open: only an explicit deny or exit 2
  blocks; any other exit code, a crash, a timeout or an answer Codex cannot parse lets the tool run.
- **Gemini CLI**: `GEMINI.md` (or `AGENTS.md` through `context.fileName`), extension `skills/`,
  `commands/*.toml` and `agents/`; BeforeTool hooks deny, and ask from v0.36.0 (an older or unknown version gets
  `ask-as-deny` from the adapter, which knows the version); the Policy Engine has `ask_user`; extension `mcpServers`; OTLP telemetry with `logPrompts` on by default (Tempa turns it off), no
  cost field; system settings and admin policies (`tempa lockdown gemini`, TEMPA-157) a developer can bypass with
  `GEMINI_CLI_SYSTEM_SETTINGS_PATH` (the settings, not the admin policies).
  Hooks fail open on a timeout, exit 1 or no answer; exit 2 with a reason blocks (TEMPA-152).
- **GitHub Copilot**: `.github/instructions/*.instructions.md` with `applyTo` and `AGENTS.md`; `.github/skills`;
  `.github/agents/*.agent.md`; preToolUse `allow`/`deny`/`ask` (ask becomes deny in autopilot and the cloud
  agent); `~/.copilot/mcp-config.json` and `.vscode/mcp.json`; OTLP over HTTP with AIU cost units, and
  `permission` spans only for the calls it denied (CLI 1.0, TEMPA-199), so decisions still come from the hook;
  `managed-settings.json` and `policy.d` hooks. Command hooks fail closed on errors
  but open on a timeout, so the hook must answer well inside it: shell calls are decided locally from the
  profile's policy module, the same for every harness ([policies.md](policies.md#local-evaluation-tempa-123),
  TEMPA-123b). The Copilot CLI
  has no command files but invokes a skill as `/<name>`, so commands are rendered as skills (TEMPA-162).
- **Antigravity** (TEMPA-176): the `agy` CLI, the App, the IDE and its
  editor extensions read one `~/.gemini/config/` folder and share one hooks contract. `.agents/rules` with a
  `trigger`, `.agents/skills` (Codex renders the same folder), `.agents/agents` (rendered at session start,
  TEMPA-180); plugins carry no commands, so commands become skills the CLI offers as `/<name>`; PreToolUse `deny`,
  and `force_ask` for an ask (TEMPA-179; `ask-as-deny` headless), with the profile's shell ask and deny rules also
  as `permissions` entries in the CLI settings; the plugin's `mcp_config.json`; no OTLP export, so telemetry comes
  from Tempa's own hook (`telemetry-from-hook`); no
  managed settings file, only user-level files an MDM merges per user (`tempa lockdown antigravity`, TEMPA-183)
  and the Gemini Enterprise MCP allowlist, which a developer can bypass by editing them, switching hooks off in
  the UI or moving the config folder with `GEMINI_HOME` (`USERPROFILE` on Windows). The docs say a non-zero
  hook exit is ignored (fail open); `agy -p` 1.5.2 blocks the call on exit 1 or 2, a timeout or invalid JSON
  (TEMPA-185), but tells the model only that the hook failed, so Tempa still answers a JSON deny with exit 0
  itself (TEMPA-177, TEMPA-178, [hooks.md](hooks.md#antigravity)). The App and the IDE are not checked yet.

## Tool vocabulary

Policies are written once, against kinds of tools rather than one harness's tool names (TEMPA-125). Every
`tool.pre` and `tool.post` event carries the harness's raw `tool.name` and Tempa's `tool.kind`:

| Kind | What | Policies on it |
|------|------|----------------|
| `shell` | Runs a shell command | Shell rules (Rego bundles) on `tool.input.command`; the profile's `default_decision` when no rule matches |
| `read` | Reads files | Allowed inside the session's directory or repo (local fast path and server); elsewhere no decision; `~/.tempa` denied (TEMPA-223) |
| `write` | Creates or overwrites a file | File-edit guidance after the call |
| `edit` | Changes part of a file (or applies a patch) | File-edit guidance after the call |
| `search` | Glob, grep, directory listing | Allowed inside the session's directory or repo (local fast path and server); elsewhere no decision; `~/.tempa` denied (TEMPA-223) |
| `fetch` | Web fetch and web search | Documentation-domain allowlist on `tool.input.url` |
| `mcp` | An MCP tool; `tool.mcp` holds `server`, `tool` and, for the tempa proxy, `endpoint` | The MCP allowlist |
| `agent` | Starts a subagent or task | No opinion (`defer`) |
| `other` | Anything else | No opinion (`defer`) |

The adapter fills the kind from its harness's `ToolTable` and normalises what policies read:

- **Shell command**: the first of the table's `commandKeys` that holds a command is copied into
  `tool.input.command` (Codex's `exec_command` sends `cmd`; an argv array such as `["bash", "-lc", "<script>"]`
  becomes the script, other arrays are joined with shell quoting). The raw keys stay in the input.
- **MCP**: the name is parsed into `tool.mcp`. For the tempa proxy the rest is `<endpoint>__<tool>`
  (`mcp__tempa__company-docs__search` → `{server: "tempa", endpoint: "company-docs", tool: "search"}`); the
  proxy's own tools (`work_item`, `work_step`) have `endpoint: null`.
- **Session-only tools** (a todo list, a plan) are kind `other`, but the fast path treats them as read-only, as it
  always did for Claude Code's `TodoWrite`.

Names not in a table are `other`. The table below is generated from `client/src/harness/tools.ts` by
`toolKindTable()`; a test fails when this copy differs. `*` marks names the vendor's docs do not confirm yet.

| Kind | `claude-code` | `codex` | `gemini-cli` | `copilot` | `antigravity` |
| --- | --- | --- | --- | --- | --- |
| `shell` | `Bash` | `Bash`, `exec_command`*, `shell`*, `local_shell`* | `run_shell_command` | `bash`, `powershell`* | `run_command` |
| `read` | `Read`, `NotebookRead` | `view_image` | `read_file`, `read_many_files`, `get_internal_docs` | `view` | `view_file`, `read_file` |
| `write` | `Write` | – | `write_file` | `create` | `write_to_file`, `write_file` |
| `edit` | `Edit`, `MultiEdit`, `NotebookEdit` | `apply_patch` | `replace` | `edit` | `replace_file_content`, `multi_replace_file_content`, `edit_file`, `sed_file`*, `notebook_edit`* |
| `search` | `Glob`, `Grep`, `LS` | – | `glob`, `grep_search`, `search_file_content`, `list_directory` | `glob`, `grep` | `list_dir`, `find_by_name`, `grep_search` |
| `fetch` | `WebFetch`, `WebSearch` | `web_search`* | `web_fetch`, `google_web_search` | `web_fetch`* | `search_web`, `read_url_content` |
| `mcp` | `mcp__<server>__<tool>` | `mcp__<server>__<tool>` | `mcp_<server>_<tool>` | `<server>-<tool>` | `call_mcp_tool` (`ServerName`, `ToolName`); also `mcp__<server>__<tool>`*, `<server>/<tool>`*, `mcp_<server>_<tool>`* |
| `agent` | `Task`, `Agent` | `spawn_agent`*, `collaborationspawn_agent` | `invoke_agent`, `codebase_investigator`*, `cli_help`* | `task`, `write_agent`, `run_dynamic_workflow`, `dynamic_workflows_manage` | `invoke_subagent`, `define_subagent`, `send_message`, `manage_subagents`, `browser_subagent`* |
| `other` | anything else | anything else | anything else | `ask_user`*, `stop_bash`, anything else | anything else |
| session-only (read-only) | `TodoWrite` | `update_plan`, `collaborationwait_agent` | `write_todos`, `update_topic`, `enter_plan_mode`, `exit_plan_mode` | `read_bash`, `list_bash`, `skill`, `sql`, `session_store_sql`, `fetch_copilot_cli_documentation`, `read_agent`, `list_agents` | `command_status`, `wait`, `wait_5_seconds`, `finish`, `ask_question`, `list_permissions` |
| shell command in | `command` | `command`, `cmd` | `command` | `command` | `CommandLine`, `command` |

Every table is wired to a hook (Copilot's since TEMPA-160, Codex's since TEMPA-142, Gemini's since TEMPA-152,
each with `claudeCodeNames` so offline `allow_tools` written with Claude Code's names hold for them too).
Sources (2026-10-31, Codex 2026-11-02, Gemini 2026-11-04):

- **Codex**: [hooks docs](https://learn.chatgpt.com/docs/hooks) and the hook input schemas in Codex's source
  (`codex-rs/hooks/schema/generated`), checked against payloads of Codex CLI 0.157.1 (TEMPA-149, the fixtures in
  `client/test/fixtures/codex/`). Hooks report shell commands as `Bash` and file edits as `apply_patch`, both
  with the text in `tool_input.command` (for `apply_patch` that is the patch, with absolute paths); in code mode
  the model calls `exec`, and the hook still sees `Bash`. `exec_command`, `shell` and `local_shell` are the
  model-facing function names, mapped in case a payload carries them; none did. `view_image` reaches the hooks
  (`tool_input.path`); a subagent is `collaborationspawn_agent` (`agent_type` names the custom agent, `message`
  is encrypted) and waiting for it `collaborationwait_agent`, the multi-agent namespace glued to the name, so
  `spawn_agent` is kept only in case. MCP tools are `mcp__<server>__<tool>` with every character but
  `[A-Za-z0-9_]` replaced by `_`: the proxy's `company-docs__fetch` arrives as
  `mcp__tempa__company_docs__fetch`, and the hook takes the profile's own names back (`profileMcp` in
  `client/src/hook/rules.ts`). Hosted tools (web search) do not reach hooks at all, so `web_search` is mapped only
  in case. Codex has no read, write or search tool of its own: it reads and searches through the shell.
  `tool_response` is a string for `Bash` (the output) and `apply_patch` (`Exit code: 0\nWall time: …\nOutput:
  \nSuccess. Updated the following files: …`), MCP's `CallToolResult` object for an MCP tool and a list of
  `input_image` items (a base64 data URL) for `view_image`.
- **Gemini CLI**: the [tools reference](https://geminicli.com/docs/reference/tools/), the hooks reference
  (`mcp_<server>_<tool>`) and the source (`packages/core/src/tools/definitions/base-declarations.ts`,
  `tool-names.ts`). `search_file_content` is the legacy name of `grep_search`. A server name with `_` is
  ambiguous in `mcp_<server>_<tool>` (Gemini itself splits at the first `_`): Tempa's proxy names are matched
  first, otherwise the first `_` splits. `web_fetch` takes a `prompt` with the URLs, not a `url`, so the fetch
  allowlist has no opinion on it yet. Subagents are also offered as tools named after the agent, which Tempa
  cannot list: those are `other`. `codebase_investigator` and `cli_help` are built-in agents named in the
  source's plan-mode list, not confirmed as tool names in a payload.
- **GitHub Copilot**: [hooks configuration](https://docs.github.com/en/copilot/reference/hooks-configuration),
  "Tool names for hook matching" (camelCase payloads: `toolName`, `toolArgs`). PascalCase `PreToolUse` payloads
  report Claude Code's names instead (`Bash`), and Copilot also runs `.claude/settings*.json` hooks, so its
  adapter must detect which form it got. Checked against the Copilot CLI 1.0.105 (TEMPA-167, the fixtures in
  `client/test/fixtures/copilot/`): `toolArgs` is an object (the docs' examples show a JSON string; both are
  read), the shell command is in `command`, and MCP tools are `<server>-<tool>`: the proxy's
  `company-docs__list_collections` arrives as `tempa-company-docs__list_collections` and its own `work_item` as
  `tempa-work_item`. Tempa splits `<server>-<tool>` after `tempa-` or else at the last `-`, still reads
  `<server>/<tool>` and `mcp__<server>__<tool>`, and never takes one of Copilot's own tools for MCP. The other
  names are the tool list the CLI offered its model in prompt mode: `read_bash`, `list_bash` and `stop_bash`
  manage its shell sessions, `skill` loads a skill, `sql` and `session_store_sql` work on its session database,
  `read_agent`, `list_agents` and `write_agent` on background agents. `web_fetch` was not offered (web tools are
  off with `COPILOT_OFFLINE`), `ask_user` is not offered in `-p`, and `powershell` is Windows-only: those three
  stay marked.
- **Antigravity** (2026-11-05): the [hooks reference](https://antigravity.google/docs/hooks) and the
  [subagents docs](https://antigravity.google/docs/subagents) (TEMPA-176); checked against `agy -p` 1.5.2 with Gemini 3.8 Flash
  (TEMPA-185, the fixtures in `client/test/fixtures/antigravity/`). The model did not get the docs' file tools
  (`view_file`, `write_to_file`, `replace_file_content`, which are still in the CLI's own `stream-json` tool list
  and stay mapped for the IDE and other models) but `read_file` (`Path`), `write_file` (`Content`, `Path`) and
  `edit_file` (`Path`, `Target`, `Replacement`); for listing and searching it used `run_command`.
  `run_command`'s arguments are `CommandLine`, `WaitMsBeforeAsync` and `toolSummary` (no `Cwd`), and
  `invoke_subagent`'s `Prompt`, `Role` and `TypeName`. **Every MCP tool is called through `call_mcp_tool`**, with
  `ServerName` (`tempa_tempa`), `ToolName` (`company-docs__list_collections`, not sanitised) and `Arguments`: the
  adapter reads the server and tool from there and the tool's input from `Arguments`. It still reads
  `mcp__<server>__<tool>`, `<server>/<tool>` and `mcp_<server>_<tool>` in case another surface names them so, and
  never takes one of Antigravity's own tools for MCP. `sed_file`, `notebook_edit` and `browser_subagent` are in the
  1.5.2 tool list but were never called; the session-only tools are the CLI's own bookkeeping.

## Degrade rules

| Rule | Capability | What Tempa does |
|------|------------|-----------------|
| `ask-as-deny` | ask | The hook cannot ask for confirmation, so an ask becomes a deny whose reason tells the developer how to go on |
| `standards-within-size-cap` | standards | The instructions file has a size cap: locked standards go first, the rest as a summary plus a pointer to the full text |
| `commands-as-skills` | commands | The harness has no (or deprecated) custom commands, so commands are rendered as skills |
| `telemetry-without-cost` | telemetry | Tokens and tool decisions are mapped, but the harness reports no cost, so cost KPIs stay empty |
| `decisions-from-hook` | telemetry | The harness emits no permission-decision events, so decisions come only from what Tempa's hook reports |
| `telemetry-from-hook` | telemetry | The harness exports no telemetry, so sessions, turns, tool decisions and the model come only from Tempa's hook; no tokens or cost |
| `lock-down-advisory` | lock_down | Managed settings exist but a developer can bypass them, so Tempa shows locked items as advisory for this harness |

Only `ask-as-deny` changes a decision (`askAsDeny`, applied by `degradeDecision` whenever a harness's `ask` is
not `native`, by the Gemini adapter for a Gemini CLI older than v0.36.0, and by the Gemini and Antigravity
adapters in a headless session). `standards-within-size-cap` and `commands-as-skills` are rendering building blocks (see
[Rendering](#rendering)) that the per-harness render stories use. The others are carried out by telemetry
normalisation (TEMPA-136) and the [coverage view](#coverage-per-harness) (TEMPA-139); `telemetry-from-hook` also
by the adapter, which reports the harness's sessions, prompts, model calls and tool calls as Tempa events
(`client/src/telemetry/from-hook.ts`, TEMPA-182), and by the `harness_use` KPI, which reports its tokens as null
([telemetry.md](telemetry.md#antigravity-tempa-182)).

## Coverage per harness

The effective profile shows, for every item and every harness, how the harness carries it (TEMPA-139):
**enforced** (the harness does it natively), **degraded** (Tempa gets close with the named degrade rule) or
**advisory** (the harness cannot do it). `GET /v1/nodes/{id}/effective` returns it as `coverage`, and so do the
draft preview, the operator's support view and the MCP tool `get_effective_profile`; the node page in tempa-web
shows a matrix (a column per harness, the counts, a row per item some harness does not enforce, the degrade
rules in use) and a line under each such item.

**One source.** The control plane cannot import TypeScript, so `harnessMatricesJson()` writes the matrices and
the degrade rules to `api/tempa_api/harnesses.json`, and a client test fails when the committed file differs.
After changing `matrices.ts` or `degrade.ts`, run `TEMPA_WRITE_HARNESSES=1 pnpm --filter @devleaps/tempa test
harness` and commit the file; the API reads it at the first request.

**Mapping** (`api/tempa_api/coverage.py`, pure). An item needs one or more capabilities; its coverage on a
harness is the weakest of them, with that capability's rule and `how`:

| Item | Capabilities |
|------|--------------|
| Standard | `standards` |
| Skill | `skills` |
| Command | `commands` |
| Subagent | `subagents` |
| Policy bundle | `deny`, `ask` (a bundle can answer either) |
| MCP endpoint | `mcp_proxy` |
| Permission rules (`deny`, `ask`; one item each when there are rules) | `deny` or `ask` |
| Telemetry (when on) | `telemetry` |
| Any of the above set `locked` | also `lock_down` |

So a policy bundle is `degraded: ask-as-deny` on Codex, a locked standard is
`degraded: lock-down-advisory` on Gemini CLI, and telemetry is `degraded: decisions-from-hook` on Copilot.
Plain settings (`sync_interval`, …) are read by the CLI itself and are the same in every harness, so they are
not listed. Planned harnesses are included with `support: planned`: until their epic lands their hooks fail
closed, so the UI labels their column as planned, with the harness's fail mode under every name. Permission
rules are written in Claude Code's syntax; the per-harness renderers translate them (TEMPA-144, TEMPA-154,
TEMPA-162).

### Fail mode per harness

The config setting `fail_mode` (TEMPA-294, [hooks.md](hooks.md#fail-mode)) decides what the hook answers when it
cannot get a decision: `ask` (the default) or `closed` (deny, with how to go on). Read-only tools stay allowed in
both. Two things differ per harness: whether it can ask at all, and what it does when the hook process itself
does not answer (the `hook failure` row of the matrix), which no setting can change.

| Harness | `ask` | `closed` | Hook does not answer |
|---------|-------|----------|----------------------|
| Claude Code | the developer confirms the call | denied | blocked: `closed` holds |
| Antigravity | `force_ask`; headless (`agy -p`, CI) a deny with the way on | denied | blocked (exit 1 or 2, a timeout, invalid JSON): `closed` holds |
| Codex | no ask from hooks: a deny with the way on, or Codex's own prompt where a rendered prompt rule covers the shell command | denied | the call runs |
| Gemini CLI | asks from v0.36.0; older, unknown or headless a deny with the way on | denied | the call runs (a timeout, exit 1, no answer) |
| GitHub Copilot | asks; prompt mode (`-p`), autopilot and the cloud agent turn it into a deny | denied | the call runs on a timeout; an error blocks |

So on Codex, and wherever a harness cannot ask, `ask` and `closed` already give the same deny for a call the
hook answers, except where Codex's own prompt rule takes the ask. Tempa's own deadline (#592) answers deny before a harness's
timeout, so "the hook does not answer" means a crash, a kill or a machine too slow to start the hook. The
coverage view (`fail_mode` in the coverage, `fails_open` with the harnesses above that run the call) names them.

### `ask-as-deny`

The reason keeps the policy's own reason and adds what to do next. Policy ids, guidance and the bundle version
stay as they were. For a Codex session and a policy that asks before a force push, the agent and the developer
see:

```text
Tempa (universal/git): force-pushing rewrites shared history. Codex cannot ask you to confirm this from a
hook, so Tempa blocked it instead. To go on: the agent explains what it wants to run and why; if the developer
agrees, they run it themselves, or a policy owner allows it in Tempa.
```

`askAsDeny` also takes a bare `{ decision, reason }`, so the offline rules (which answer `ask` without the
control plane, see [hooks.md](hooks.md#pretooluse)) can use it. On a harness without ask, the
asks of a session without a profile become denies: every call that is not a read is denied until a profile is
synced (TEMPA-224; before, it was "deny once, then allow", which failed open). The deny tells the agent and the
developer that Tempa has no profile and how to fix it; the account policy's "ask once" becomes "deny once".

**Gemini CLI asks depending on its version** (TEMPA-152). Its BeforeTool hooks can answer `ask` since v0.36.0
(the TEMPA-150 spike), which forces Gemini's own confirmation, so the matrix says `native`. The adapter knows the
version from `gemini --version` (checked once a day at session start) and applies `ask-as-deny` itself for an
older version, or while the version is unknown (the first session after install). `degradeDecision` leaves
Gemini's asks alone; `geminiRespond(decision, on, asks)` and `geminiDialect(version)` do the rest.

**Antigravity asks with `force_ask`** (TEMPA-179), which prompts also after a developer's "always allow", so the
matrix says `native`. Headless (`CI`, `GITHUB_ACTIONS`, no controlling terminal: `headlessSession` in `degrade.ts`,
shared with the Gemini CLI) nothing can prompt and Antigravity would deny without Tempa's reason, so the adapter
applies `ask-as-deny` itself there; `antigravityRespond(decision, on, asks)` and `antigravityDialect(headless)` do
it. The profile's shell ask and deny rules also go into the CLI settings' `permissions`
([cli.md](cli.md#antigravity-permission-rules)) as a second line; the hook does not rely on them.

Where a harness has a native confirmation mechanism outside its hooks, the per-harness story uses it before
falling back to this rule: execpolicy `prefix_rules` with `prompt` on Codex (TEMPA-143), Policy Engine
`ask_user` rules on a Gemini CLI that cannot ask from its hooks (TEMPA-153). A dialect says so with `asksItself`: an ask for a call the harness will
ask about itself gets no decision from the hook. On Gemini that is a shell command a rendered `ask_user` rule
covers, in the user policy file rendered from this profile. On Codex that is a shell command a rendered prompt rule covers,
in the default permission mode, in a project Codex trusts ([hooks.md](hooks.md#codex)). Policies written in Rego
cannot be rendered as rules ahead of time, so their asks stay denies with instructions.

## Rendering

The profile is harness-neutral. Each harness has a **renderer** that turns it into a **render plan**: what to
write where. One apply step (`applyRender`) executes any harness's plan the same way, so a renderer only
decides the layout and never writes a file itself. Both halves live in `client/src/render/`.

```ts
interface Renderer {
  id: Harness;
  plan(profile: Profile, env?: RenderEnvironment): RenderPlan;   // pure and deterministic
}

interface RenderPlan {
  harness: Harness;
  profileVersion: string;
  files: PlannedFile[];          // { path, content, kind, asset, target?: "repo" | "user", mode? }
  settings: SettingsMerge[];     // Tempa's part of a settings file, see below
  skipped: { asset: string; reason: string }[];
  handedOver?: string[];         // repo paths another harness's render owns now: left in place, not deleted
}
```

- **Input**: the signed profile (standards, skills with their files, commands, agents, MCP endpoints,
  permissions, telemetry flags) and a `RenderEnvironment` with what the session knows besides the profile
  (the OTEL endpoint, the device id and the headers helper, for the harness's telemetry config). Claude Code
  needs no environment: its MCP comes from the plugin's `.mcp.json` and its telemetry `env` block is written
  by `client/src/telemetry/claude-settings.ts` (see [cli.md](cli.md#telemetry)).
- **Targets**: `repo` paths are relative to the working tree, `user` paths to the home directory
  (`~/.codex/config.toml`). Everything in the repo is kept out of git; nothing at the user level is.
- **Files** carry the header from `header(profileVersion, contentHash)`: an HTML comment for Markdown (after
  the frontmatter), or `header(..., "#")` for TOML, YAML and scripts. `mode` sets the file mode (0o755 for a
  script); the default is 0o644.
- **Settings merges** edit a file the developer shares with Tempa, and Tempa owns only its part of it:
  - `format: "json"`: `lists` (entries Tempa adds to an array at a key path, such as
    `["permissions", "allow"]`) and `values` (keys Tempa sets in an object at a key path, such as `["env"]`).
    The developer's own entries and keys stay theirs; a later render removes only what Tempa added.
  - `format: "block"`: a block of lines between `# >>> tempa` and `# <<< tempa` (with the file's line
    comment) in a TOML, YAML or ini file; the rest of the file is left alone. In TOML the block starts with a
    table header (`[mcp_servers.tempa]`) so its keys never join the developer's table above it.
  - A file Tempa created is deleted again once nothing of Tempa's is left in it.

### What apply does, for every harness

| Step | Repo | User |
|------|------|------|
| Never overwrite a file git tracks; report it and skip | ✓ | – |
| Refuse a path that leaves the root (absolute, `..`), in the plan or an old manifest | ✓ | ✓ |
| Refuse a symlink anywhere on the path | ✓ | ✓ |
| Leave alone a file at a Tempa path that Tempa did not write (no `tempa: managed by Tempa` in it) | ✓ | ✓ |
| Content hash per file in a manifest; restore an edited file on the next sync (`restored`) | ✓ | ✓ |
| Remove files of an older profile; keep (and report) one the developer edited since | ✓ | ✓ |
| Drop a `handedOver` path from the manifest without deleting the file (another harness's render owns it now) | ✓ | – |
| Remove a `tempa-*` folder once it is empty | ✓ | ✓ |
| List every path in the harness's own block in `.git/info/exclude` | ✓ | – |
| Drift for `tempa doctor` (`checkDrift`, `checkDriftAt`) | ✓ | ✓ |

- **One manifest per harness and level.** Claude Code keeps `tempa-manifest.json` in the worktree's git dir;
  another harness uses `tempa-manifest-<harness>.json` next to it, so rendering Codex never removes Claude
  Code's files. The user-level manifest lives where the caller says (`ApplyOptions.user`, under `~/.tempa`).
  Without `user`, user-level parts are reported as not written.
- **One exclude block per harness**: `# >>> tempa` for Claude Code (unchanged), `# >>> tempa:<harness>` for
  the others.
- **Manifest version 2** records each file's hash and kind, what Tempa owns in each settings file and the
  excluded paths. A version 1 manifest (Claude Code before TEMPA-126) is read and migrated on the next sync.

### Claude Code

`claudeCodeRenderer` writes exactly what Tempa wrote before the interface existed; a golden test
(`client/test/render-golden.test.ts`, recorded before the refactor) holds every byte across two syncs. Standards,
skills, commands and agents go to `.claude/rules`, `.claude/skills`, `.claude/commands` and `.claude/agents`;
permissions are a JSON merge into `.claude/settings.local.json`. The layout is in [cli.md](cli.md#rendering-into-claude-code).

### GitHub Copilot (TEMPA-162)

`copilotRenderer` writes standards as `.github/instructions/tempa-<name>.instructions.md` with `applyTo`
(Claude Code's `paths` become `applyTo`; default `**`), skills in `.github/skills/tempa-<name>/`, commands as
skills there too (`commands-as-skills`) and agents as `.github/agents/tempa-<name>.agent.md`. Permissions are
left to the hook and the MCP proxy comes with the plugin (TEMPA-164). At the user level it writes Copilot's
telemetry (TEMPA-165, [telemetry.md](telemetry.md#github-copilot-tempa-165)): the wrapper
`~/.tempa/copilot-otel.sh` (kind `telemetry`) and a JSON merge of `telemetry.headersProvider` into
`~/.copilot/settings.json`, both from the CLI's command line in the `RenderEnvironment` and the same for every
repo, so renders from different repos never fight over them. The Copilot
dialect of the hook (`copilotDialect`) renders this layout at `sessionStart` with a user-level manifest
(`renderSession`), and its summary points at it; `tempa sync --harness copilot` does the same from a terminal.
Golden test:
`client/test/render-copilot.test.ts`. The layout is in [cli.md](cli.md#rendering-into-github-copilot).

Where the files come from (read 2026-11-01): the Copilot CLI reads `.github/instructions/**/*.instructions.md`,
`AGENTS.md`, `CLAUDE.md`, skills in `.github/skills`, `.claude/skills` and `.agents/skills`, but not
`.claude/rules` ([CLI custom instructions](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-custom-instructions),
[CLI skills](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/create-skills)). VS Code
reads `.github/instructions` for Copilot and `.claude/rules` (with `paths`) for its Claude agent
([VS Code custom instructions](https://code.visualstudio.com/docs/copilot/customization/custom-instructions)).
Agent profiles take `name`, `description`, `tools` (Claude Code's names map by alias) and `model`, and Copilot
keeps one agent per file name across locations
([custom agents](https://docs.github.com/en/copilot/reference/custom-agents-configuration)).

Checked with the Copilot CLI 1.0.105 (TEMPA-167, `copilot instruction list`, `copilot skill list` and prompt-mode
sessions): it loads git-excluded `.github/instructions/tempa-*.instructions.md` (with `applyTo: "**"` their text
is in the model's context), `.github/skills/tempa-*` as project skills with `commandName` `tempa-<name>`
(user-invocable, so `/tempa-<name>` in an interactive session; in `-p` the text goes to the model, which can
load the skill with its `skill` tool) and a `.github/agents/tempa-<name>.agent.md` with `tools: Read, Grep,
Glob, Bash` and no `model`, without warnings: run with `--agent`, it is offered `view`, `grep`, `glob`, `bash`
(with `read_bash`, `stop_bash`, `list_bash`), `skill` and `sql`, and the session's model.

**On a machine with both harnesses (TEMPA-161).** In a repo where Claude Code rendered too, Copilot would see a
skill twice (`.claude/skills/tempa-<name>` and `.github/skills/tempa-<name>`), so the Copilot renderer leaves out
every skill Claude Code's manifest holds (`RenderEnvironment.claudeCodeFiles`) and reports it as skipped; the
next Copilot render after Claude Code's files are gone writes them again. Standards are not duplicated: the
Copilot CLI does not read `.claude/rules`, and Claude Code does not read `.github/`. Agents carry the same file
name (`tempa-<name>`) in both places, which Copilot keeps once. Commands are skills only in Copilot's render
(Claude Code's are `.claude/commands`, which Copilot does not read). Hooks: see [hooks.md](hooks.md#github-copilot).

### Codex (TEMPA-144)

`codexRenderer` packs the standards into the repo-root `AGENTS.md` with `standardsWithinSizeCap` (24 KiB of
Codex's 32 KiB `project_doc_max_bytes`; summarised ones in full in `.codex/tempa-standards/<name>.md`), writes
skills and commands (`commands-as-skills`) to `.agents/skills/tempa-<name>/` and agents as TOML to
`.codex/agents/tempa-<name>.toml` (`name`, `description`, `developer_instructions`). A repo that commits its own
`AGENTS.md` gets `AGENTS.override.md` with that text first: Codex reads one file per directory and prefers the
override (`RenderEnvironment.committedAgentsMd`, filled by `renderProfile`). Golden test:
`client/test/render-codex.test.ts`; the layout is in [cli.md](cli.md#rendering-into-codex).

Where the files come from (read 2026-11-02): [AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
(discovery, override, the 32 KiB limit) and [subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents)
(the TOML fields). Checked on Codex CLI 0.157.1 (TEMPA-149): Codex reads the git-excluded `AGENTS.md`,
`AGENTS.override.md` (and then not `AGENTS.md`), `.agents/skills` and `.codex/agents` of a trusted project;
`project_doc_max_bytes` cuts the text at the limit, mid-line, rather than leaving the file out; an agent is
spawned by its `name` (`agent_type`), and a hyphen in the name works as well as `tempa_<name>`; a command
rendered as a skill is picked when the developer asks for the command. Whether `.codex/agents` loads in a project
Codex does not trust is not checked. GitHub Copilot also reads `AGENTS.md` and `.agents/skills`, so a machine with both harnesses sees
Tempa's standards and skills twice in Copilot; deduplicating them as TEMPA-161 did for Claude Code's skills is a
follow-up.

### Gemini CLI (TEMPA-154)

`geminiRenderer` writes the standards in full into the repo-root context file: `GEMINI.md`, or the first name of
`context.fileName` the repo does not commit (`RenderEnvironment.geminiContextFileNames` and `committedFiles`,
filled by `renderProfile` from the project's and the user's `settings.json` and git). When the repo commits every
name, it writes `TEMPA.md` and adds it to `context.fileName` in `.gemini/settings.json` (a JSON list merge, so the
developer's names stay theirs). Skills go to `.gemini/skills/tempa-<name>/`, commands natively as TOML in
`.gemini/commands/tempa-<name>.toml` (`$ARGUMENTS` as `{{args}}`), agents to `.gemini/agents/tempa-<name>.md` with
Claude Code's tool names mapped to Gemini's. Golden test: `client/test/render-gemini.test.ts`; the layout is in
[cli.md](cli.md#rendering-into-gemini-cli).

Where the files come from (read 2026-11-04): the [GEMINI.md](https://geminicli.com/docs/cli/gemini-md/),
[skills](https://geminicli.com/docs/cli/skills/), [custom commands](https://geminicli.com/docs/cli/custom-commands/)
and [subagents](https://geminicli.com/docs/core/subagents/) docs, and the source (`utils/memoryDiscovery.ts`: context
files are found without ignore rules, in trusted folders). **Next to Codex** (TEMPA-161's pattern): Gemini reads
`.agents/skills` too and prefers it, and may read `AGENTS.md`, so the Gemini renderer leaves out what Codex's
manifest holds there (`RenderEnvironment.codexFiles`) and reports it. Unverified until TEMPA-158: that Gemini loads
git-excluded skills, commands and agents from `.gemini/`, and whether an agent with `tools: []` gets no tools.

### Antigravity (TEMPA-180)

`antigravityRenderer` writes each standard as a rule `.agents/rules/tempa-<name>.md` with the frontmatter
Antigravity needs (`trigger: always_on` for locked standards and those without `paths`, else `trigger: glob` with
`globs`; `description`); a rule over Antigravity's 24,000 bytes summarises the standard with `standardsWithinSizeCap`
and points at its full text in `.agents/tempa-standards/<name>.md`. Skills and commands (`commands-as-skills`) go
to `.agents/skills/tempa-<name>/`, agents to `.agents/agents/tempa-<name>.md` with Claude Code's tool names mapped
to Antigravity's (the inverse of `ANTIGRAVITY_TOOLS.claudeCodeNames`; unknown ones dropped and reported, since an
unknown name can hang a subagent), `subagent: true` and `mainAgent: false`. The Antigravity dialect renders at
SessionStart, and `tempa sync --harness antigravity` does the same from a terminal. Golden test:
`client/test/render-antigravity.test.ts`; the layout is in [cli.md](cli.md#rendering-into-antigravity).

**Next to Codex and the Gemini CLI.** Antigravity reads `.agents/skills`, `AGENTS.md` and `GEMINI.md`, so
`renderProfile` passes the files of Codex's and Gemini's manifests that are still on disk
(`RenderEnvironment.codexFiles`, `geminiFiles`). A skill whose `SKILL.md` Codex holds is left to Codex; since the
path is the same, a copy Antigravity rendered earlier goes into `RenderPlan.handedOver`, and apply drops it from
Antigravity's manifest without deleting it. When Codex's `AGENTS.md` or Gemini's `GEMINI.md` (or `AGENTS.md`)
carries the standards, no rules are written. With both, Antigravity reads the standards twice, which the render
reports. Where the files come from: Antigravity's docs, read 2026-11-05 (TEMPA-176);
what only a real `agy` can confirm is in TEMPA-185.

### Shared building blocks

Pure functions the per-harness renderers combine.

- **`standardsWithinSizeCap(standards, { capBytes, fullTextPath, preamble? })`**
  (`standards-within-size-cap`): one instructions document under a byte cap. Locked standards come first;
  standards go in full in that order until one no longer fits, and from there each is a one-line summary with
  a pointer to its full text (`fullTextPath`, a file the renderer also writes). Text is never cut mid-file:
  a locked standard that is too large is summarised too, and when even the summaries exceed the cap the
  result has `fits: false` for the renderer to report. Returns `content`, `bytes`, `full`, `summarised`,
  `fits`.
- **`commandAsSkill(command)`, `commandsAsSkills(commands, skills)`** (`commands-as-skills`): a command as a
  skill with the same name, whose description says to use it when the developer asks for the command, with a
  note on `$ARGUMENTS` and the `argument-hint`. Claude Code-only frontmatter (`allowed-tools`, `model`, …) is
  dropped and reported; a skill wins a name clash. The result is an ordinary skill asset, rendered like any
  other.
- **`renderMarkdown`, `splitFrontmatter`, `setFrontmatterKey`, `safeRelativePath`, `skillFiles`, `NAME_PATTERN`**
  (`markdown.ts`): the header after the frontmatter, `name: tempa-<name>` for skills and agents, safe skill
  file paths, a skill's files under any skills folder.

### Writing a renderer (TEMPA-144, TEMPA-154, TEMPA-162, TEMPA-180)

1. Implement `Renderer` in `client/src/render/<harness>.ts`: map each asset kind to the harness's paths, use
   the building blocks for the gaps the capability matrix names, and put config edits in `settings` rather than
   writing them. Name Tempa's files and folders `tempa-<name>` so cleanup and empty-folder removal work.
2. Set it as the adapter's `renderer` and pass `ApplyOptions.user` when the plan has user-level parts.
3. Add a golden test like Claude Code's, plus fixtures for the harness's own files.
4. Open questions per harness: a file two harnesses both read (`AGENTS.md` for Codex and Copilot) can belong to
   one harness's plan only (where two renders write the same path, the one that yields lists it in `handedOver`,
   as Antigravity does for Codex's skills); user-level files are shared by every repo, so render them independent of the repo's
   profile or keyed by it.

## Plugin packaging

Every harness gets its plugin from one source (TEMPA-140): a shared **core** plus a small **overlay** per
harness for what only that harness reads (hooks, commands, agents, its own manifest). One build assembles them,
checks every manifest against a schema and the overlays against the capability matrix, and the release ships
them together.

| Path | What |
|------|------|
| `plugins/core/` | Shared by every harness: `bin/tempa-launch` (the launcher), `bin/tempa-launch.cmd` and `bin/tempa-launch.ps1` (its Windows twin, TEMPA-115, [install.md](install.md#windows)), `bin/tempa-launch.mjs` (the Node launcher for harnesses that run one hook command line on every OS: Gemini CLI and Antigravity, which take it from here since TEMPA-177), `scripts/tempa` (the `/tempa:install-cli` wrapper), `plugin.json` (the [Agent Plugins 1.0](https://agent-plugins.org) manifest, without a version) and `mcp.json` (one `tempa` server running `./bin/tempa-launch mcp`). Skills shipped with every plugin would go in `skills/`; there are none yet |
| `plugins/overlays/claude-code/` | `.claude-plugin/plugin.json`, `.mcp.json`, `hooks/hooks.json`, `commands/`: the files the plugin always had |
| `plugins/overlays/codex/` | `.codex-plugin/plugin.overlay.json` (the hooks and skills paths, the `interface`, the onboarding skill in `extensions.com.openai`), `hooks/hooks.json` calling `tempa hook --harness codex`, `skills/login/`; no `mcp.json`, since the CLI writes the MCP server into `~/.codex/config.toml` (see [Codex](#codex-tempa-141)) |
| `plugins/overlays/copilot/` | `com.github.copilot/hooks/hooks.json` calling `tempa hook --harness copilot` (see [GitHub Copilot](#github-copilot-tempa-159)), `plugin.overlay.json` (the plugin's own repository, TEMPA-116) |
| `plugins/overlays/gemini-cli/` | `gemini-extension.overlay.json` (the MCP server), `hooks/hooks.json` calling `node "${extensionPath}${/}bin${/}tempa-launch.mjs" hook --harness gemini-cli`, `skills/tempa-login/` (see [Gemini CLI](#gemini-cli-tempa-151)) |
| `plugins/overlays/antigravity/` | `plugin.overlay.json` (Antigravity's `$schema` and a `displayName`), `mcp_config.json` (`node ${PLUGIN_ROOT}/bin/tempa-launch.mjs mcp --harness antigravity`), a root `hooks.json` with one group `tempa` calling `node ./bin/tempa-launch.mjs hook --harness antigravity --event <Event>`, `skills/tempa-login/` (see [Antigravity](#antigravity-tempa-177)) |
| `plugins/repos/<harness>/` | What a plugin's own repository carries next to the plugin (TEMPA-171): its marketplace, README, `LICENSE` and `SECURITY.md` (TEMPA-110; see [Release and CI](#the-build)) |
| `plugins/schema/` | One JSON Schema per manifest, written from the vendor docs; `x-source` says where from and when, `x-unverified` what is still to check |

### The build

`node client/build-plugins.mjs [--out <dir>] [--cli client/dist/tempa.js] [--harness <id>]...` (also
`pnpm --filter @devleaps/tempa build:plugins`) writes `dist/plugins/<harness>/` for every harness, or the ones
named, and exits 1 on any problem. The logic is TypeScript in `client/plugins/` and shares the capability
matrices with the CLI; the `.mjs` bundles it with esbuild first, so it runs on Node 20. Per harness
(`PLUGIN_SPECS` in `client/plugins/build.ts`):

1. **Core**: the core paths the harness reads. Claude Code takes only the launcher and the wrapper; Codex and
   Copilot also take `skills/` (Copilot has its own `mcp.json` that names its harness; Codex's MCP server is
   in its config, see below); Gemini CLI and Antigravity take `skills/` and the Node launcher
   (`bin/tempa-launch.mjs`) but not the Agent Plugins `mcp.json`.
2. **Overlay**: every file of `plugins/overlays/<harness>/`. An overlay file at a core path is an error, so the
   core cannot be overridden by accident.
3. **Generated manifest**: Copilot and Antigravity get `plugin.json`, the core's manifest with the CLI's version
   (from `client/package.json`) after the name, deep-merged with `plugin.overlay.json`. Codex gets
   `.codex-plugin/plugin.json`: the same fields without the Agent Plugins `$schema`, merged with
   `.codex-plugin/plugin.overlay.json`, and no root `plugin.json` (Codex 0.157 runs no hooks of a plugin whose
   manifest is the root `plugin.json`, TEMPA-149; the spec's `forbidden` makes the build refuse one). Gemini CLI
   gets `gemini-extension.json`: the core's name, version and description plus `gemini-extension.overlay.json`.
   Claude Code's manifest is the overlay's own file, unchanged, so it is checked rather than generated.
4. **CLI**: with `--cli`, the bundled CLI as `bin/tempa.mjs` (mode 755), as the release always did, and the
   `THIRD_PARTY_NOTICES.md` that `client/build.mjs` writes next to it (every bundled package's licence, TEMPA-110)
   at the plugin root; a CLI without it is refused.
5. **Checks** (`checkPlugin`): every manifest passes its schema; every `name` is `tempa` and every string
   `version` is the CLI's; every `./` path a manifest names is in the plugin; the surfaces match the capability
   matrix (below); every hook calls `tempa-launch` with the plugin's own `--harness`; the launcher is
   executable.

| Harness | Output | Released |
|---------|--------|----------|
| `claude-code` | `.claude-plugin/plugin.json`, `.mcp.json`, `hooks/hooks.json`, `commands/`, `bin/tempa-launch` (and its Windows `.cmd` and `.ps1`), `scripts/tempa` | Yes: `Devleaps/tempa-claude-code` (TEMPA-171) and, for a transition, `plugin-release`, installed as `tempa@devleaps` |
| `codex` | `.codex-plugin/plugin.json`, `hooks/hooks.json`, `skills/login/SKILL.md`, `bin/`, `scripts/` | Yes: `Devleaps/tempa-codex` (alpha) and, for a transition, `plugin-release-codex`, installed as `tempa@devleaps` from `.agents/plugins/marketplace.json` (since TEMPA-141) |
| `copilot` | `plugin.json`, `mcp.json`, `com.github.copilot/hooks/hooks.json`, `bin/`, `scripts/` | Yes: `Devleaps/tempa-copilot` (TEMPA-171) and, for a transition, `plugin-release-copilot`, installed as `tempa@devleaps` from `.github/plugin/marketplace.json` (since TEMPA-160) |
| `gemini-cli` | `gemini-extension.json`, `hooks/hooks.json`, `skills/tempa-login/SKILL.md`, `bin/` (with `tempa-launch.mjs`), `scripts/` | Yes: `Devleaps/tempa-gemini-cli` (alpha) and, for a transition, `plugin-release-gemini-cli`, installed with `gemini extensions install https://github.com/Devleaps/tempa-gemini-cli` (since TEMPA-151) |
| `antigravity` | `plugin.json` (Antigravity's schema), `mcp_config.json`, `hooks.json`, `skills/tempa-login/SKILL.md`, `bin/` (with `tempa-launch.mjs`), `scripts/` | Yes: `Devleaps/tempa-antigravity` (alpha) and, for a transition, `plugin-release-antigravity`, installed with `agy plugin install https://github.com/Devleaps/tempa-antigravity` (since TEMPA-178) |

**Claude Code stays byte for byte the same.** `client/test/golden/claude-code-plugin.txt` holds the mode, git
blob hash and path of every file the plugin had before TEMPA-140, in the format of
`git ls-tree -r origin/plugin-release`; the assembled plugin must match it. Change it only on purpose, since
every developer's `tempa@devleaps` update gets exactly these files.

**Release and CI.** `release-cli.yml` runs the build with `--cli` before the npm publish (so a broken plugin
stops the release), then commits each released plugin plus a README to its spec's `releaseBranch`:
`node client/build-plugins.mjs --released` prints `<harness> <branch>` per plugin whose spec says `released`.
Claude Code goes to `plugin-release`, as before (the step fails if it is missing from the list); Copilot goes to
`plugin-release-copilot` (since TEMPA-160), Codex to `plugin-release-codex` (since TEMPA-141), Gemini CLI to
`plugin-release-gemini-cli` (since TEMPA-151) and Antigravity to `plugin-release-antigravity` (since TEMPA-178). The
`plugins` job in `ci.yml` is the same build as a dry run on every pull request that touches `client/` or `plugins/`
(and on every push to `main`, see `scripts/ci-changes.sh`): it starts each plugin's launcher
with its bundled CLI and keeps `dist/plugins/` as the artifact `tempa-plugins` (the zip drops the executable
bits). Nothing else is published until the harness's epic ships.

**Plugin repositories (TEMPA-171).** Every released spec has a `repo` and so a repository of its own:
`Devleaps/tempa-claude-code`, `Devleaps/tempa-copilot`, and in alpha `Devleaps/tempa-codex`,
`Devleaps/tempa-gemini-cli` and `Devleaps/tempa-antigravity`. `--repos-out <dir>` writes its tree: the plugin plus
`plugins/repos/<harness>/` (the repository's marketplace where it has one, README, LICENSE and SECURITY.md; a file
there may not shadow a plugin file), checked by `checkRepo`: the marketplace is `devleaps` with one plugin, `tempa`,
whose source is `./` (the repository root, checked with `claude plugin validate` and a local `claude plugin
install` and `copilot plugin install`), and the Copilot and Codex ones pass their schemas. Gemini CLI and
Antigravity have no marketplace: their harness installs the repository root, so the manifest must be there. Every
text file of the tree (the bundled CLI, launchers,
hooks and manifests included) goes through `publicText` (TEMPA-240): story ids are dropped and `docs/<page>.md`
links become the public docs (the page when it is published there, else the docs index); `checkRepo` fails the
build when a story id or a monorepo docs path is still left. `--repos` prints `<harness> <owner/name>`.
`publish-plugin-repos.yml` (called by `release-cli.yml` on every tag, or by hand) pushes each tree as one commit
on the repository's `main`, made in a fresh repository so no history of this one goes along, and tags it
`v<version>`. The marketplaces in this repository point at those repositories; the `plugin-release-*` branches
stay for a transition period, for installs made from them. See [install.md](install.md#plugin-repositories).

### Capability-driven overlays

A plugin carries a surface only where the harness's capability matrix supports it, and must carry the
guardrails where it can:

| Surface | Decided by | Rule |
|---------|------------|------|
| Hooks | `deny` | Shipped exactly when `deny` is not `none` (ask degrades inside the hook) |
| MCP declaration | `mcp_proxy` | Shipped exactly when `mcp_proxy` is not `none`, unless the spec's `mcpFromCli` says the CLI writes it into the harness's config (Codex); then never |
| Commands | `commands` | Only when `native`; Codex's `commands-as-skills` renders them as skills instead |
| Agents | `subagents` | Only when `native` |
| Skills | `skills` | Only when `native` |

Each spec names where its harness reads a surface (`commands/` for Codex too, so a Codex overlay that adds
commands fails the build). Tests turn a matrix entry to `none` and check that the build refuses the plugin.

### What is verified

Read on 2026-11-01. The schemas carry the same notes.

| Format | Verified | To verify |
|--------|----------|-----------|
| Agent Plugins 1.0 (`plugin.json`, `mcp.json`, `skills/`, reverse-DNS `extensions` and folders) | The spec at agent-plugins.org: version 1.0.0, status Published. A stdio `command` is a bare name or a `./` path; `${PLUGIN_ROOT}` is expanded in `args`, `env` and `cwd` only. Codex and Copilot both document the 1.0.0 schema URLs | – |
| Claude Code | Released since TEMPA-019; `args` and `onFailure` proven in the TEMPA-004 spike | `displayName` is not in the plugins reference (accepted in practice) |
| Codex ([build plugins](https://developers.openai.com/codex/plugins/build), [hooks](https://learn.chatgpt.com/docs/hooks), Codex CLI 0.157.1 and its source, TEMPA-149) | `.codex-plugin/plugin.json` with `hooks`, `skills`, `interface` and `extensions.com.openai.onboardingSkill`: the CLI lists and runs its hooks; a root Agent Plugins `plugin.json` is read first and then no hook runs (`loader.rs`); hook events, `timeout` in seconds (SessionEnd at most 3); `command` runs through a shell with `PLUGIN_ROOT` (and `CLAUDE_PLUGIN_ROOT`, `PLUGIN_DATA`) set, so `"$PLUGIN_ROOT/bin/tempa-launch"` expands; exit 2 blocks, with stderr as the reason; `.agents/plugins/marketplace.json` wins over `.claude-plugin/marketplace.json`; a `url` source with `ref` clones that branch of a private repository with the developer's git credential; `codex plugin add <plugin>@<marketplace>` installs; installs in `~/.codex/plugins/cache/<marketplace>/<plugin>/<version>/` (the manifest's `version`; an update replaces the folder); plugin hooks run only once trusted, by a hash of each hook's declaration (not the plugin's other files, in 0.157.1) | That `plugin-release-codex` installs once it exists (the first release after TEMPA-141 creates it); Codex's main branch also hashes the plugin's content into the trust, so a later Codex asks again after every plugin update |
| Antigravity ([plugins](https://antigravity.google/docs/plugins), [build plugins](https://antigravity.google/docs/build-plugins/), [plugin.json schema](https://antigravity.google/schemas/v1/plugin.json), [hooks](https://antigravity.google/docs/hooks), 2026-11-05) | `plugin.json` keys (`additionalProperties: false`: an unknown key is reported, a known key of the wrong type stops the plugin loading); root `mcp_config.json` with `${PLUGIN_ROOT}` expanded in `args`; a root `hooks.json` of named groups, `timeout` in seconds; hook commands run in the plugin root and should use relative paths; installs in `~/.gemini/config/plugins/<name>/`; skills need `name` matching the folder; no `commands/`. Checked with `agy` 1.5.2 (TEMPA-185): `agy plugin validate --strict` passes; `agy plugin install <folder>` lands in `~/.gemini/config/plugins/tempa/`; plugin hooks run in the plugin folder with the CLI's `PATH` (so `node` resolves as in the developer's shell) and no `PLUGIN_ROOT`; the MCP server starts with `${PLUGIN_ROOT}` expanded | That a GitHub subpath with a branch installs, also from a private repository (the release branch does not exist yet); whether plugin hooks run in the App and the IDE; `node` on the hook's PATH when the App starts without a login shell; how the ACP server and Windows split the command (TEMPA-184, TEMPA-208) |
| GitHub Copilot ([plugin reference](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-plugin-reference), [hooks](https://docs.github.com/en/copilot/reference/hooks-configuration), [VS Code agent plugins](https://code.visualstudio.com/docs/agents/reference/agent-plugin-reference)) | `com.github.copilot/hooks/hooks.json`, `version: 1`, camelCase events, `bash`, `command`, `timeoutSec` (default 30); a root Agent Plugins `plugin.json` wins over `.claude-plugin/plugin.json`; marketplaces read from `marketplace.json`, `.plugin/`, `.github/plugin/`, `.claude-plugin/`, first found wins; installs in `~/.copilot/installed-plugins/<marketplace>/<plugin>`; exit 2 and crashes deny a `preToolUse`, a timeout allows it; VS Code expands `${PLUGIN_ROOT}` in an Agent Plugins hook command and discovers CLI-installed plugins. Recorded with the Copilot CLI 1.0.105 (TEMPA-167): plugin hooks run `bash` in the plugin's folder with `PLUGIN_ROOT`, `COPILOT_PLUGIN_ROOT` and `CLAUDE_PLUGIN_ROOT` (and `PLUGIN_DATA`, `CLAUDE_PROJECT_DIR`, `COPILOT_PROJECT_DIR`) set; `mcp.json` servers start in the plugin's folder with the same variables, `${PLUGIN_ROOT}` and `${PWD}` expanded in `args` and `env`; a local install (`copilot plugin install ./path`, deprecated) lands in `installed-plugins/_direct/<folder name>`. The Copilot CLI 0.0.400 reads only the legacy files (`.mcp.json`, `hooks.json`), so it runs neither Tempa's hooks nor its MCP server | Whether VS Code runs `bash` or only `command`; which marketplace file VS Code reads; the plugin commands format (unused: the profile's commands are rendered as skills, TEMPA-162) |
| Gemini CLI ([extensions](https://geminicli.com/docs/extensions/reference/), [hooks](https://geminicli.com/docs/hooks/reference/), source 2026-11-04) | `gemini-extension.json` fields, `${extensionPath}` and `${/}` in the manifest and `hooks/hooks.json`; the hooks file shape (`{"hooks": {"<Event>": [{matcher, hooks: [{type, command, timeout}]}]}}`, timeout in ms); install from git with `--ref`, a copy in `~/.gemini/extensions/<name>`; hooks run through bash or PowerShell; only project hooks are fingerprinted | That `--consent` skips the release-or-clone question; that `node` is on the hook's PATH for every install; that a private repository clones with the developer's git credentials (TEMPA-158) |

### GitHub Copilot (TEMPA-159)

- **Its own marketplace.** `.github/plugin/marketplace.json` (marketplace `devleaps`, plugin `tempa` from
  `Devleaps/tempa-copilot` since TEMPA-171, before that from `plugin-release-copilot`). The Copilot CLI reads it before `.claude-plugin/marketplace.json`, so
  `copilot plugin marketplace add Devleaps/tempa` never sees the Claude Code entry and never runs the Claude
  Code hooks with `--harness claude-code`. Claude Code only reads `.claude-plugin/`. The same names in both,
  `tempa@devleaps`, make one `enabledPlugins` entry right for each harness (Copilot also reads
  `enabledPlugins` and `extraKnownMarketplaces` from `.claude/settings.json`). Install steps are in
  [install.md](install.md#github-copilot).
- **Hooks for the CLI and VS Code.** Each handler has two lines: `bash`, which the Copilot CLI runs on macOS
  and Linux, and `command`, the field VS Code's reference shows (the CLI only uses it where there is no
  `bash`, so on Windows, where it fails and `preToolUse` fails closed). VS Code expands and sets
  `${PLUGIN_ROOT}` for an Agent Plugins hook. The CLI's docs name no plugin-root variable for hooks, but the
  Copilot CLI 1.0.105 sets `PLUGIN_ROOT` (and `COPILOT_PLUGIN_ROOT`) and runs plugin hooks in the plugin's
  folder (TEMPA-167). The `bash` line tries `PLUGIN_ROOT`, then `COPILOT_PLUGIN_ROOT`, then the install path
  `${COPILOT_HOME:-~/.copilot}/installed-plugins/devleaps/tempa`, which only a marketplace install has (a local
  install is in `_direct/<folder name>`). A test runs that line in `sh` for each case.
- **Timeouts.** Copilot allows a tool call whose hook times out (default 30 s), so `preToolUse` has
  `timeoutSec: 10` and the hook adapter answers well inside it (TEMPA-160). `sessionStart` (sync and render)
  has 15, the rest 10. `userPromptSubmitted` cannot block in Copilot (a command hook's output is dropped), so
  the secret check on prompts is advisory there.
- **Fails closed.** When the launcher cannot start Tempa it answers Claude Code in Claude Code's format, as
  before, and every other harness with the fix on stderr and exit 2, which denies a Copilot `preToolUse` and
  blocks a Codex hook. Claude Code's plugin got a deliberate golden update for this (only `bin/tempa-launch`
  changed).
- **MCP** (TEMPA-164). The overlay's own `mcp.json` declares `tempa` as `./bin/tempa-launch mcp --harness
  copilot` (the Copilot spec takes no `mcp.json` from the core), so the proxy asks `/v1/mcp/session` for
  Copilot's profile. The Copilot CLI starts a plugin's server in the plugin's folder, so the declaration passes
  the session's directory as `"env": {"TEMPA_PROJECT_DIR": "${PWD}"}` and the proxy reads the repo from it
  (TEMPA-167; a value left unexpanded falls back to the working directory). The build checks that a
  plugin's MCP declaration names no other harness. The Copilot CLI and VS Code both start a plugin's MCP
  servers, so Tempa writes nothing into `~/.copilot/mcp-config.json` or `.vscode/mcp.json` (a second `tempa`
  entry would only duplicate it).
- **No commands, agents or skills in the plugin.** `/tempa:login` relies on Claude Code's background Bash, so a
  developer logs in with the plugin's launcher from a terminal. The profile's own commands, agents and skills
  are rendered into the repo instead (TEMPA-162, [above](#github-copilot-tempa-162)).
- **The hook passes its event.** Copilot's camelCase payloads do not name their event, so every hook line ends
  in `--event <name>` (TEMPA-160).
- **Released since TEMPA-160**, once the hook adapter existed (before it, `tempa hook --harness copilot` failed
  closed and would have blocked every tool call).

### The Copilot cloud agent (TEMPA-163)

The cloud agent runs on GitHub's runners, reads only hooks committed in the repo (`.github/hooks/*.json`: no
plugins, no user hooks) and sits behind a firewall that blocks hosts that are not allowlisted. So it gets
Tempa's guardrails only from files in the repo, which goes against "never write Tempa files into a repo's
committed tree". It is therefore **opt-in, per repo, through a pull request a person merges** (EPIC-E16
Decisions):

```sh
tempa copilot cloud-agent enable [--repo PATH] [--base BRANCH] [--branch NAME] [--cli PATH] [--no-push]
```

- **What it does.** Syncs the repo's profile, fetches the bundle the control plane builds and signs for the repo
  (`GET /v1/cloud-agent/bundle?repo=…&cli_version=…`, TEMPA-226; checked against the endpoint's published key
  before anything is committed), downloads its policy module, and builds one commit on a new branch
  (`tempa/copilot-cloud-agent-<config version>`, from the remote's default branch) with git plumbing on a
  temporary index: the developer's working tree, index and current branch are never touched, and an existing
  branch is never moved. It pushes the branch and opens the PR with `gh` when it is installed and logged in,
  else prints the compare URL. Tempa never merges it. `--no-push` builds the branch only, to read with
  `git show`.
- **What the PR adds.** `.github/hooks/tempa.json` (one `preToolUse` hook, `timeoutSec: 10`, that runs
  `node "$(git rev-parse --show-toplevel)/.github/tempa/tempa.mjs" hook --harness copilot --event preToolUse
  --bundle …/.github/tempa --bundle-key <key id>:<public key>`), and in `.github/tempa/`: the bundled CLI
  (`tempa.mjs`, one file with the bash grammar, ~1.8 MB; `--cli` picks another), `policy.wasm`, `bundle.json`
  and a `README.md` for whoever reads the repo. `bundle.json` holds only the policies' settings: `kind:
  tempa-cloud-agent-bundle`, tenant id and name, node, repo, config version, bundle names, `default_decision`,
  `allow_external_mcp`, the module's hash and the offline rules, signed by the control plane with the profile
  signing key (`signature`, like a profile). No user, no standards or skills, no MCP endpoints.
- **Tamper evidence** (TEMPA-226). The hook verifies `bundle.json` against the key the hooks file pins
  (`--bundle-key`): an edited bundle (say `offline.default_decision: allow`), one signed with another key id, or a
  hooks file without a pinned key fails closed, so every tool call is blocked until `enable` runs again. The
  hook reads the bundle once per session and keeps that copy in `~/.tempa/cloud-agent/<sha256(session)>/`, so a
  bundle switched mid-session (another commit, `git checkout`) is not used. It denies the agent's edits and writes
  to `.github/tempa/` and `.github/hooks/`, and shell commands that name them (or the kept copies). A determined
  agent could still disguise a path in a shell command; the signature then turns any change into a blocked
  session rather than looser rules.
- **What the hook decides**, with no login, no network and no files outside the repo but the session's copy of
  the bundle (`client/src/cloud-agent/hook.ts`): shell calls from the module, the way `/v1/decide` would (TEMPA-123b; `uv
  add`/`pip install` denied without the PyPI check, as the server does when PyPI is down); read-only tools allowed; MCP tools
  denied when `allow_external_mcp` is false (Tempa's MCP proxy cannot run there, it needs a device login), else
  left to Copilot; other tools left to Copilot, as the server defers them. A module whose hash does not match
  gives the bundle's offline default; a missing or broken bundle fails closed (exit 2 blocks the call). The cloud
  agent turns an `ask` into a deny.
- **Firewall allowlist: nothing.** The hook never calls Tempa or anything else, so no Tempa host
  (`api.<tempa domain>`, the OTLP endpoint) has to be added to the cloud agent's firewall allowlist, and nothing is
  reported back: decisions in the cloud agent show only in its session log, not in Tempa's KPIs. Node 20 or newer
  must be on the runner (GitHub's Ubuntu images have it; otherwise add `actions/setup-node` to
  `.github/workflows/copilot-setup-steps.yml`, which runs before the firewall is up).
- **Updating and stopping.** The bundle does not expire; it is the config version it was made from. Running the
  command again opens a new PR with the current policies and CLI. Deleting `.github/hooks/tempa.json` and
  `.github/tempa/` turns it off.
- **Unverified until a real cloud agent runs it:** that it runs `.github/hooks/tempa.json` with the camelCase
  payload and `bash`, from inside the repo, and that Node is on its runner. The Copilot CLI 1.0.105 does exactly
  that with a repo's `.github/hooks/*.json` in a trusted folder (also in `-p` with `--trust-folder`), and names
  MCP tools `<server>-<tool>` (TEMPA-167); the cloud agent is the same agent, but on GitHub's runners.
  The hook command, run with `bash -c` from a subdirectory with the built CLI, is tested
  (`client/test/copilot-cloud-agent.test.ts`, in the `policy-parity` CI job).

### Codex (TEMPA-141)

- **Its own marketplace.** `.agents/plugins/marketplace.json` in `Devleaps/tempa-codex` (marketplace `devleaps`,
  plugin `tempa` from the repository root, `policy.installation: AVAILABLE`); the one in this repository installs
  from `Devleaps/tempa-codex` too. Codex also reads `.claude-plugin/marketplace.json`
  as a legacy form, whose `tempa` entry is the Claude Code plugin; the `.agents/plugins/` file wins (checked on
  Codex CLI 0.157.1 with a local marketplace that had both, TEMPA-149). The schema is
  `plugins/schema/codex-marketplace.schema.json`.
- **Install from the command line.** `codex plugin add tempa@devleaps` installs the plugin (Codex CLI 0.157), so
  `tempa setup --yes` adds the marketplace and installs Tempa, then tells the developer to trust its hooks in
  `/hooks`. `tempa setup` and `tempa doctor` find the plugin in `~/.codex/plugins/cache/devleaps/tempa/<version>/`
  (the manifest's version; an update replaces the folder) and doctor starts its launcher.
- **Its own manifest.** The plugin ships `.codex-plugin/plugin.json`, not the Agent Plugins root `plugin.json`:
  Codex 0.157 reads a root `plugin.json` first and then loads no hooks from the plugin at all (TEMPA-149).
- **Hooks** call `"$PLUGIN_ROOT/bin/tempa-launch" hook --harness codex`, PreToolUse with 10 s and SessionEnd
  with 3 (Codex's maximum). The Codex CLI runs a marketplace plugin's hooks once the developer trusts them in
  `/hooks`; it runs `command` through a shell with `PLUGIN_ROOT` set (TEMPA-149). The IDE extension loads no
  plugins. So the CLI also writes `~/.codex/hooks.json` (TEMPA-145), which runs `~/.tempa/codex-hook.sh` by its
  absolute path; a release changes only that script, so the developer trusts those hooks once (checked: Codex
  hashes a hook's declaration, not the script it runs). Codex runs both sets for every event, side by side; the
  first Tempa process to claim an event answers it and the other says nothing ([hooks.md](hooks.md#codex)).
- **Where Codex keeps trust.** `[hooks.state."<key>"] trusted_hash = "sha256:…"` in `~/.codex/config.toml`, with
  the key `tempa@devleaps:hooks/hooks.json:<event>:<group>:<handler>` for the plugin's hooks and
  `<absolute path of ~/.codex/hooks.json>:<event>:0:0` for the user-level ones (`<event>` in snake case,
  `pre_tool_use`). The hash is Codex's TOML hash of the hook's normalised declaration (event, matcher, command,
  timeout); its app server reports it as `current_hash` (`hooks/list`), and `/hooks` writes it with
  `config/batchWrite`. `tempa doctor` (`Codex hook trust`, TEMPA-195) names the Tempa hooks with no trust entry:
  a fail while no `pre_tool_use` hook is trusted, a warning for the rest. It does not compare the hash, which
  Tempa cannot compute the way Codex does; Codex asks again itself when a declaration changes.
- **MCP** (TEMPA-146). The plugin declares no MCP server: the IDE extension loads no plugins, so the CLI writes
  `[mcp_servers.tempa]` (`mcp --harness codex`, through `~/.tempa/codex-mcp.sh` since TEMPA-195) into `~/.codex/config.toml`, which the CLI, the IDE
  extension and the desktop app share ([mcp-proxy.md](mcp-proxy.md#codex)). A plugin server as well would give
  Codex two `tempa` servers. The spec's `mcpFromCli` says so, and the build then refuses an MCP declaration in
  the plugin instead of requiring one.
- **Login.** `extensions.com.openai.onboardingSkill` points at `skills/login/SKILL.md`, which gives the agent the
  launcher's login command for the developer to run in a terminal. Codex lists it as the skill `tempa:login` in
  every session (TEMPA-149); a session without a login also gets Tempa's "not logged in" context. The plugin
  ships no commands or agents: the profile's commands become skills (TEMPA-144).
- **The launcher** names Codex's install steps when it cannot start Tempa (a deliberate golden update of the
  Claude Code plugin: only `bin/tempa-launch`).

### Gemini CLI (TEMPA-151)

- **No marketplace.** Gemini installs extensions from git: `gemini extensions install
  https://github.com/Devleaps/tempa-gemini-cli --consent` (what `tempa setup --yes` runs). For a `github.com` URL
  Gemini first looks at the repository's GitHub releases and otherwise clones; `--consent` answers the install's
  questions. The copy lands in `~/.gemini/extensions/tempa/`, where `tempa
  setup` and `tempa doctor` find it (doctor starts its launcher). Install steps: [install.md](install.md#gemini-cli).
- **One hook command for bash and PowerShell.** Gemini runs a hook's single `command` through `bash -c` on
  macOS and Linux and through PowerShell on Windows (`getShellConfiguration` in Gemini's source), so neither the
  shell launcher nor the `.cmd` can be named directly. Every hook runs `node
  "${extensionPath}${/}bin${/}tempa-launch.mjs" hook --harness gemini-cli`: Gemini is a Node program, so `node` is
  on the hook's PATH, and `bin/tempa-launch.mjs` (in the core since TEMPA-177, shared with Antigravity) starts `tempa-launch` with `/bin/sh` or
  `tempa-launch.ps1` with Windows PowerShell, passing stdin, output and the exit code through. A hook that ends
  any other way than 0 or 2 becomes 2, since Gemini reads exit 1 as an allow; exit 2 with the reason on stderr is
  a deny. The build checks that each hook still names `tempa-launch` with `--harness gemini-cli`.
- **Timeouts** are in milliseconds: BeforeTool 10 000 (the adapter gives `/v1/decide` 2 s), SessionStart 15 000,
  the rest 5 000. The matcher `*` matches every tool.
- **Login.** `skills/tempa-login/SKILL.md` gives the agent `node ~/.gemini/extensions/tempa/bin/tempa-launch.mjs
  login` for the developer to run in a terminal. The extension ships no commands or agents of its own.
- **MCP** (TEMPA-155). The overlay's `gemini-extension.overlay.json` declares `tempa` as `node
  "${extensionPath}${/}bin${/}tempa-launch.mjs" mcp --harness gemini-cli` in `${workspacePath}`, so the proxy asks
  for Gemini's profile ([mcp-proxy.md](mcp-proxy.md#gemini-cli)).
- **Released since TEMPA-151**, after the hook adapter (TEMPA-152): `released: true` in `PLUGIN_SPECS`, so
  `release-cli.yml` commits it to `plugin-release-gemini-cli` (and `publish-plugin-repos.yml` to
  `Devleaps/tempa-gemini-cli`) and checks that the Node launcher answers
  `--version` with the bundled CLI, as the `plugins` CI job does on every pull request.

### Antigravity (TEMPA-177)

- **One plugin for the CLI, the App and the IDE.** Antigravity installs a plugin folder into
  `~/.gemini/config/plugins/<name>/`, which the `agy` CLI, the App and the standalone IDE all read
  (TEMPA-176). There is no marketplace file to read: `agy plugin install
  https://github.com/Devleaps/tempa-antigravity` (the plugin's own repository), or `agy plugin install <folder>`
  from a clone. `tempa setup` and `tempa doctor` look for
  `~/.gemini/config/plugins/tempa/plugin.json` (under `GEMINI_HOME` when it is set) and doctor starts the plugin's
  launcher. Install steps: [install.md](install.md#antigravity).
- **Not the Gemini extension.** `agy plugin import gemini` moves an extension's MCP servers and skills over but
  reads hooks only from a root `hooks.json` under Antigravity's own event names, so Tempa's Gemini extension would
  arrive without guardrails. The Antigravity plugin is its own overlay.
- **Manifest.** `plugin.json` is the core's manifest with the CLI's version, Antigravity's `$schema` and a
  `displayName`, checked against `plugins/schema/antigravity-plugin.schema.json` (written from Antigravity's own,
  which refuses unknown keys).
- **One hook command line for every host.** Antigravity runs a hook's `command` through `sh -c` (the CLI), through
  PowerShell or `cmd.exe` on Windows, or splits it on whitespace and `exec`s it without a shell (its ACP server),
  always in the plugin root. So every line is `node ./bin/tempa-launch.mjs hook --harness antigravity --event
  <Event>`: no quotes, no variables, no shell syntax, and the event by flag, since the payload does not name it.
  One group, `tempa`, hooks SessionStart (15 s), PreInvocation (5 s), PreToolUse (`*`, 10 s), PostToolUse (`*`,
  5 s), PostInvocation and Stop (5 s); timeouts are in seconds.
- **Fails closed by itself.** Antigravity's docs say a non-zero exit is logged and ignored (fail open). `agy -p`
  1.5.2 blocks instead (TEMPA-185: exit 1, exit 2, a timeout and invalid JSON each stopped the call; empty output
  is no opinion), but the model then reads only `JSON hook "..." failed: ... exit status 1`. So the Node launcher
  reads the hook's stdin, runs `tempa-launch`, and when that does not end with 0 answers in Antigravity's format
  with exit 0: PreToolUse `{"decision": "deny", "reason": "<the fix>"}`, PreInvocation `terminate` with an
  `errorMessage` for the developer, SessionStart a system message, `{}` after the fact. The fix names the
  Antigravity install command. Tested in sh and without a shell, and on the Windows CI job.
- **Checked on a real `agy` 1.5.2 (TEMPA-185).** `agy plugin validate --strict` passes the built plugin (one note:
  no `logo`). `agy plugin install <folder>` installs into `~/.gemini/config/plugins/tempa/` (the 1.0.1 front end
  installed into `~/.gemini/antigravity-cli/plugins/`, fixed in 1.0.2). Plugin hooks run with the plugin folder as
  working directory, `node` from the CLI's own `PATH`, `ANTIGRAVITY_CONVERSATION_ID` in their environment and no
  `PLUGIN_ROOT`; user-level hooks run in `~/.gemini/config` and workspace hooks (`.agents/hooks.json`) in the
  workspace's `.agents` folder. A plugin group and a user-level group both named `tempa` both run (doctor saw both
  fire; `/hooks` lists only one of them). Groups run one after another, in an order that was not the same in every
  run, and the first `deny` ends the event for the groups after it. The MCP server starts and gets the workspace
  from MCP roots. Plugin skills are offered as `tempa:<name>`, so a workspace skill of the same name does not
  replace them.
- **MCP.** `mcp_config.json` starts `node ${PLUGIN_ROOT}/bin/tempa-launch.mjs mcp --harness antigravity`
  (Antigravity names it `tempa_tempa`); the build checks that it names `--harness antigravity`. The proxy finds the
  repo from the client's MCP roots, else the workspace the hook saw last, and `mcp(tempa_tempa/*)` is allowed in the
  CLI settings (TEMPA-181, [mcp-proxy.md](mcp-proxy.md#antigravity)).
- **Login.** `skills/tempa-login/SKILL.md` gives the agent `node ~/.gemini/config/plugins/tempa/bin/tempa-launch.mjs
  login`. The plugin ships no commands (Antigravity plugins have none) and no agents.
- **The App, the IDE and editor extensions (TEMPA-184).** The hooks reference lists plugin hooks as "CLI only",
  while `~/.gemini/config/hooks.json` runs in every surface. So where the App or the IDE is installed,
  `tempa setup --yes` adds a `tempa` group to that file (`client/src/antigravity-surfaces.ts`): the installed
  plugin's own `hooks.json` lines, with `./bin/tempa-launch.mjs` replaced by the launcher's absolute path (in the
  OS's own form; relative to `~/.gemini/config` when the path would need quotes). Only that key is Tempa's; the
  developer's other groups and an `"enabled": false` they set stay. Tempa's hook claims each event once, so with
  both the plugin's and the user-level hooks there is one answer per event. Without `agy` (the App or the IDE
  alone), `tempa setup` clones the release branch into `~/.gemini/config/plugins/tempa`. `tempa doctor` names
  each surface, checks the group, and tells which of Tempa's hooks fired by their working directory (the plugin's
  folder or `~/.gemini/config`). The lines are tested in `sh -c`, split without a shell, and through `cmd.exe` and
  PowerShell on the Windows CI job (`client/test/antigravity-surfaces.test.ts`).
- **Released since TEMPA-178**, once the hook adapter made the harness supported (before, a planned harness failed
  closed and would have blocked every tool call): `released: true` in `PLUGIN_SPECS`, so `release-cli.yml` commits
  it to `plugin-release-antigravity` (and `publish-plugin-repos.yml` to `Devleaps/tempa-antigravity`) and checks
  that the Node launcher answers `--version`, as the `plugins` CI job
  does on every pull request.

### Open points for the per-harness plugin stories

- **Commands are Claude Code-only for now.** `/tempa:login` and `/tempa:install-cli` use
  `${CLAUDE_PLUGIN_ROOT}` and Claude Code's background Bash. Copilot gets the profile's commands as skills
  (TEMPA-162), and so does Codex (TEMPA-144), whose plugin has an onboarding skill for login (TEMPA-141).
- **Copilot** also runs the repo's `.claude/settings*.json` hooks; a Tempa hook there answers a Copilot run as
  Copilot, and once per event ([hooks.md](hooks.md#github-copilot), TEMPA-161).

## Adding a harness

1. Add the id to the `Harness` enum in `schema/event.json` and run `make schema`.
2. Add its `HarnessDescriptor` to `matrices.ts` and a `planned` entry to `HARNESSES`; regenerate the table above
   and `api/tempa_api/harnesses.json` (see [Coverage per harness](#coverage-per-harness)).
3. Add its overlay in `plugins/overlays/<id>/`, a schema per manifest in `plugins/schema/` and its entry in
   `PLUGIN_SPECS` (see [Plugin packaging](#plugin-packaging)); the build fails until all three agree with the
   capability matrix.
4. Implement `HarnessAdapter` (payload fixtures in `client/test/fixtures/<id>/`) and its `Renderer` (see
   [Writing a renderer](#writing-a-renderer-tempa-144-tempa-154-tempa-162-tempa-180)), register it, set `support` to
   `supported`.
5. Add a conformance kit for each payload form to `client/test/conformance-kits.ts` and pass the
   [conformance suite](#conformance-suite); the suite fails while a supported harness has no kit. Add a
   `--harness simulated-<id>` run to `e2e/run.py`.

## Conformance suite

Every supported adapter passes the same tests (TEMPA-137): `client/test/conformance.test.ts`, run with every
`pnpm test` in CI (the `js` and `client-node20` jobs), once per **kit**. A kit
(`client/test/conformance-kits.ts`) only speaks the harness's format: it writes a harness-neutral event as the
harness's hook payload (and the `--event` its plugin passes), reads the permission decision and the context back
from the hook output, names its tools from its tool table and lists the tool kinds it cannot express yet, each
with the story that will. Copilot has two kits, one per payload shape (camelCase and VS Code); Gemini CLI's kit
writes Gemini's event names and a `timestamp` per event, reads the top-level `decision`, and first records a
Gemini CLI version that asks (`prepare`, the `gemini --version` Tempa would have seen). Codex's and Claude
Code's kits set `allowIsNoDecision`: Codex takes `allow` only with `updatedInput`, and Tempa never allows for
Claude Code (TEMPA-213), so wherever the suite expects an allow it expects no decision from them (their own
approval settings then decide). Antigravity's kit (TEMPA-178) writes its
camelCase payload with the event as `--event` and `run_command`'s `CommandLine`, reads the top-level `decision` and
the injected system messages, and sets `unsupportedEvents` for the session end it has no hook for; since its
adapter has a `fail` answer, the fail-closed cases expect a deny with exit 0. Every expectation is harness-neutral
or derived from the harness's capability matrix:

| Area | What every adapter must do |
|------|----------------------------|
| Event mapping | Each lifecycle event (session start, prompt, tool pre and post, stop, session end) maps to its Tempa event with the harness id, session and cwd; one tool of every kind gets that `tool.kind`; MCP names parse into `tool.mcp`; the shell command lands in `tool.input.command` |
| Decisions | deny with the policy's reason and guidance; allow (no decision on Codex and Claude Code); guidance the model sees; ask where `ask` is `native`, otherwise a deny that says how to go on (`ask-as-deny`); no opinion on defer; a flagged result after the tool |
| End to end | The call reaches `/v1/decide` in Tempa's vocabulary and a deny blocks it; read-only tools are allowed locally; session start syncs and gives the profile summary |
| Offline | The cached profile's offline default (deny, ask) when `/v1/decide` does not answer; `allow_tools` with Claude Code's names; without a cache never an allow: shell on a login that never had a profile is denied, an edit asks every time (TEMPA-224) |
| Fail closed | Not JSON, a JSON array or a payload without a working directory: exit 2, nothing on stdout; or, for an adapter with a `fail` answer (Antigravity), exit 0 and a deny |
| Account policy | A disallowed account blocks every tool call, read-only ones too, and asks once when the policy says ask |

The end-to-end test drives the plugins too: `e2e/run.py --harness simulated` (Claude Code),
`--harness simulated-copilot` (Copilot's payloads through its plugin's hook lines), `--harness simulated-codex`
(payloads recorded from a real Codex through its plugin's hook command) and `--harness copilot` (the real Copilot
CLI, `copilot -p --output-format json`, with a scripted model; TEMPA-167), nightly (see [e2e.md](e2e.md)).
