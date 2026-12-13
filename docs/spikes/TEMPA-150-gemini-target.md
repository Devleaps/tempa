# Spike TEMPA-150: Gemini CLI, Antigravity CLI or both

Read on 2026-11-04 from Google's docs (geminicli.com, antigravity.google) and the Gemini CLI source
(github.com/google-gemini/gemini-cli, `main` and the `v0.36.0` tag; the latest stable release is v0.66.0 of
2026-10-27). Every claim below names its source; what only a real install can confirm is marked **unverified** and
collected in [TEMPA-158](../backlog/stories/TEMPA-158-gemini-conformance-e2e.md).

## Recommendation

**Target Gemini CLI first, with one adapter. Leave the Antigravity CLI to a follow-up epic.**

1. **Gemini CLI is the product our buyers keep.** Its README says it is "maintained for enterprise Gemini Code
   Assist workflows on Google Cloud": organisations with Code Assist Standard or Enterprise licences, Code Assist
   for GitHub, and paid API or Vertex keys. Free and Google AI Pro or Ultra users moved to the Antigravity CLI on
   2026-06-18. Tempa sells to companies, which are the first group.
2. **Every surface Tempa needs is documented and readable in Apache-2.0 source**: extensions installed from git,
   hooks (`BeforeTool`, `AfterTool`, `SessionStart`, `BeforeAgent`, `AfterAgent`, `SessionEnd`), the Policy
   Engine with `ask_user`, OTLP telemetry, system settings and admin policies. The epic's stories can be built
   and tested from the source as Codex's were.
3. **The Antigravity CLI is closed source and differently shaped.** Its plugins have their own manifest
   (`plugin.json` with `additionalProperties: false`, `mcp_config.json`, `rules/`), hook events (`PreToolUse`,
   `PostToolUse`, `PreInvocation`, `PostInvocation`, `Stop`) and outputs (`injectSteps`, `decision: "ask"` or
   `"force_ask"`). Its hook stdin payload, telemetry and managed settings are not documented. One adapter for
   both would be two adapters behind one name. It is enterprise-available through Gemini Enterprise
   subscriptions (Google Cloud blog, 2026-08), so it is worth an epic of its own once its docs cover hook
   payloads and admin controls.

So TEMPA-151 to TEMPA-158 stay scoped to Gemini CLI, with the corrections below.

## What changes against the epic's research (2026-10-31)

| Epic said | Source says | Effect on the stories |
|-----------|-------------|-----------------------|
| Hooks have no `ask` | Since v0.36.0 a BeforeTool hook's `decision: "ask"` forces Gemini's confirmation dialog, also over a policy `allow` (`scheduler/hook-utils.ts`, `scheduler.ts`: `hookDecision === 'ask'` → `ASK_USER` with `forcedDecision: 'ask_user'`; PR #21146, 2026-03-21). The hooks reference still lists only allow and deny | TEMPA-152 keeps `ask-as-deny` as the user asked: it holds on every version and headless, where a forced ask has no one to answer (**unverified**: whether `gemini -p` then denies, or waits). TEMPA-158 verifies the hook ask interactively and headless; if it holds, `ask` can become native for Gemini CLI ≥ 0.36.0 |
| Hooks fail open | Mostly. A timeout, a hook that cannot be spawned, exit 0 with nothing on stdout, and exit 1 let the tool run. Exit 2, or any other non-zero exit, **with text on stdout or stderr** becomes `decision: "deny"` with that text (`hookRunner.ts`: `convertPlainTextToHookOutput`; the stderr is read when stdout is empty). Exit 0 with text that is not JSON is an allow | Tempa's own errors (exit 2 with a reason on stderr) block. `failMode` stays `open` (a timeout or a crashed Node that exits 1 lets the call run), and the decide budget is kept well inside the hook timeout, with shell calls decided locally (TEMPA-123b) |
| Extension hooks have the lowest precedence | Confirmed: runtime, project, user, system, extensions (`ConfigSource`). Hooks of every source run, in parallel by default, and their outputs are merged: any deny wins, then ask (`hookAggregator.ts`) | Two Tempa hooks for one event (the extension's and a lock-down's system hooks, TEMPA-157) both run: the adapter claims each event once, as Codex's does |
| Extension policies ignore `allow` | Confirmed (extensions reference): tier 2, `allow` and `yolo` ignored | Extension policies can carry deny and `ask_user` only |
| Workspace policies in `.gemini/policies` | Disabled in the source (`disableWorkspacePolicies = true` in `packages/cli/src/config/policy.ts`; issue #18186 open). User policies (`~/.gemini/policies/*.toml`, tier 4) and admin policies (tier 5) work | TEMPA-153 renders its `ask_user` rules at the user level, not into the repo |
| — | Hook environment: `GEMINI_PROJECT_DIR`, `GEMINI_CWD`, `GEMINI_SESSION_ID`, `GEMINI_PLANS_DIR`, `CLAUDE_PROJECT_DIR` (for compatibility) on top of a sanitised environment; `$GEMINI_PROJECT_DIR` and friends are also expanded in the command line (`hookRunner.ts`) | The adapter reads the payload's `cwd`; nothing else needed |
| — | Commands run through `bash -c` on macOS and Linux and through PowerShell on Windows (`getShellConfiguration`; PowerShell gets `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` appended). A hook has one `command` for every OS | TEMPA-151 needs one command line both shells run: `node "${extensionPath}${/}bin${/}tempa-launch.mjs" hook --harness gemini-cli`, a small Node launcher that hands over to `tempa-launch` or `tempa-launch.cmd` |
| — | Only project hooks are fingerprinted and need a trusted folder (`trustedHooks.ts`, `hookRunner.ts`); extension hooks run once the extension is installed and enabled | No trust step for the developer, unlike Codex (TEMPA-145) |
| — | `admin.mcp.config` is an allowlist applied to extension servers too (`applyAdminAllowlist` in `extension-manager.ts`); `admin.mcp.enabled: false` drops them | TEMPA-155 and TEMPA-157 use both |
| Telemetry: `logPrompts` defaults to true | Confirmed, plus every event carries `user.email` when signed in (telemetry docs) | TEMPA-156 sets `logPrompts` off and relies on the collector's pseudonymisation of `user.email` |

## The surface, per story

### Hooks (TEMPA-152)

- **Events** (`hooks/types.ts`): `BeforeTool`, `AfterTool`, `BeforeAgent`, `AfterAgent`, `SessionStart`,
  `SessionEnd`, plus `BeforeModel`, `AfterModel`, `BeforeToolSelection`, `Notification`, `PreCompress`, which Tempa
  does not need. Tempa maps `BeforeTool` → `tool.pre`, `AfterTool` → `tool.post`, `BeforeAgent` →
  `prompt.submit`, `AfterAgent` → `turn.stop`, `SessionStart` and `SessionEnd` as named.
- **Payload**: `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `timestamp` (ISO 8601) on every event;
  `tool_name`, `tool_input`, `mcp_context` (`server_name`, `tool_name`, the server's command or URL) and
  `original_request_name` on tool events; `tool_response` (`llmContent`, `returnDisplay`, `error`) after the
  tool; `prompt` on `BeforeAgent`; `source` (`startup`, `resume`, `clear`) at session start; `reason` at the end.
  Claude Code's shape, so the shared handler takes it after renaming the event.
- **Output**: `decision` (`allow`, `deny`, `block` as an alias, `ask`), `reason` (the tool error the model sees on
  a deny), `systemMessage`, `continue`, `hookSpecificOutput`. BeforeTool's `hookSpecificOutput.tool_input`
  rewrites the arguments; its `additionalContext` is not read (only SessionStart, BeforeAgent and AfterTool read
  it), so guidance for an allowed call reaches the model only after the call. A hook `allow` is no objection:
  Gemini's own policy still decides whether to ask.
- **Tool names** (`tools/definitions/base-declarations.ts`): `run_shell_command` (`command`), `read_file`,
  `read_many_files`, `write_file`, `replace`, `glob`, `grep_search` (legacy `search_file_content`),
  `list_directory`, `web_fetch` (a `prompt` with the URLs), `google_web_search`, `write_todos`, `invoke_agent`,
  `activate_skill`, `ask_user`, `enter_plan_mode`, `exit_plan_mode`, `update_topic`, `complete_task`,
  `get_internal_docs`, `read_mcp_resource`, `list_mcp_resources`. MCP tools are `mcp_<server>_<tool>`, split at the
  first `_` after `mcp_` (`parseMcpToolName`), so a server name with `_` is ambiguous; Tempa's server is `tempa`.
- **Version**: not in the payload; `gemini --version`.

### Extension (TEMPA-151)

- `gemini-extension.json` (`name`, `version`, `description`, `mcpServers`, `contextFileName`, `excludeTools`,
  `settings`, `themes`, `plan`, `migratedTo`), `hooks/hooks.json` (`{"hooks": {"<Event>": [{"matcher",
  "hooks": [{"type": "command", "command", "timeout"}]}]}}`, timeout in milliseconds, default 60 000),
  `commands/*.toml`, `skills/<name>/SKILL.md`, `agents/*.md`, `policies/*.toml`. `${extensionPath}`,
  `${workspacePath}` and `${/}` are substituted in the manifest and the hooks file.
- `gemini extensions install <git url> --ref <branch|tag|commit> [--auto-update] [--consent]`; installs a copy in
  `~/.gemini/extensions/<name>/`; `gemini extensions update`. Hooks load only while `hooksConfig.enabled` is true
  (the default).
- Extensions do not inherit the developer's environment: their processes get `HOME`, `PATH`, `TMPDIR` and the
  declared `settings`.

### Render (TEMPA-154)

- Context: `GEMINI.md` in the workspace directories and their parents, `~/.gemini/GEMINI.md`, and just in time for
  directories a tool touches; `context.fileName` (a string or a list) changes the names.
- Skills: `.gemini/skills/` or `.agents/skills/` in the workspace (the latter wins), `~/.gemini/skills/`.
  `.agents/skills/` is also where Codex's render writes, so a machine with both sees each Tempa skill once
  (same name, the higher-precedence copy wins).
- Commands: `.gemini/commands/<name>.toml` with `prompt` (required) and `description`; `{{args}}` takes the
  arguments, otherwise they are appended.
- Subagents: `.gemini/agents/*.md` with frontmatter `name` (lowercase letters, numbers, `-`, `_`), `description`,
  `tools`, `model`, `temperature`, `max_turns`, `timeout_mins`; enabled by default.

### Ask (TEMPA-153)

- Policy Engine TOML: `[[rule]]` with `toolName`, `mcpName`, `argsPattern`, `commandPrefix`, `commandRegex`,
  `decision` (`allow`, `deny`, `ask_user`), `priority` (0-999 within the tier), `modes`, `interactive`,
  `denyMessage`. `ask_user` is a deny when not interactive. Tiers: default 1, extension 2, workspace 3 (off),
  user 4, admin 5.
- The hook runs **before** the policy check (`scheduler.ts`), so a hook deny wins over a policy ask. Where a
  rendered `ask_user` rule covers a call, the hook must give no decision for Gemini to ask.

### Telemetry (TEMPA-156)

- `telemetry.enabled`, `target`, `otlpEndpoint`, `otlpProtocol` (`grpc` by default, or `http`), `logPrompts`
  (default true), `outfile`, `useCollector`; each also as `GEMINI_TELEMETRY_*`, and headers through
  `GEMINI_TELEMETRY_OTLP_HEADERS` (falls back to `OTEL_EXPORTER_OTLP_HEADERS`).
- Events: `gemini_cli.config`, `gemini_cli.user_prompt`, `gemini_cli.tool_call` (`function_name`, `decision`:
  `accept`, `reject`, `auto_accept`, `modify`; `success`, `duration_ms`), `gemini_cli.api_response`
  (`input_token_count`, `output_token_count`, `cached_content_token_count`, `thoughts_token_count`,
  `tool_token_count`, `total_token_count`, `model`). Common attributes: `session.id`, `installation.id`,
  `active_approval_mode`, `user.email`. No cost.

### Lock-down (TEMPA-157)

- System settings override every other file: `/etc/gemini-cli/settings.json`, `C:\ProgramData\gemini-cli\settings.json`,
  `/Library/Application Support/GeminiCli/settings.json`, or the file `GEMINI_CLI_SYSTEM_SETTINGS_PATH` names.
  Keys: `admin.secureModeEnabled`, `admin.extensions.enabled`, `admin.mcp.enabled`, `admin.mcp.config` (allowlist),
  `admin.mcp.requiredConfig`, `admin.skills.enabled`, `security.disableYoloMode`, `security.allowedExtensions`,
  `security.blockGitExtensions`, `hooks`, `telemetry`.
- Admin policies: `/etc/gemini-cli/policies`, `/Library/Application Support/GeminiCli/policies`,
  `C:\ProgramData\gemini-cli\policies`; ignored unless owned by root (or an admin) and not writable by others.
- **The bypass:** anyone can start Gemini with `GEMINI_CLI_SYSTEM_SETTINGS_PATH` pointing at a file of their own,
  so the system settings are a strong default, not a boundary. The matrix keeps `lock-down-advisory`.

### Headless (TEMPA-158)

- `gemini -p "<prompt>" --output-format json`; `--approval-mode` (`default`, `auto_edit`, `yolo`, `plan`).

## Antigravity CLI, for the follow-up epic

- `agy`; plugins in `~/.gemini/config/plugins/<name>` (the build-plugins page) or `~/.gemini/antigravity-cli/plugins/`
  (another docs page): the docs disagree. `agy plugin install <dir|github url>`, `agy plugin validate --strict`.
- A repository may ship `.antigravity-plugin/plugin.json` next to other vendors' manifests; it wins over a root
  `plugin.json`, which our repository's root does not have.
- `agy plugin import gemini` converts Gemini CLI extensions (commands become skills, MCP servers move to
  `mcp_config.json`). Whether hooks survive the import is not documented.
- PreToolUse hooks can `deny`, `ask` or `force_ask`, and fail open (non-zero exits are logged and ignored). The
  stdin payload, the MCP tool names (`<plugin>_<server>` namespacing for servers), telemetry and admin controls are
  not documented.

## Sources

- Gemini CLI README: https://github.com/google-gemini/gemini-cli (status, licence, Antigravity notice)
- Hooks reference: https://geminicli.com/docs/hooks/reference/ and https://geminicli.com/docs/hooks/
- Extensions reference: https://geminicli.com/docs/extensions/reference/
- Policy Engine: https://geminicli.com/docs/reference/policy-engine/
- Configuration: https://geminicli.com/docs/reference/configuration/
- Telemetry: https://geminicli.com/docs/cli/telemetry/
- Skills, commands, subagents, GEMINI.md: https://geminicli.com/docs/cli/skills/,
  https://geminicli.com/docs/cli/custom-commands/, https://geminicli.com/docs/core/subagents/,
  https://geminicli.com/docs/cli/gemini-md/
- Source (main, 2026-11-04): `packages/core/src/hooks/{types,hookRunner,hookAggregator,trustedHooks}.ts`,
  `packages/core/src/scheduler/{hook-utils,scheduler,confirmation}.ts`, `packages/cli/src/config/policy.ts`,
  `packages/cli/src/config/extension-manager.ts`, `packages/core/src/tools/definitions/base-declarations.ts`,
  `packages/core/src/utils/shell-utils.ts`; `hook-utils.ts` at `v0.36.0`; issue #18186
- Antigravity: https://antigravity.google/docs/build-plugins/, https://antigravity.google/docs/cli/gcli-migration/,
  https://cloud.google.com/blog/products/ai-machine-learning/expanding-google-antigravity-for-enterprise-customers
