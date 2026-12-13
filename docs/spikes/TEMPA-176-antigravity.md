# Spike TEMPA-176: Antigravity CLI and IDE plugin surface

Read on 2026-11-05 from Google's Antigravity docs (antigravity.google/docs), the Antigravity CLI repository
(github.com/google-antigravity/antigravity-cli: README, `CHANGELOG.md` up to 1.5.1, and its issue tracker), the
Gemini Code Assist deprecation notice and the Gemini Enterprise codelab. The CLI is closed source: the repository
holds the README, the changelog, examples and issues, not the code. Nothing was installed. Every claim names its
source (links at the end); what only a real install can confirm is marked **unverified** and collected in
[TEMPA-185](../backlog/stories/TEMPA-185-antigravity-conformance-e2e.md). Issue numbers (#n) are issues in
`google-antigravity/antigravity-cli`, written by users; they report observed behaviour, not Google's contract, and
are marked as such.

Why now: on 2026-11-05 the user could not sign in to Gemini CLI with an individual Google account ("This client is
no longer supported for Gemini Code Assist for individuals... migrate to the Antigravity suite"). Google stopped
serving Gemini CLI and the Code Assist IDE extensions for Code Assist for individuals, Google AI Pro and Ultra on
2026-06-18, and removed "Login with Google" for them; the migration path is Antigravity
([gca-deprecation]). The real Gemini CLI test (TEMPA-158) is parked, and Tempa gets an Antigravity plugin (E17).

## Recommendation

**One harness, `antigravity`, with one adapter and one plugin for the CLI, the App and the IDE. A separate overlay,
not the Gemini extension through `agy plugin import gemini`.**

1. **One adapter.** The CLI and the App run the same agent engine and share settings ([cli-readme]: "Shared Core
   Agent Engine", "Shared Settings"). Every surface reads the same `~/.gemini/config/` folder for hooks, plugins,
   skills, rules and MCP ([discovery], [hooks], [plugins]), with the same hooks contract (camelCase JSON on stdin,
   `decision` on stdout, [hooks]). Where the hosts differ it is behaviour (headless `allow`, #1053, #1329; how a
   command is spawned, #1152), not the payload shape, so the adapter needs one parser and a few host notes.
2. **One plugin for every surface, with a user-level fallback for hooks.** A plugin folder in
   `~/.gemini/config/plugins/<name>/` is loaded by the CLI, the App and the standalone IDE ([plugins]). The hooks
   reference lists plugin hooks under "Plugin (CLI only)" ([hooks]); the plugins page does not limit them
   ([plugins]). So TEMPA-184 checks plugin hooks in the App and the IDE and, where they do not run, `tempa setup`
   writes a `tempa` hook group into `~/.gemini/config/hooks.json`, with the adapter answering each event once (the
   Gemini adapter's claim, TEMPA-152).
3. **Not the Gemini extension through import.** `agy plugin import gemini` turns extension commands into skills and
   moves MCP servers into `mcp_config.json` ([migration], [plugins]), but plugin hooks are read only from a
   `hooks.json` at the plugin root, under Antigravity's own event names (`agy plugin validate` warns that
   `hooks/hooks.json` "isn't read", [cli-changelog] 1.4.3). Tempa's Gemini extension keeps its hooks in
   `hooks/hooks.json` with `BeforeTool` and friends, so an imported Tempa would carry the MCP server and skills but
   **no guardrails**. The import also writes files its own loader rejects (#1358, 1.4.9). The install docs must tell
   Gemini users not to import Tempa's extension and to install the Antigravity plugin instead.
4. **Tempa fails closed by itself.** The plugin docs say "any non-zero exit code is logged as a hook execution
   error and ignored (failing open)" ([build-plugins]); users report the opposite for a missing or malformed
   decision (safe-chains, agy 1.1.2; #1053 comment on 1.2.13: a hook that crashes with exit 1 and no output
   blocks) and for the ACP server (#1152). Either way, an explicit `{"decision":"deny","reason":...}` with exit 0
   is unambiguous, so the launcher answers that way when Tempa cannot start, instead of Gemini's exit 2.
5. **Gemini CLI stays** for Code Assist Standard and Enterprise and paid API or Vertex keys (E15, unchanged).
   Antigravity is what individual Google accounts and Gemini Enterprise seats use.

**Update 2026-11-06 (TEMPA-185, `agy -p` 1.5.2):** a failing PreToolUse hook blocks the call (not fail open); MCP
tools are called through `call_mcp_tool` (`ServerName`, `ToolName`, `Arguments`); the model got `read_file`,
`write_file` and `edit_file` rather than the docs' file tools; plugin hooks run in the plugin folder with the CLI's
`PATH` and no `PLUGIN_ROOT`; a private repository's GitHub subpath clones with git's credentials; git-excluded
`.agents/` files are read. The App, the IDE and Windows are still open
([TEMPA-208](../backlog/stories/TEMPA-208-antigravity-real-harness-follow-ups.md)).

Unverified until a real install (TEMPA-185), most importantly: how MCP tools are named in a hook payload; the
working directory and `PATH` of a plugin hook; whether plugin hooks run in the App, the standalone IDE and the IDE
extensions; the fail mode on the current version; hooks with an API key or ADC in headless runs; whether a private
GitHub repository installs; whether git-excluded `.agents/` files are read.

## Status, licensing and who can use it

| | Antigravity CLI (`agy`) | Antigravity App and IDE |
|---|---|---|
| What | Terminal agent, closed source; native binary ([cli-readme], [quickstart]) | The App ("Antigravity 2.0", desktop agent manager), the standalone Antigravity IDE (an editor), and Antigravity extensions for VS Code, Visual Studio, JetBrains, Zed, Xcode and Eclipse ([quickstart]) |
| Version on 2026-11-05 | 1.5.1, the newest `CHANGELOG.md` entry ([cli-changelog]); the docs changelog shows 1.4.12 ([app-changelog]) | App 2.29.0 of 2026-11-03, IDE 2.6.0 ([app-changelog]) |
| Individuals | A personal Google account on the Free, Pro or Ultra plan (`oauth-personal`), browser OAuth, token in the OS keyring ([install], [quickstart]) | Same ([quickstart]) |
| Companies | Gemini Enterprise: a Standard or Plus seat, "no separate per-user Antigravity license", or pay-as-you-go through a Google Cloud project with invoiced billing and `roles/discoveryengine.agentspaceUser` ([enterprise]); added to Gemini Enterprise in August 2026 ([ge-blog]). Sign-in: "Business account" then "Continue with Google Cloud", Workforce Identity Federation, or ADC (`gcloud auth application-default login` plus `AGY_ADC_AUTH=true`) ([install], [enterprise]) | Enterprise sign-in for the App, the CLI and the IDE extensions; **the standalone IDE "is not supported for enterprise deployments"** ([enterprise]) |
| Other auth | A Gemini API key: `"modelProvider": "gemini"` in `~/.gemini/antigravity-cli/settings.json` plus `GEMINI_API_KEY`; the variable alone "has no effect" ([install]) | Not documented for the App |
| Code Assist | Not a path to Antigravity; the legacy Code Assist IDE extensions are separate ([enterprise]) | – |
| Workspace accounts without Gemini Enterprise | Not documented (**unverified**) | Not documented |
| Paid plan needed? | No: every plan includes the CLI and all features; Free has "a meaningful quota refreshed weekly", Pro and Ultra a five-hourly quota and can buy AI credits ([plans]) | No ([plans]) |
| Terms | Google Terms of Service for individuals, Google Cloud terms under Gemini Enterprise ([plans]); by default Google collects interaction data, opt-out in settings ([cli-readme]); always off for business accounts ([settings], [cli-changelog] 1.4.1) | Same |

## Install

| OS | CLI ([quickstart], [cli-readme]) | App ([quickstart]) |
|----|-----|-----|
| macOS | `curl -fsSL https://antigravity.google/cli/install.sh \| bash` → `~/.local/bin/agy` | `.dmg` for Apple Silicon or Intel from antigravity.google/download, drag to Applications; macOS 12 or later |
| Linux | Same script → `~/.local/bin/agy` | `Antigravity.tar.gz` (x64, ARM64), `tar -xzf` and run `./Antigravity`; glibc 2.28 or later |
| Windows | PowerShell: `irm https://antigravity.google/cli/install.ps1 \| iex` → `C:\Users\<username>\AppData\Local\agy\bin`; CMD: `curl -fsSL https://antigravity.google/cli/install.cmd -o install.cmd && install.cmd && del install.cmd` | `Antigravity-x64.exe` or `Antigravity-arm64.exe`; Windows 10 64-bit or 11 |

- Check with `agy --version` ([quickstart]); update with `agy update` (maintainers in #49, #222), and a background
  auto-updater exists ([cli-changelog] 1.1.x).
- IDE extensions come from each editor's marketplace (VS Code 1.90+, JetBrains 2026.2.1+, Visual Studio 17.8+,
  Zed 0.140+, Xcode 27 beta 6+, Eclipse 2026-06+) ([quickstart]). `agy acp` runs the CLI as an Agent Client
  Protocol server over stdio "so editors can use it as their agent" ([cli-changelog] 1.5.0); which extensions run
  on it is **unverified**.
- **On this Mac:** the CLI script above (no Node, no Homebrew package documented) and the Apple Silicon `.dmg`. A
  personal Google account on the free plan is enough to sign in and run hooks interactively (`oauth-personal`,
  [install], [plans]); its weekly quota limits how much a test can do.

## Plugins

- **Manifest** `plugin.json` at the plugin root, or `.antigravity-plugin/plugin.json`, which wins over a root
  `plugin.json` in a repository that ships several vendors' manifests ([build-plugins]). Schema
  `https://antigravity.google/schemas/v1/plugin.json`: `name` required (`^[a-zA-Z0-9_-]+$`; the docs ask for
  kebab-case), `displayName`, `description`, `version`, `disabled`, `logo` (a relative image path),
  `suggestedPrompts` (at most 3), `skills` (extra folders), `author` (string or `{name, email, url}`),
  `homepage`, `repository`, `license`, `keywords`, `extensions` (objects by namespace), `$schema`.
  `additionalProperties: false`: an unknown key is ignored and reported by `agy plugin validate`; "a recognized key
  with the wrong type prevents the plugin from loading" ([plugin-schema]). Tempa's core `plugin.json` uses only
  allowed keys.
- **Layout** ([build-plugins], [cli-changelog] 1.4.3): `mcp_config.json`, `hooks.json` (root only),
  `skills/<name>/SKILL.md`, `agents/<name>.md`, `rules/AGENTS.md` or `rules/<name>.md`, `scripts/`, `assets/`,
  `README.md`. **No `commands/` and no workflows**: the validator warns that plugins do not load them, and the
  importers convert commands into skills ([cli-changelog] 1.4.3, #1358).
- **Variables:** `${PLUGIN_ROOT}` and `${PLUGIN_DATA}` are expanded in MCP `args`, `cwd` and `env`, and set in the
  environment of every plugin MCP server ([build-plugins]); Gemini's `${extensionPath}` resolves in imported
  plugins ([cli-changelog] 1.0.x). Hook commands run with `cwd` set to the plugin root and should use relative
  paths "rather than `${PLUGIN_ROOT}`" ([build-plugins]); whether `PLUGIN_ROOT` is also in a hook's environment is
  not documented (**unverified**).
- **Install** ([plugins], [build-plugins]): `agy plugin install <name>@antigravity-plugins-official`,
  `agy plugin install https://github.com/<owner>/<repo>`, `agy plugin install <local folder>`; GitHub subpaths
  "with branch resolution" and git submodules are supported ([cli-changelog] 1.0.x), so
  `agy plugin install https://github.com/Devleaps/tempa/tree/plugin-release-antigravity` should take a release
  branch (**unverified**, and so is a private repository: no credentials are documented). In the App:
  Customizations > Marketplace, or a folder copied into `~/.gemini/config/plugins/` (global) or
  `.agents/plugins/` (workspace). Installs land in `~/.gemini/config/plugins/<name>/`, read-only, replaced on
  update. `agy plugin enable|disable|uninstall|list [--json]|validate [--strict]`.
- **Updates:** marketplace plugins update automatically ([cli-changelog] 1.4.5, 1.5.0), and "plugins installed in
  the Antigravity App are automatically updated and shown in the Antigravity CLI's Installed tab" ([plugins]). An
  update path for a GitHub install is not documented; reinstalling replaces the folder exactly ([cli-changelog]
  1.1.28) (**unverified** whether a GitHub install auto-updates).
- **Import:** `agy plugin import [gemini|claude|<dir>]` reads `~/.gemini/extensions/` or `~/.claude/plugins/`
  ([plugins]). See the recommendation for why Tempa does not use it.
- **One plugin for CLI and IDE:** the plugin folder is shared ([plugins]); the App shows and updates plugins and
  the CLI lists them. The plugin's hooks are the open question (recommendation 2).

## Hooks

- **Files** ([hooks], [settings]): workspace `.agents/hooks.json`, user `~/.gemini/config/hooks.json`, and a
  plugin's root `hooks.json` ("CLI only" per [hooks]). Hooks in `~/.gemini/antigravity-cli/settings.json` are not
  loaded. The App, the IDE and the CLI (`/hooks`) can switch hooks on and off. Users report that workspace hooks
  were not discovered on 1.2.4 (#1036) and that interactive sessions ask for workspace trust before loading them,
  while `-p` loads them without trust (#1400, 1.4.12). One report needed `enableJsonHooks: true` in the CLI
  settings (#222, 1.0.16 to 1.3.4) (**unverified** on the current version).
- **Shape:** each top-level key is a named group (`"tempa": {...}`, optional `"enabled"`). `PreToolUse` and
  `PostToolUse` take `[{"matcher": "<regex>", "hooks": [{"type": "command", "command", "timeout"}]}]`;
  `SessionStart`, `PreInvocation`, `PostInvocation` and `Stop` take the handler objects directly, without a
  matcher. Matchers are regular expressions; `""` and `"*"` match every tool. `timeout` is in **seconds**, default
  30 ([hooks]). A Claude Code-style top-level `"hooks"` key loads as one group named `hooks` ([cli-changelog]
  1.4.3).
- **Events:** `SessionStart`, `PreToolUse`, `PostToolUse`, `PreInvocation` (before a model call), `PostInvocation`,
  `Stop` ([hooks]). There is no `SessionEnd`. **The payload carries no event name**, so a command per event that
  names it is needed (#1329, the SigNoz guide).
- **Stdin** (camelCase protojson, [hooks], safe-chains): on every event `conversationId`, `workspacePaths`,
  `transcriptPath`, `artifactDirectoryPath`, `modelName`, `lastUserInput` (added in 1.4.7, [cli-changelog]);
  `toolCall` (`name`, `args`) and `stepIdx` on tool events, plus `error` after the tool (not the tool's output);
  `invocationNum`, `initialNumSteps` on invocation events; `executionNum`, `terminationReason`, `error`,
  `fullyIdle` on `Stop`. `run_command`'s args are `CommandLine`, `Cwd`, `WaitMsBeforeAsync`, optional
  `RunPersistent`, `RequestedTerminalID`, and in practice `BypassSandbox` and `toolSummary` (#1304, 1.4.4). No
  `cwd` field: the workspace is `workspacePaths[0]`. No token counts (#49).
- **Output** ([hooks]):
  - PreToolUse `decision`: `allow` (no objection: hands on to the next hook or the default policy), `auto_approve`
    (approve where the policy would prompt), `deny` (hard block, the `reason` reaches the model), `ask` (prompt,
    "respects Always Allow"), `force_ask` (always prompt, ignoring cached grants), `deny_unless_prior_grant`;
    `overwrite` (a shallow merge into `toolCall.args`); `permissionOverrides` (`"command(npm test)"`).
  - PreInvocation and PostInvocation: `injectSteps` (`systemMessage`, `userMessage`, `ephemeralMessage`,
    `errorMessage`) and `terminationBehavior` (`terminate`; `force_continue` after the call). Since 1.4.11 a
    PreInvocation `terminate` stops the turn before the model is called, and an `errorMessage.userMessage` is shown
    to the developer without reaching the model and makes `-p` exit non-zero ([cli-changelog]). This is Tempa's
    prompt-secret check.
  - SessionStart: `injectSteps`. PostToolUse: `{}`. Stop: `decision: "continue"` with a `reason` ([hooks]; the
    plugin page says `"block"`, [build-plugins]).
  - Several hooks on one event: the most restrictive wins, `deny` > `force_ask` > `allow`/`ask` (#1329, App
    2.26.0).
- **Host differences reported by users** (**unverified** on the current version): in `agy -p` an `allow`,
  `ask` or `force_ask` never grants a call the settings do not allow, so it is auto-denied; `deny` and `overwrite`
  work (#1053, 1.2.7 to 1.4.7). In the App `allow` is honoured (#1329). PreToolUse `block` was ignored for
  `invoke_subagent` (#640, 1.0.x). Hooks did not run with ADC on 1.4.4 (#1310; the changelog fixes hooks with ADC
  in 1.4.7) or with `GEMINI_API_KEY` in `-p` on 1.1.22 (#893).
- **Failure:** non-zero exits are logged and ignored, "failing open" ([build-plugins]). A failing hook is reported
  as an error and the conversation continues (App 2.12.0, [app-changelog]). A failing PostToolUse no longer marks
  the tool as failed ([cli-changelog] 1.4.3). Against that: "Antigravity FAILS CLOSED on a missing/malformed
  decision" (safe-chains, agy 1.1.2), a crashing hook blocked in `-p` on 1.2.13 (#1053), and the ACP server rejects
  every tool call when a PreToolUse hook cannot be spawned (#1152). Tempa answers a JSON deny itself
  (recommendation 4).
- **Shell:** the bundled hooks doc says commands run "via `sh -c` on Unix", as the TUI does; the ACP server splits
  the command with `shlex` and `exec`s it, so shell syntax fails there (#1152, `agy_acp_server` 1.3.0). On Windows
  users saw `cmd.exe` (#49) and whitespace splitting that kept quotes in arguments (#222, 1.1.8, fixed by 1.3.4
  for "an absolute interpreter path, no shell wrapper"). The CLI's own shell resolution defaults to PowerShell on
  Windows ([cli-changelog] 1.0.9). So Tempa's hook command is an interpreter and arguments with no shell syntax and no
  quotes: `node ./bin/tempa-launch.mjs hook --harness antigravity --event PreToolUse`, relative to the plugin root.
- **Environment and working directory:** not documented for hooks. User hooks ran with the working directory
  `~/.gemini/config/` on the CLI (#1005); plugin hooks are documented to run in the plugin root
  ([build-plugins]) (**unverified**, as is `node` on the hook's `PATH`).

## Tools and MCP

| Kind | Names ([hooks], [subagents]) |
|------|-------|
| shell | `run_command` (`CommandLine`) |
| read | `view_file` |
| write | `write_to_file` |
| edit | `replace_file_content`, `multi_replace_file_content` |
| search | `list_dir`, `find_by_name`, `grep_search` |
| fetch | `search_web`, `read_url_content` |
| agent | `invoke_subagent`, `define_subagent`, `send_message`, `manage_subagents` |
| other | `manage_task`, `schedule`, `list_permissions`, `ask_permission`, `ask_question`, `generate_image`, `browser_*` |

- The argument keys of the file tools are not documented (**unverified**; `run_command` uses PascalCase).
- **MCP:** a plugin's servers are renamed `<plugin>_<server>`, so Tempa's is `tempa_tempa` ([build-plugins],
  [cli-changelog] 1.2.2). Permission rules write MCP tools as `mcp(server/tool)` ([mcp], [permissions]). **How an
  MCP tool is named in `toolCall.name` is not documented** (**unverified**; the matcher examples only show built-in
  names).
- `mcp_config.json`: `mcpServers` with `command`, `args`, `env`, `cwd` (stdio) or `serverUrl` (Streamable HTTP;
  `url` also works, `httpUrl` and SSE do not), `headers`, `oauth`, `disabled`, `disabledTools`, `enabledTools`,
  `timeoutSeconds` ([mcp], [migration]). Global `~/.gemini/config/mcp_config.json`, workspace
  `.agents/mcp_config.json`, plugin root. MCP tools ask by default ([mcp]). No workspace variable such as Gemini's
  `${workspacePath}` is documented, so the MCP proxy has to find the repo another way (**unverified**).

## What Tempa renders

All from [discovery], [rules], [skills], [subagents] unless noted. Workspace folders are searched from the
workspace up to the repository root, one level deep per customization folder.

- **Standards:** `.agents/rules/<name>.md` (legacy `.agent/rules/`) with YAML frontmatter, which every rule needs or
  it is "silently discarded": `trigger` (`always_on`, `model_decision`, `glob`, `manual`), `description`, `globs`
  (a comma-separated string). `AGENTS.md` and `GEMINI.md` at each level (and in `.agents/`) are always on without
  frontmatter. Limits: 24,000 bytes per file; global and `always_on` rules share a 20,000-token budget, the rest
  become pointers the agent reads on demand. The CLI has no `@` rule mentions. **Antigravity also reads the
  `AGENTS.md` Codex renders and the `GEMINI.md` Gemini renders**, so a repo rendered for those harnesses would show
  the standards twice (TEMPA-180).
- **Skills:** `.agents/skills/<name>/SKILL.md` (`name` optional, defaults to the folder; `description` required);
  global `~/.gemini/config/skills/`; the CLI also reads `~/.gemini/antigravity-cli/skills/` and `~/.gemini/skills/`,
  which override everything. The CLI offers each skill as `/<name>` ([skills]). **Codex renders the same folder**
  (`.agents/skills/tempa-<name>/`), and Gemini reads it too.
- **Commands:** none. Workflows (IDE) "will stop working on October 19, 2026" ([workflows]); plugins have no
  commands. Commands are rendered as skills (`commands-as-skills`), which the CLI offers as slash commands.
- **Agents:** `.agents/agents/<name>.md` or `.agents/agents/<name>/agent.md`; frontmatter `name`, `description`,
  `tools` (an unknown tool name "may cause the subagent process to hang"), `mainAgent`, `subagent`, `model`
  (`inherit`, `flash`, `pro`), `commandExecutionPolicy`, `mcpServers`, `skills`, `plugins` ([subagents]).
- **Git-excluded files:** not documented; the IDE's strict mode "respects `.gitignore`" ([settings]), so
  `.git/info/exclude` may hide Tempa's files there (**unverified**). Interactive sessions apply a workspace's
  customizations only once it is trusted (`trustedWorkspaces`, [settings], #1400).

## Permissions and ask

- **Rules** ([permissions], [settings]): `permissions.allow`, `.ask`, `.deny` of `action(target)` strings,
  deny > ask > allow; actions `read_file`, `write_file`, `read_url`, `execute_url`, `command` (word-by-word prefix,
  or `regex:`), `unsandboxed` (business accounts), `mcp`. Shell syntax such as `$(...)` turns off prefix matching.
  The CLI keeps them in `~/.gemini/antigravity-cli/settings.json`; project and shared scopes exist but their files
  are not documented.
- **Modes:** CLI `--mode` `default`, `accept-edits`, `auto` (needs the sandbox; not for business accounts), `plan`;
  `toolPermission` `request-review` (default), `proceed-in-sandbox`, `strict`, `always-proceed`
  (`--dangerously-skip-permissions`). App presets Request Review, Default, Auto, Turbo ([permissions]).
- **Ask in Tempa:** the hook can ask natively (`ask`, `force_ask`) wherever someone can answer. Headless runs cannot
  prompt and deny without Tempa's reason (#1053), so there an ask becomes a deny with instructions, as on Gemini
  (TEMPA-153).

## Telemetry

- **No OTLP export.** The docs name no telemetry keys ([settings]); the request for Gemini CLI-compatible OTLP is
  open (#366, 2026-06-11), and setting the standard `OTEL_*` variables exports nothing (#366). "Enable Telemetry"
  sends interaction data to Google, is saved with the account, and is always off for business accounts
  ([settings], [cli-changelog] 1.4.1). Gemini Enterprise logs "customer telemetry and model interactions" to the
  licence's Google Cloud project ([enterprise]).
- So Tempa's view comes from its own hook: sessions (`SessionStart`), turns (`PreInvocation`, `Stop`), tool calls
  and its own decisions (`PreToolUse`, `PostToolUse`), the model (`modelName`). No tokens or cost in hooks (#49);
  `-p --output-format json` reports usage with `cache_read_tokens` ([cli-changelog] 1.1.x), useful in CI only.

## Lock-down

- **No local managed settings file is documented** for any surface ([settings]: system, managed and admin paths
  are absent). Everything Tempa could place lives in the developer's home (`~/.gemini/config/hooks.json`,
  `~/.gemini/antigravity-cli/settings.json`), which the developer can edit; hooks can be switched off in each UI
  ([hooks]); `GEMINI_HOME` moves the whole config folder (#1152), and on Windows `USERPROFILE` does (#1261).
- **Gemini Enterprise admin controls** (Google Cloud console, Gemini Enterprise > Settings > AI developer tools):
  turn the tools on per region, an MCP allowlist ("Allowed server configuration": JSON entries with `id` and `url`;
  an unlisted local server shows "Unauthorized / Blocked by Admin Policy") ([codelab]), VPC Service Controls and
  Private Service Connect ([enterprise]); the CLI applies them ([cli-changelog] 1.1.10, 1.1.11). Whether the
  allowlist can admit a stdio server such as Tempa's is not documented (**unverified**). Third parties report that
  admin URL allowlists are not honoured yet (beri.net, unconfirmed).
- So the matrix entry is `lock-down-advisory`, as for Gemini CLI.

## Headless (CI)

- `agy -p "<prompt>"` (also `--print`, `--prompt`) with `--output-format text|json|stream-json`,
  `--input-format stream-json`, `--json-schema`, `--print-timeout` (default `0s`, wait until the turn completes),
  `--mode`, `--sandbox`, `--dangerously-skip-permissions`, `--model`, `--agent`, `--add-dir` ([cli-ref]). Exit
  code 3 with an `AGY_ERROR` line on a failed or cut-off turn; the JSON result carries `finished_reason`
  ([cli-changelog] 1.4.11, 1.5.0). `-p "/hooks"` lists the active hooks without a model call ([cli-changelog]
  1.1.x).
- **Auth in CI:** a Gemini API key (`modelProvider: "gemini"` plus `GEMINI_API_KEY`) or ADC with `AGY_ADC_AUTH`
  ([install]). Hooks did not run with either on some versions (#893, #1310): TEMPA-185 checks the current one. A
  personal OAuth login lives in the OS keyring and cannot run in CI. A headless run denies every call that needs a
  permission prompt (#1053), so a CI test grants the commands it expects in its own settings or runs with
  `--dangerously-skip-permissions`, under which a hook `deny` still blocks (#1053).

## Proposed capability row

| Capability | `antigravity` | How |
|---|---|---|
| `standards` | native | `.agents/rules/tempa-<name>.md` (`always_on`, or `glob` from `paths`), git-excluded |
| `skills` | native | `.agents/skills/tempa-<name>/`, shared with Codex's render |
| `commands` | degraded: `commands-as-skills` | No commands in plugins; skills become `/<name>` in the CLI |
| `subagents` | native | `.agents/agents/tempa-<name>.md` |
| `deny` | native | PreToolUse `deny` |
| `ask` | native | PreToolUse `force_ask`; deny with instructions headless |
| `mcp_proxy` | native | Plugin `mcp_config.json` (`tempa_tempa`) |
| `telemetry` | degraded: a new `telemetry-from-hook` rule | No export; sessions, turns, decisions and the model from Tempa's hook, no tokens or cost |
| `lock_down` | degraded: `lock-down-advisory` | User-level files only; Gemini Enterprise MCP allowlist |
| hook failure | fails open (docs) | Tempa's launcher answers a JSON deny when Tempa cannot start |

## Stories

TEMPA-177 to TEMPA-185 in [EPIC-E17](../backlog/EPIC-E17.md): the plugin and its release, the hook adapter, ask,
rendering, MCP, telemetry, the lock-down pack, App and IDE coverage (with Windows), and the conformance and
real-harness test that collects every **unverified** item above.

## Sources

Docs read 2026-11-05.

- [quickstart]: Antigravity quickstart (install, requirements, auth types)
- [install]: Antigravity install and auth, CLI tab
- [plans]: Antigravity plans
- [enterprise]: Antigravity enterprise overview
- [plugins], [build-plugins], [plugin-schema]: plugins guide, building plugins, the `plugin.json` schema
- [hooks]: hooks reference (CLI, App and IDE tabs)
- [mcp], [rules], [skills], [subagents], [discovery], [workflows]: customization docs
- [permissions], [settings]: agent permissions; settings (App, IDE, CLI tabs)
- [cli-ref]: CLI reference
- [migration]: migrating from Gemini CLI
- [app-changelog]: Antigravity changelog (App 2.x, IDE, CLI)
- [cli-readme], [cli-changelog]: the Antigravity CLI repository's README and `CHANGELOG.md` (1.0.0 to 1.5.1)
- [gca-deprecation]: Gemini Code Assist consumer accounts deprecation
- [ge-blog]: Google Cloud blog, Antigravity in Gemini Enterprise (August 2026)
- [codelab]: Google Workspace MCP servers with Antigravity in Gemini Enterprise
- Issues in google-antigravity/antigravity-cli (user reports, `https://github.com/google-antigravity/antigravity-cli/issues/<n>`):
  #49, #222, #366, #640, #893, #1005, #1036, #1053, #1152, #1261, #1304, #1310, #1329, #1358, #1400
- Third party, unconfirmed: safe-chains' Antigravity target
  (https://docs.rs/crate/safe-chains/latest/source/src/targets/agy.rs, tested on agy 1.1.2), the SigNoz guide
  (https://signoz.io/docs/antigravity-cli-monitoring/), beri.net on admin URL allowlists

[quickstart]: https://antigravity.google/docs/getting-started/
[install]: https://antigravity.google/docs/install?tab=cli
[plans]: https://antigravity.google/docs/plans
[enterprise]: https://antigravity.google/docs/enterprise
[plugins]: https://antigravity.google/docs/plugins
[build-plugins]: https://antigravity.google/docs/build-plugins/
[plugin-schema]: https://antigravity.google/schemas/v1/plugin.json
[hooks]: https://antigravity.google/docs/hooks
[mcp]: https://antigravity.google/docs/mcp/
[rules]: https://antigravity.google/docs/rules
[skills]: https://antigravity.google/docs/skills
[subagents]: https://antigravity.google/docs/subagents
[discovery]: https://antigravity.google/docs/customization-discovery/
[workflows]: https://antigravity.google/docs/ide/workflows/
[permissions]: https://antigravity.google/docs/permissions/
[settings]: https://antigravity.google/docs/settings?tab=cli
[cli-ref]: https://antigravity.google/docs/cli/reference/
[migration]: https://antigravity.google/docs/cli/gcli-migration/
[app-changelog]: https://antigravity.google/docs/changelog
[cli-readme]: https://github.com/google-antigravity/antigravity-cli
[cli-changelog]: https://github.com/google-antigravity/antigravity-cli/blob/main/CHANGELOG.md
[gca-deprecation]: https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals
[ge-blog]: https://cloud.google.com/blog/products/ai-machine-learning/expanding-google-antigravity-for-enterprise-customers
[codelab]: https://codelabs.developers.google.com/google-workspace-mcp-antigravity-ge
