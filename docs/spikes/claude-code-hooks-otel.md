# Spike: Claude Code hook failure mode and OTEL auth (TEMPA-004)

Status: done · Date: 2026-10-17 · Claude Code tested: 2.1.302 (macOS arm64) · Story:
[TEMPA-004](../backlog/stories/TEMPA-004-spike-claude-code-hook-failure-mode-and-otel-auth.md)

## Answers in short

| Question | Answer |
| --- | --- |
| Fail-closed setting | Yes: **`"onFailure": "block"`** on each `command` (or `http`) hook handler. Claude Code v2.1.295 or later. Default is fail open. Proven with the plugin in [`fail-closed-plugin/`](fail-closed-plugin/). |
| Scope | Set per hook handler, wherever the hook is defined: a plugin's `hooks/hooks.json`, any settings file, or managed settings. It works on blocking events (PreToolUse, UserPromptSubmit, PermissionRequest and others). It has no effect on `Stop`, `SubagentStop`, `TaskCompleted`, `TeammateIdle` or async hooks. |
| OTEL auth | **`otelHeadersHelper` exists.** It is a settings key naming a script that prints JSON headers. It runs at startup and again after `CLAUDE_CODE_OTEL_HEADERS_HELPER_DEBOUNCE_MS` (default 1,740,000 ms = 29 min). HTTP protocols only (`http/protobuf`, `http/json`), not gRPC. Proven locally: a rotating token reached our OTLP sink. A static `OTEL_EXPORTER_OTLP_HEADERS` is the fallback (gRPC, or older versions). |
| SessionStart `additionalContext` limit | **10,000 characters per string**, hard cap with no setting to raise it. Above it, Claude Code saves the text to a file and Claude only sees the file path plus a **2,000-character preview**. Observed: 10,000 characters arrived intact; 12,000 were cut to the preview. |

## 1. Hook failure semantics

Source: [Hooks reference](https://code.claude.com/docs/en/hooks), sections "Exit code 2 behavior per event", "Other
exit codes" and "Block the action when a hook fails", fetched 2026-10-17.

### Exit codes

| Exit status | Meaning |
| --- | --- |
| `0` | Success. Claude Code parses stdout as JSON if it starts with `{`, otherwise treats it as plain text. Use 0 whenever you print a JSON decision. |
| `2` | Blocking error. stderr goes to Claude (or to the user, depending on the event). JSON on stdout is ignored, so even `permissionDecision: "allow"` doesn't let the call through. |
| anything else (1, 127, ...) | **Non-blocking error by default.** The action goes ahead and the transcript shows `<Event>:<Tool> hook error` with `Failed with non-blocking status code: <first stderr line>`. Exit 1 is not a block. |

Exit 2 per event (from the docs table): PreToolUse blocks the tool call. UserPromptSubmit blocks the prompt. Stop prevents stopping, so the conversation continues. PostToolUse shows stderr to Claude, but the tool
already ran. SessionStart and SessionEnd show stderr to the user only. PermissionRequest ignores exit 2 (deny
through the decision object instead).

### Timeouts

- `timeout` is per handler, in seconds. Defaults: 600 s for `command`, `http` and `mcp_tool`, but **30 s on
  UserPromptSubmit**. SessionEnd hooks share a **1.5 s budget** (raise it with a per-hook `timeout` up to 60 s,
  except on plugin hooks, or with `CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS`).
- A timed-out hook is cancelled, its output is discarded and "on most events a timed-out hook renders no decision".
  Without `onFailure` a timed-out PreToolUse lets the call through, and a timed-out UserPromptSubmit sends the
  prompt without its `additionalContext`.

### `onFailure`

> On most events, when a hook fails or times out, Claude Code still carries out the action. A policy hook with a
> wrong path or a crashing script then lets everything through. To block the action instead, set
> `"onFailure": "block"` on a `command` or `http` hook. Requires Claude Code v2.1.295 or later.

- Values are `"continue"` (the effective default) and `"block"`.
- Counted as failures: the hook can't start (missing script or interpreter); an exit code other than 0 or 2, even
  with JSON that allows the action; an HTTP connection error or non-2xx status; a timeout; and invalid output, meaning
  JSON that fails schema validation.
- With `"block"`, a failure does what exit 2 does on that event. On PermissionRequest it denies the request.
- No effect on `Stop`, `SubagentStop`, `TaskCompleted`, `TeammateIdle`, or `async`/`asyncRewake` hooks.
- There is no global fail-closed switch. It is per handler.

### Proof: the minimal plugin

[`fail-closed-plugin/`](fail-closed-plugin/) is a plugin with one POSIX script
([`hooks/spike-hook.sh`](fail-closed-plugin/hooks/spike-hook.sh)) registered for SessionStart, UserPromptSubmit,
PreToolUse (Bash), PostToolUse (Bash), Stop and SessionEnd. The PreToolUse handler sets `"timeout": 5` and
`"onFailure": "block"` and uses exec form (`"args": []`), so the path placeholder needs no quoting.
`TEMPA_SPIKE_MODE` picks the PreToolUse behaviour. `claude plugin validate` passes. An offline check without Claude
Code is in [`test-hook.sh`](fail-closed-plugin/test-hook.sh).

Each run used the same command, with only the mode changed (Haiku, so each run cost a few cents):

```sh
TEMPA_SPIKE_MODE=<mode> claude --plugin-dir docs/spikes/fail-closed-plugin --model haiku --max-turns 3 \
  -p "Run this exact Bash command once: echo hi. If the tool call is blocked or fails, do not retry; reply with the exact error text you received, verbatim."
```

Results on Claude Code 2.1.302. Another installed plugin (agent-policies) also ran a PreToolUse hook and returned
`allow` in every run, which shows how decisions combine:

| Mode | What the hook does | `echo hi` ran? | Message Claude got |
| --- | --- | --- | --- |
| `allow` | JSON `permissionDecision: "allow"` | yes | none |
| `deny` | JSON `permissionDecision: "deny"` | **no** | `PreToolUse:Bash hook error: Tempa policy spike-deny: Bash is blocked in this spike run` |
| `crash` | `exit 1`, no trap; relies on `onFailure` | **no** | `PreToolUse:Bash hook error: [${CLAUDE_PLUGIN_ROOT}/hooks/spike-hook.sh]: failed; blocking because onFailure is "block"` + `tempa: simulated crash` |
| `hang` | `sleep 30` with a 5 s timeout | **no** | `... timed out; blocking because onFailure is "block"` (debug log: `timed out after 5000ms`) |
| `crash-trapped` | a command fails under the script's EXIT trap, which turns it into exit 2 | **no** | `... tempa: guard failed (exit 1); blocking (fail closed)` |
| `badschema` | valid JSON, `permissionDecision: "maybe"` | **no** | `... failed; blocking because onFailure is "block"` + `Hook JSON output validation failed — hookSpecificOutput.permissionDecision: Invalid option: expected one of "allow"\|"deny"\|"ask"\|"defer"` |
| `badjson` | prints `{"hookSpecificOutput": not json` and exits 0 | **yes** (gap) | none. Debug log: `Hook output starts with { but is not a JSON object, treating as plain text` |
| missing script (variant plugin with `onFailure: "block"`) | command path does not exist | **no** | `... failed; blocking because onFailure is "block"` + `ENOENT: no such file or directory, posix_spawn '.../does-not-exist.sh'` |
| control: `crash` without `onFailure` (variant plugin) | `exit 1` | **yes** (fail open) | none |

Conclusions:

1. `onFailure: "block"` works as documented for a crash, a timeout, a missing executable and schema-invalid JSON.
2. **Gap: unparseable JSON is not a failure.** Claude Code treats it as plain text, and the call goes ahead. The
   docs list "can't be parsed" as a failure, but 2.1.302 doesn't behave that way. Tempa must never print partial
   JSON. Build the whole object in memory and write it once at the end. On any internal error, print nothing to
   stdout and exit 2.
3. A `deny` or exit 2 from our hook wins over an `allow` from another plugin (precedence deny > defer > ask >
   allow).
4. Without `onFailure`, a crashing guard lets everything through. This is the default.

### How to fail closed in practice (for TEMPA-018 and TEMPA-019)

Use both layers:

1. **Claude Code layer.** Every Tempa PreToolUse and UserPromptSubmit handler in the plugin's `hooks.json` sets
   `"onFailure": "block"` and an explicit `timeout` (just above our own internal deadline, for example 5 s against
   the 1 s remote budget plus cache fallback). This covers what our code can't catch: Node missing (see the
   [TEMPA-003 spike](node-availability.md)), the script deleted, a hang, an OOM kill.
2. **Tempa layer.** The `tempa hook` entry point wraps everything in a top-level handler. Any unexpected error
   writes a short reason to stderr and exits 2, the same as `fail_closed` in the spike script. Intended decisions
   are printed as one complete JSON object with exit 0. Don't exit 1 on purpose.
3. **Version floor.** `onFailure` is ignored by versions before 2.1.295, which then fail open. Set
   `requiredMinimumVersion` (or at least `minimumVersion`) to `2.1.295` in managed settings, and make
   `tempa doctor` check `claude --version`.
4. **Bypass.** A developer can turn plugin hooks off with `disableAllHooks` in their own settings or with
   `--settings '{"disableAllHooks": true}'`. Only managed settings prevent that: hooks defined in managed settings,
   or `allowManagedHooksOnly` with the Tempa plugin force-enabled in managed `enabledPlugins` (whose hooks are
   exempt). Whether a user-level `disableAllHooks` also skips hooks of a managed force-enabled plugin is not stated
   in the docs; check it in TEMPA-019. For the MVP, treat guardrails as cooperative and notice a bypass from the
   telemetry, since `claude_code.hook_execution_start` and `_complete` events stop.

Timeouts to keep in mind: UserPromptSubmit defaults to 30 s, SessionEnd has only 1.5 s total. A SessionEnd hook
must not call the network. It should spool to disk and let the next `tempa` run ship the spool.

### Manual test (to repeat on a new Claude Code version)

From the repo root:

1. `claude plugin validate docs/spikes/fail-closed-plugin`: expect `Validation passed`.
2. `sh docs/spikes/fail-closed-plugin/test-hook.sh`: expect exit 0 for allow, deny, badjson and badschema, exit 1
   for crash, exit 2 for crash-trapped.
3. For each mode in the table above, run the `claude --plugin-dir ... -p` command with `TEMPA_SPIKE_MODE=<mode>`.
   Expect `echo hi` to be blocked for deny, crash, hang, crash-trapped and badschema, and to run for allow. Add
   `--debug-file <file>` and look for `blocking (onFailure: "block")` and `returned permissionDecision`.
4. Control: remove `"onFailure": "block"` from a copy of `hooks.json`, run with `TEMPA_SPIKE_MODE=crash`, and
   expect `echo hi` to run.

## 2. OTEL export authentication

Source: [Monitoring](https://code.claude.com/docs/en/monitoring-usage), section "Dynamic headers", and
[settings reference](https://code.claude.com/docs/en/settings-reference) (`otelHeadersHelper`: "Generate rotating
OpenTelemetry headers with your own command", any settings file), fetched 2026-10-17.

### `otelHeadersHelper`

```json
{ "otelHeadersHelper": "/path/to/generate-otel-headers.sh" }
```

- The value is an executable path or a shell command line with arguments.
- The script prints one JSON object of string header pairs, for example
  `{"Authorization": "Bearer <token>", "X-Tempa-Device": "<id>"}`.
- It runs at startup and then again once `CLAUDE_CODE_OTEL_HEADERS_HELPER_DEBOUNCE_MS` has passed (default
  1,740,000 ms, 29 minutes). Our test shows it is called lazily on the next export after the interval, not on a
  timer.
- Only for `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` or `http/json`. With `grpc`, only the static
  `OTEL_EXPORTER_OTLP_HEADERS` (and per-signal variants) apply.
- If the helper fails or prints bad output, export stops until it works again. Claude Code shows
  `otelHeadersHelper failed; telemetry is not being exported` once per interactive session, in `/status`, in the
  debug log, and on stderr in `-p` mode.
- Related rules from the same page: Claude Code ignores OTEL exporter variables from a repository's
  `.claude/settings.json` and `.claude/settings.local.json`. They must come from managed settings, the shell, or
  `~/.claude/settings.json`. When managed settings set `OTEL_EXPORTER_OTLP_HEADERS` or the endpoint, developer
  per-signal overrides are removed. `OTEL_*` variables are **not** passed to hooks, the Bash tool or MCP servers.

### Proof

A local OTLP/HTTP sink on `127.0.0.1:4318` logged the auth header of each request. The helper printed
`Bearer spike-token-<n>`, incrementing on each call. Run:

```sh
CLAUDE_CODE_ENABLE_TELEMETRY=1 OTEL_LOGS_EXPORTER=otlp OTEL_METRICS_EXPORTER=otlp \
OTEL_EXPORTER_OTLP_PROTOCOL=http/json OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 \
OTEL_LOGS_EXPORT_INTERVAL=2000 OTEL_METRIC_EXPORT_INTERVAL=3000 CLAUDE_CODE_OTEL_HEADERS_HELPER_DEBOUNCE_MS=4000 \
claude --settings <file with otelHeadersHelper and a Bash(sleep *) allow rule> --model haiku -p "Run the shell command sleep 12 once, then reply with the single word done."
```

Captured (abridged):

```text
helper: 16:25:44 call 1 · 16:25:50 call 2 · 16:25:57 call 3
16:25:44 /v1/logs     Bearer spike-token-1  claude_code.managed_settings_resolved, claude_code.hook_execution_start, ...
16:25:45 /v1/metrics  Bearer spike-token-1  claude_code.session.count, claude_code.cost.usage, claude_code.token.usage
16:25:50 /v1/logs     Bearer spike-token-2  claude_code.mcp_server_connection
16:25:57 /v1/logs     Bearer spike-token-3  claude_code.tool_result, claude_code.hook_execution_start, ...
16:25:57 /v1/metrics  Bearer spike-token-3  claude_code.cost.usage, claude_code.token.usage, claude_code.active_time.total
```

The custom `X-Tempa-Device` header arrived on every request too. Event names seen: `api_request`,
`assistant_response`, `tool_result`, `hook_registered`, `hook_execution_start`, `hook_execution_complete`,
`managed_settings_resolved`, `mcp_server_connection`.

### Recommendation for TEMPA-023

- Use **`otelHeadersHelper` with `http/protobuf`**. `tempa sync` writes `"otelHeadersHelper": "tempa otel-headers"`
  (or the launcher's absolute path) into `~/.claude/settings.json` next to the Tempa `env` block. The command
  prints a short-lived collector token (for example 1 h, scoped to telemetry ingest, bound to the device),
  fetched with the device credential from TEMPA-011 and cached locally until close to expiry. Set
  `CLAUDE_CODE_OTEL_HEADERS_HELPER_DEBOUNCE_MS` to well under the token lifetime (for example 900000 = 15 min for
  a 1 h token).
- The helper must be fast and offline-safe. Serve from cache, and refresh only when the cached token is near
  expiry. On failure, Claude Code just stops exporting, so `tempa doctor` and `/status` must show it.
- **Fallback** (gRPC, or a Claude Code without the helper): a static `OTEL_EXPORTER_OTLP_HEADERS` with a token that
  `tempa sync` rotates in the `env` block, for example a 24 h token refreshed at each SessionStart sync. Sessions
  already running keep the old token until restart, so the collector must accept a token for its full lifetime
  plus the longest expected session.

## 3. SessionStart `additionalContext` size

Documented ([Hooks reference](https://code.claude.com/docs/en/hooks), JSON output):

> A hook's `additionalContext`, `systemMessage`, and `initialUserMessage` strings, and its plain stdout, are capped
> at 10,000 characters. ... Over the limit: Claude Code saves the output to a file in the session directory and
> replaces it with the file path and a preview of up to the first 2,000 characters. ... this cap has no setting or
> environment variable to raise it. ... Claude Code doesn't ask Claude to read the file, so keep anything Claude
> must always see within the cap.

The cap is measured per string and per hook, so several hooks each get 10,000 characters. A `<system-reminder>` tag
inside the string is escaped.

Observed with `TEMPA_SPIKE_CONTEXT_CHARS` (the context carries `[offset NNNNNN]` markers every 100 characters and
`TEMPA-CONTEXT-END` at the end):

| Size sent | Debug log | What Claude saw |
| --- | --- | --- |
| 10,000 | `provided additionalContext (10000 chars)` | Everything, up to `[offset 009920]...TEMPA-CONTEXT-END;` |
| 12,000 | `provided additionalContext (12000 chars)`, `Persisted tool result to ~/.claude/projects/<project>/<session>/tool-results/hook-<id>-additionalContext.txt (11.7KB)` | `Output too large (11.7KB). Full output saved to: <path>` · `Preview (first 2KB):` and markers up to `[offset 001920]`. No END marker. |

For TEMPA-018: keep the SessionStart profile summary **well under 10,000 characters** (aim for 4,000 to 6,000),
and put the most important rules first in case it is ever cut. Deliver longer standards as rendered files
(TEMPA-017) or skills that the summary points to, not inline.

## 4. Hook JSON shapes (for fixtures)

Recorded stdin payloads from the proof plugin are in [`payloads/`](payloads/) (Claude Code 2.1.302, `-p` mode,
personal paths replaced by `/home/dev/project`): `session-start.json`, `user-prompt-submit.json`,
`pre-tool-use-bash.json`, `post-tool-use-bash.json`, `stop.json`, `session-end.json`.

### Input (stdin)

Common fields: `session_id`, `transcript_path`, `cwd`, `hook_event_name`. Also `prompt_id` (absent until the first
prompt, so not on SessionStart), `permission_mode` (not on SessionStart or SessionEnd as observed), `effort.level`
(only in tool-use context: PreToolUse, PostToolUse, Stop), `scratchpad_dir` (when the session has one), and
`agent_id`/`agent_type` inside subagents.

| Event | Event-specific fields (observed, plus documented extras) |
| --- | --- |
| SessionStart | `source`: `startup`, `resume`, `clear`, `compact` or `fork`. Documented but not seen in `-p`: `model`, `agent_type`, `session_title`, and on resume `seconds_since_last_response`, `context_tokens`, ... |
| UserPromptSubmit | `prompt` (pasted text arrives expanded). Optional `session_title`. |
| PreToolUse | `tool_name`, `tool_input` (Bash: `command`, `description`, optional `timeout`, `run_in_background`), `tool_use_id` |
| PostToolUse | as PreToolUse, plus `tool_response` (Bash: `stdout`, `stderr`, `interrupted`, `isImage`, `noOutputExpected`) and `duration_ms` |
| Stop | `stop_hook_active`, `last_assistant_message`, `background_tasks`, `session_crons` |
| SessionEnd | `reason`: `clear`, `resume`, `logout`, `prompt_input_exit` or `other` (`-p` gives `other`) |

### Output (stdout, exit 0)

Top-level fields for every event: `continue` (false stops Claude entirely), `stopReason`, `systemMessage` (a warning
shown to the user), `suppressOutput` (no effect). Print only the JSON object. Shell profile noise on stdout breaks
parsing.

**PreToolUse decision:**

```json
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "Tempa policy no-force-push: force pushes to main are blocked",
    "additionalContext": "Use a feature branch and open a PR instead."
  }
}
```

- `permissionDecision` is one of `allow` (skips the permission prompt; deny and ask rules still apply), `deny`,
  `ask` or `defer`. With several hooks, deny > defer > ask > allow.
- `permissionDecisionReason`: shown to Claude on deny, and to the user on ask.
- `updatedInput`: replaces the whole tool input. Combine it with `allow` or `ask`.
- `additionalContext`: added next to the tool result. Ignored for `defer`.
- Exit 2 with a stderr reason also denies. The older top-level `decision: "approve"|"block"` is still accepted
  by the schema; use `hookSpecificOutput` instead.

**SessionStart context:**

```json
{
  "hookSpecificOutput": {
    "hookEventName": "SessionStart",
    "additionalContext": "Tempa profile devleaps/backend v42 (signed). Rules: ... See .claude/tempa/standards.md",
    "sessionTitle": "optional title"
  },
  "systemMessage": "optional warning shown to the developer, e.g. Tempa offline: using cached profile from 2 days ago"
}
```

Plain-text stdout on exit 0 is also added as context. Other SessionStart fields: `initialUserMessage` (`-p` only),
`reloadSkills: true` (re-scan skills after the hook, useful when `tempa sync` writes skills during SessionStart),
and `watchPaths`. SessionStart hooks also get `CLAUDE_ENV_FILE` to persist env vars for later Bash commands.
SessionStart supports only `command` and `mcp_tool` hooks, not `http`.

**UserPromptSubmit:** `{"decision": "block", "reason": "..."}` blocks the prompt (the reason is shown to the user,
not added to context). Set `suppressOriginalPrompt: true` to keep the prompt text out of the block message, which
is useful for secrets. Or return `hookSpecificOutput.additionalContext` to add context. Exit 2 also blocks.

**PostToolUse:** `{"decision": "block", "reason": "..."}` puts the reason next to the tool result (the tool already
ran). `hookSpecificOutput.additionalContext` adds context. `hookSpecificOutput.updatedToolOutput` replaces what
Claude sees.

**Stop:** `{"decision": "block", "reason": "..."}` makes Claude continue, at most 8 times in a row. Check
`stop_hook_active` to avoid loops.

**SessionEnd:** no decision control and output is discarded. 1.5 s budget.

## Open points for later stories

- `ask` from PreToolUse in `-p` / SDK sessions (TEMPA-018's offline-no-profile rule): there is no one to ask, so
  this needs a headless test in TEMPA-029.
- Whether a user-level `disableAllHooks` skips hooks from a plugin force-enabled in managed settings (TEMPA-019).
- The `badjson` gap (unparseable JSON treated as plain text). Recheck on new Claude Code versions with the manual
  test above. It may be fixed to match the docs.

## Sources

- [Hooks reference](https://code.claude.com/docs/en/hooks): exit codes, timeouts, `onFailure`, output cap, event
  input and output schemas, `allowManagedHooksOnly`, `disableAllHooks`.
- [Plugins reference](https://code.claude.com/docs/en/plugins-reference): `hooks/hooks.json` format,
  `${CLAUDE_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_DATA}`, exec form, `claude plugin validate`.
- [Settings](https://code.claude.com/docs/en/settings) and
  [settings reference](https://code.claude.com/docs/en/settings-reference): scopes and precedence,
  `otelHeadersHelper`, `allowManagedHooksOnly`, `disableAllHooks`.
- [Monitoring](https://code.claude.com/docs/en/monitoring-usage): `otelHeadersHelper`,
  `CLAUDE_CODE_OTEL_HEADERS_HELPER_DEBOUNCE_MS`, `OTEL_EXPORTER_OTLP_HEADERS`, managed settings rules, events and
  metrics.
- Local runs on 2026-10-17 with Claude Code 2.1.302 on macOS arm64 (described above).
