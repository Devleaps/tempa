# Telemetry pipeline

How harness and Tempa telemetry gets from a developer's laptop into ClickHouse, and what happens to personal
data on the way. Technical spec §6.1 and §6.4, functional spec §8. Story: TEMPA-022.

## Flow

```
Claude Code (native OTLP)  ─┐
GitHub Copilot (spans)     ─┼─ OTLP/HTTP + Bearer <telemetry token> ─▶ tempa-api  POST /v1/otlp/v1/{logs,metrics,traces}
tempa CLI (Tempa events)   ─┘                                            │  verify token, strip client tempa.*,
                                                                         │  drop unlisted and content, pseudonymise, stamp tempa.*
                                                                         ▼
                                                    OTEL Collector (internal, ClusterIP)  :4318
                                                         │  bearertokenauth (tempa-api only), filter unstamped,
                                                         │  content backstop, batching
                                                         ▼
                         ClickHouse: otel_logs, otel_metrics_*, otel_traces  +  Tempa views (deploy/clickhouse)
                                     (tempa-clickhouse in each cluster, a container in compose)
```

- Clients get the endpoint from discovery: `otel_endpoint` in `/.well-known/tempa.json`, which is
  `TEMPA_OTEL_ENDPOINT` (for example `https://tempa.example.com/v1/otlp`). The OTLP SDKs append `/v1/logs`,
  `/v1/metrics` and `/v1/traces`.
- Only OTLP/HTTP is accepted, `application/x-protobuf` (preferred) or `application/json`, optionally
  `Content-Encoding: gzip`, at most 8 MiB decompressed. gRPC is not offered; Claude Code's dynamic headers
  only work over HTTP anyway.
- The collector is never exposed to clients. tempa-api forwards binary protobuf to `TEMPA_OTEL_COLLECTOR_URL`
  with `Authorization: Bearer $TEMPA_OTEL_COLLECTOR_TOKEN`.

### Why the API authenticates and not the collector

The collector cannot look up which tenant, node and team a device belongs to. Its authenticators either check
a static token (`bearertokenauth`) or validate an OIDC JWT, but the `oidc` extension only exposes the subject
and a groups claim to processors, not arbitrary claims, and attributes taken from request headers are
whatever the client sends. Putting the authenticating hop in tempa-api keeps every rule that protects people
(who is this, what may be stored, which salt) in tested Python next to the tenant settings, and leaves the
collector a plain, stock pipeline. The collector still guards the contract: only tempa-api has its token, it
drops anything tempa-api did not stamp, and it deletes content keys again unless `tempa.content` is `true`.

## Auth: the telemetry token

tempa-api issues a short-lived HS256 JWT per device, signed with `TEMPA_TELEMETRY_TOKEN_SECRET`. Ingest only
verifies it; there is no database lookup per export, so a revoked device keeps sending until its current
token expires (at most the TTL).

The CLI gets tokens from `POST /v1/telemetry/token` (TEMPA-031) with its device token and body
`{"repo": "<git remote or null>", "harness": "claude-code"}`. The claims come from the device and its
effective profile for that repo (node, node path, nearest team, profile version, `prompts` = the profile's
`log_prompts`, `tool_details` = its `log_tool_details`, `content` = either), retention as
[Retention](#retention) says (the tenant's setting, else `retention_days` in `tenant.yaml`, else the default,
capped by the plan). The answer:

```json
{ "token": "eyJ…", "expires_at": "2026-10-17T13:00:00+00:00", "otel_endpoint": "https://tempa.example.com/v1/otlp",
  "headers": { "Authorization": "Bearer eyJ…" }, "telemetry": { "enabled": true, "log_prompts": false, "log_tool_details": false } }
```

`headers` is exactly what Claude Code's `otelHeadersHelper` must print. A revoked device gets 401, an Entra
(non-device) token 400, and 503 until `TEMPA_TELEMETRY_TOKEN_SECRET` is set.

| Claim             | Type        | Meaning                                                                       |
| ----------------- | ----------- | ----------------------------------------------------------------------------- |
| `iss`             | string      | `TEMPA_PUBLIC_URL` without trailing slash                                     |
| `aud`             | string      | always `tempa-otlp`                                                           |
| `sub`             | string      | device id; becomes `tempa.device`                                             |
| `iat`, `exp`      | NumericDate | lifetime 1 hour by default (`TEMPA_TELEMETRY_TOKEN_TTL_SECONDS`), max 24 hours |
| `tenant`          | string      | tenant id                                                                     |
| `user`            | string      | Tempa user id; only its pseudonym is stored (`tempa.user`)                    |
| `node`            | string      | key of the node the profile resolved to, for example `team-platform`          |
| `node_path`       | string?     | dotted node keys from the tenant down, for subtree filters in the KPI API     |
| `team`            | string?     | key of the nearest team node at or above `node`                               |
| `profile_version` | string?     | version of the profile the device runs                                        |
| `prompts`         | bool        | the repo's profile turns on `log_prompts` (default `false`)                   |
| `tool_details`    | bool        | the repo's profile turns on `log_tool_details` (default `false`)              |
| `content`         | bool        | `prompts` or `tool_details`; only for `tempa.content` and the collector's backstop |
| `retention`       | object      | `{"events_days": 90, "aggregates_days": 396}`, capped by the plan             |
| `ingest_per_minute` | int?      | the tenant's ingest quota override (`limits.ingest_per_minute`), see [Ingest quota](#ingest-quota) |

Rules ingest enforces: signature, `aud`, `iss`, `exp` (60 s leeway), `iat`, `sub`, the required claims above,
and a lifetime of at most 24 hours. A failure answers `401` with `WWW-Authenticate: Bearer`, which OTLP
exporters do not retry. Because the token is stateless, revoking a device takes effect when its current token
expires (at most the TTL).

### What the client does (TEMPA-023)

Claude Code, through the Tempa-owned `env` block in `~/.claude/settings.json`:

```json
{
  "env": {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_METRICS_EXPORTER": "otlp",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
    "OTEL_EXPORTER_OTLP_ENDPOINT": "<discovery otel_endpoint>",
    "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "delta",
    "OTEL_RESOURCE_ATTRIBUTES": "tempa.device=<device id>"
  },
  "otelHeadersHelper": "tempa otel-headers"
}
```

- `tempa otel-headers` prints `{"Authorization": "Bearer <telemetry token>"}`, fetching a fresh token when the
  cached one has less than ~30 minutes left. Claude Code calls it every
  `CLAUDE_CODE_OTEL_HEADERS_HELPER_DEBOUNCE_MS` (default 29 minutes), so a 1 hour token never expires in use.
- Tempa never sets `OTEL_LOG_USER_PROMPTS`, `OTEL_LOG_TOOL_DETAILS`, `OTEL_LOG_TOOL_CONTENT`,
  `OTEL_LOG_ASSISTANT_RESPONSES` or `OTEL_LOG_RAW_API_BODIES` here (#590), and removes the ones an earlier CLI
  wrote on the next sync (they are in the owned keys of `~/.tempa/claude-settings.json`; a value the developer set
  stays). See [Content capture per repo](#content-capture-per-repo-590).
- Delta temporality matters: the views add counter values up.

### Content capture per repo (#590)

`log_prompts` and `log_tool_details` are profile settings, and a profile belongs to a repo. Claude Code's content
variables do not fit that: a value in `~/.claude/settings.json` applies to every session on the machine, and
Claude Code ignores an on value in a repo's `.claude/settings.json` or `.claude/settings.local.json` (since
v2.1.282; it honours only off values there, see Claude Code's settings reference, "Variables Claude Code ignores in
`env`"). Up to CLI 0.1.6 Tempa wrote the last synced profile's switches into the user settings, so one repo's
opt-in exported prompts from every repo on the laptop, other tenants' and private ones included. Now:

1. **Never machine-wide from Tempa.** The user-level block has the exporter only. Turning content capture on in
   Claude Code is a machine-level choice outside Tempa: the developer's own `~/.claude/settings.json` or shell,
   or the organisation's managed settings.
2. **Off where the repo's profile says off.** When the user settings switch a content variable on and the repo's
   profile does not opt in, `tempa sync` (and SessionStart) puts an off value (`"0"`) for it into the `env` block
   of the repo's untracked `.claude/settings.local.json`: `OTEL_LOG_USER_PROMPTS` for `log_prompts`,
   `OTEL_LOG_TOOL_DETAILS` and `OTEL_LOG_TOOL_CONTENT` for `log_tool_details`. A local off value beats the user
   settings, not the shell, `--settings` or managed settings. Tempa owns those keys and removes them when they
   are no longer needed. With nothing to switch off it writes no `env` block at all, because Claude Code shows a
   notice at startup for every telemetry variable a repo's settings set.
3. **Dropped at ingest whatever the laptop sends.** The token `tempa otel-headers` fetches belongs to the
   session's repo (`CLAUDE_PROJECT_DIR`, else the working directory), and its `prompts` and `tool_details`
   claims come from that repo's effective profile. Ingest keeps prompt text only with `prompts`, tool details
   only with `tool_details`, raw API bodies only with both ([Content and opt-in](#content-and-opt-in)). This
   protects a laptop on an older CLI, and a session in a repo Tempa never rendered, from the moment the API is
   deployed.

What ingest cannot know: Claude Code's events carry no repo, so ingest trusts the token's repo. A repo without a
git remote, or one no node registers, gets the developer's default team profile (TEMPA-215); if that team opts in,
such a repo's content is kept too. Tokens minted before #590 carry only `content` and keep no content until they
expire (at most the token TTL).

### What `/v1/decide` receives

Policies decide on the full tool call, so the CLI sends `/v1/decide` the tool name, the full `tool_input` and the
session's `cwd` whatever `log_tool_details` says; the prompt (`UserPromptSubmit`) only when the repo's profile turns
`log_prompts` on, and a tool's output (`PostToolUse`) only when it turns `log_tool_details` on. tempa-api evaluates the
event in memory and keeps none of it: no table, log line or telemetry record holds the input or the `cwd`. It stores
one count per person and day (`decide_tally`, under the telemetry pseudonym) and answers with the decision, whose
`reason` and `guidance` may quote the command back to the session. The CLI's own `policy.decision` event carries the
tool name, the decision and the policy ids, never the input. A policy's reason can quote the command, so it is a
tool detail (TEMPA-259, for My decisions): the CLI adds it as `decision_reason` to a deny or ask only when the
repo's profile turns on `log_tool_details`, with paths, URLs, e-mail addresses and quoted values replaced by `…`,
at most 200 characters, and left out when it looks like it holds a secret (`client/src/hook/when-denied.ts`).
Ingest drops `decision_reason` unless the token says `tool_details: true`, whatever the CLI sends, and the
collector's backstop drops it too. Only an exception request stores a command: the one
the developer types into it on purpose ([policies.md](policies.md#asking-for-an-exception)). Test:
`api/tests/test_usage.py::test_a_decide_call_keeps_no_trace_of_the_tool_input_or_cwd`.

The tempa CLI's own events are OTLP log records with `service.name = tempa-cli`, the event name as `Body` and
as the `event.name` attribute, `session.id` when they belong to a harness session and `harness` when a hook sent
them ([Harnesses](#harnesses)). The views rely on the
`profile.synced` and `policy.decision` attributes below; the others are a proposal TEMPA-023 can refine.

| Event                        | Attributes                                                                           |
| ---------------------------- | ------------------------------------------------------------------------------------ |
| `profile.synced`             | `profile_version`, `changed` (bool), `duration_ms`                                   |
| `policy.decision`            | `decision`, `decision_reason` (a policy's deny or ask, only with `log_tool_details`, without paths, URLs, e-mail addresses or quoted values; TEMPA-259), `policy_ids` (string array), `bundle_version`, `tool_name`, `latency_ms`, `source` (`local`: on the laptop, from the policy module or the account and MCP rules; `remote`: `/v1/decide`; `offline`: the offline rules; TEMPA-123b), `policy_module` (sha256, local module decisions), `evaluator` (`resident` or `in-process`, which process took a local module decision; TEMPA-123c), `local_fallback` (why a shell call was not decided locally: `no_module`, `not_downloaded`, `abi`, `load_error`, `evaluation_error`, `disabled`, `needs_server`); on an ask only (#679, [Asks](#asks-679)): `command_shape` (the call without its arguments, kept only in its format) and `tool_use_id` (the harness's id for the call) |
| `session.offline_cached`     | `cache_age_seconds`                                                                  |
| `session.offline_no_profile` | none required                                                                        |
| `render.drift`               | `files` (count), `repo` (the normalised remote; ingest stores a code per tenant instead, #648) |
| `work.item`                  | `key`, `tracker`, `source`, and when known `url`, `title`, `branch` (these three only with `log_tool_details`, #648), `previous_key`; `cleared` (bool) when stopped |
| `work.step`                  | `step`, `source` (`skill` or `inferred`), and when known `sub_step`, `key` (the work item), `previous_step` |
| `hook.session_start`         | `harness_version`, `model` ([Antigravity](#antigravity-tempa-182) only, like every `hook.*` event) |
| `hook.prompt`                | `blocked` (Tempa stopped it for a secret), `model`; never the prompt                  |
| `hook.model_call`            | `invocation` (the model call's number in the turn, from 0), `model`                  |
| `hook.tool_call`             | `tool_name`, `tool_kind`, `answer` (what Tempa answered: `allow`, `deny`, `force_ask`, `none`); never the arguments |
| `hook.tool_result`           | `tool_name`, `tool_kind`, `error` (bool); never the output or the error text          |
| `hook.turn_end`              | `error` (bool), `termination_reason` (Antigravity's code, else `other`), `model`     |

The `tempa.device` resource attribute is informational: ingest replaces it with the token's `sub`.

### GitHub Copilot (TEMPA-165)

Facts from the Copilot CLI command reference, "OpenTelemetry monitoring" (read 2026-11-01): OTel is off by
default; the endpoint, protocol and content capture come from environment variables (or VS Code and managed
settings), not from the user's `settings.json`; `telemetry.headersProvider` in the user settings runs a command
for fresh OTLP headers (a JSON object of strings on stdout, from the home directory, every 29 minutes); Copilot
exports spans and metrics, no log records. Tempa sets it up in two parts:

- **The headers provider.** The Copilot renderer merges `telemetry.headersProvider` into
  `~/.copilot/settings.json` (a user-level JSON merge of its plan): `path` the node binary, `args` the CLI and
  `otel-headers --harness copilot`. Copilot refreshes the token itself, so a long session keeps exporting. The
  developer's other keys stay; a settings file with comments (JSONC) is reported and left alone.
- **The wrapper.** The renderer also writes `~/.tempa/copilot-otel.sh` (no token in it). It defines a `copilot`
  shell function that runs `tempa otel-env --harness copilot` and then the real `copilot` with that environment,
  in a subshell so nothing stays in the developer's shell. The developer loads it once from their shell profile;
  Tempa never edits a shell profile, and `tempa doctor` checks that one loads it (`Telemetry (GitHub Copilot)`).
- **`tempa otel-env --harness copilot`** prints `export` lines for the repo in the current directory, from a
  telemetry token asked for with `harness: copilot`: `COPILOT_OTEL_ENABLED=true`,
  `COPILOT_OTEL_EXPORTER_TYPE=otlp-http`, `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` (the default is JSON), the
  endpoint, `OTEL_EXPORTER_OTLP_HEADERS` (a first token, percent-encoded, for a Copilot that does not run the
  provider), delta temporality, `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` (`false` unless the
  profile's `log_prompts` is on) and `TEMPA_REPO_DIR`. Nothing when the profile turns telemetry off or no
  token can be had: Copilot then starts without exporting.
- **Which repo the provider serves** (TEMPA-199). Copilot runs the provider from the home directory with only
  `HOME`, `LANG`, `PATH`, `PWD`, `SHLVL` and `TMPDIR` (below), so it cannot see `TEMPA_REPO_DIR`. The wrapper's
  subshell becomes Copilot (`exec copilot`, so Copilot keeps its process id), and the wrapper passes that id:
  `tempa otel-env --harness copilot --pid <id>` records the repo in `~/.tempa/copilot-sessions/<id>.json`
  (records of ended processes are dropped). `tempa otel-headers --harness copilot` takes, in this order,
  `TEMPA_REPO_DIR` when it has it, the record of its parent process (Copilot), or of an ancestor up to four
  levels (`ps`, in case Copilot starts it through a helper), and else its working directory (the login's default
  node, as before). Several Copilot sessions in different repos each get their own repo's token. The wrapper also
  runs `unset -f copilot` before `exec copilot`: zsh's `exec` would run the function again.
- **What arrives.** Ingest accepts spans at `/v1/otlp/v1/traces` with the same rules as logs (stamped with the
  harness, pseudonymised including `enduser.pseudo.id`, content dropped, the events retention); the collector's
  `traces` pipeline writes them to `otel_traces` (and the exporter's trace-id index `otel_traces_trace_id_ts`,
  which has no tenant: 90 days, and the KPI reader cannot read it). The `genai_spans` view reads what only spans
  carry: `invoke_agent` turns, `chat` calls with the model, `execute_tool` calls with `gen_ai.tool.name`,
  `gen_ai.conversation.id` and AI units (`github.copilot.nano_aiu`, 10^9 per AIU, summed over `invoke_agent`
  only). Tokens per day come from Copilot's counters (CLI 1.0) or its older `gen_ai.client.token.usage`
  histogram in `token_usage`, and a session's from its `invoke_agent` spans (TEMPA-199, [Harnesses](#harnesses)).
  `github.copilot.cost` is a model multiplier, not money, so `cost_usd` stays empty for Copilot.
- **Decisions come from the hook** (`decisions-from-hook`): Copilot's `permission` spans cover only the calls it
  denied (TEMPA-199 reads them into `tool_decisions`, origin `copilot`), so `policy.decision` from Tempa's hook
  stays the record of every decision.
- **Recorded from the Copilot CLI 1.0.105 (TEMPA-167)**, with its file exporter and with the wrapper's
  environment against Tempa:
  - It runs `headersProvider` from the merged user settings (a bare `tempa` is found on `PATH`), from the home
    directory, with only `HOME`, `LANG`, `PATH`, `PWD`, `SHLVL` and `TMPDIR`: **`TEMPA_REPO_DIR` does not reach
    it**, so `tempa otel-headers --harness copilot` asks for a token for the home directory (the login's default
    node), and that token wins over the wrapper's per-repo `OTEL_EXPORTER_OTLP_HEADERS`. Copilot telemetry was
    therefore stamped with the default node, not the repo's; since TEMPA-199 the provider finds the repo through
    the wrapper's record (above). Not yet checked with a real Copilot: that it starts the provider as its own
    child, so that the record is found.
  - Spans: `invoke_agent` (root; `gen_ai.conversation.id` is the hook payloads' `sessionId`, with
    `gen_ai.usage.input_tokens`/`output_tokens`, `github.copilot.turn_count` and span events per hook run:
    `github.copilot.hook.start`/`end` with `github.copilot.hook.type` and `github.copilot.hook.decision`),
    `chat <model>` (`gen_ai.request.model`, `gen_ai.usage.*`, `github.copilot.cost`, `github.copilot.initiator`)
    and `execute_tool <tool>` (`gen_ai.tool.name`, `error.type: denied` when a hook denied it), each denied call
    with a child `permission` span (`github.copilot.permission.kind: hook`, `...tool_name`, `...result`), which
    `tool_decisions` reads since TEMPA-199 (`decisions-from-hook` still holds, above).
  - Metrics are counters, not the `gen_ai.client.token.usage` histogram: `gen_ai.client.inference.usage.
    input_tokens` (including cached), `...output_tokens`, `...cache_read.input_tokens`,
    `...cache_write.input_tokens`, `...reasoning.output_tokens`, plus durations and `github.copilot.tool.call.
    count`; their points carry the model but no `session.id`. Since TEMPA-199 `token_usage` reads them and
    `sessions.tokens` the `invoke_agent` spans (before, only the histogram was read and Copilot's tokens were not
    counted).
  - With a BYOK model (the CI test) there is no `github.copilot.nano_aiu` and `github.copilot.cost` is 0, so AI
    units could not be recorded; a model from a Copilot plan is needed for that.
  - The control plane tested against answered the traces export with 404 (an API older than TEMPA-165).
  - Still unverified: VS Code, which only exports with these variables when started from a shell that has them
    (its `github.copilot.chat.otel.*` settings cannot carry the token).

  A managed `telemetry` block (TEMPA-166) takes precedence over all of this.

The account check (TEMPA-132) adds no telemetry attribute: an `ask` or `deny` it gives is a `policy.decision`
with the policy id `tempa/account-policy`, and the kind of Claude account goes with the heartbeat to Postgres
(the `account_kinds` KPI, [kpis.md](kpis.md)), never which account.

### Codex (TEMPA-147)

Codex reads `[otel]` only from its user config (not a project's), takes only static headers there, and reads the
config before any hook runs ([config reference](https://learn.chatgpt.com/docs/config-file/config-reference), read
2026-11-02), while Tempa's telemetry token expires. So Tempa writes no token and no `[otel]` table into
`~/.codex/config.toml`; a developer's own `[otel]` table there would also clash with a second one.

- **The wrapper.** The Codex render writes `~/.tempa/codex-otel.sh` (kind `telemetry`, the same for every repo),
  a `codex` shell function the developer loads once from their shell profile:

  ```sh
  echo '[ -f "$HOME/.tempa/codex-otel.sh" ] && . "$HOME/.tempa/codex-otel.sh"' >> ~/.zshrc
  ```

  At every start it evaluates `tempa otel-env --harness codex` for the repo it starts in, which prints:
  - `export OTEL_EXPORTER_OTLP_HEADERS=…`, the telemetry token as the OTLP headers. It never goes on the command
    line, where other users of the machine could read it;
  - `set -- -c 'otel.environment="tempa"' -c otel.log_user_prompt=false -c 'otel.exporter={otlp-http={endpoint="<otlp>/v1/logs",protocol="binary"}}' "$@"`,
    Codex's `-c` overrides in front of the developer's own arguments.

  The function runs in a subshell, so nothing stays in the developer's shell.
- **Prompts.** `log_user_prompt` is `true` only where the profile sets `telemetry.log_prompts`; Codex then sends
  the prompt text, otherwise `[REDACTED]` and its length.
- **Off or offline.** When the profile turns telemetry off, or no token can be had, `otel-env` prints nothing and
  Codex starts as usual, with its own settings.
- **Personal data.** Codex puts `user.email` and `user.account_id` on every event and `host.name` on the
  resource; ingest replaces them with the tenant pseudonym ([Pseudonymisation](#pseudonymisation)).
  `codex.tool_result` carries the tool call's code or command (`arguments`) and its output (`output`), and
  `codex.agent_communication` what one agent sends another (`content`), whatever `log_user_prompt` says; ingest
  drops all three unless the node opted in to content (TEMPA-149, from a real export).
- **Not covered:** the Codex IDE extension and the desktop app are not started from a shell, so they send no
  telemetry to Tempa. Tempa's own events (`policy.decision`, syncs) still come from the hook. `tempa doctor` checks
  that a shell profile loads the wrapper (`Telemetry (Codex)`).
- **Checked on Codex CLI 0.157.1 (TEMPA-149)** against a local OTLP receiver: the exporter sends the
  `OTEL_EXPORTER_OTLP_HEADERS` header with every request, and `-c otel.*` overrides apply. A sample export,
  made fictional, is `api/tests/fixtures/codex-otel-logs.json`; `api/tests/test_telemetry.py` runs it through
  ingest. `service.name` is `codex_exec` for `codex exec` (it maps to `codex`).

### Gemini CLI (TEMPA-156)

Gemini reads every `telemetry.*` setting from a `GEMINI_TELEMETRY_*` variable as well, and the variable wins over
the settings files (Gemini's source, `packages/core/src/telemetry`, read 2026-11-04). A token in a settings file
would expire, so Tempa writes none.

- **The wrapper.** The Gemini render writes `~/.tempa/gemini-otel.sh` (kind `telemetry`, the same for every repo),
  a `gemini` shell function the developer loads once from their shell profile:

  ```sh
  echo '[ -f "$HOME/.tempa/gemini-otel.sh" ] && . "$HOME/.tempa/gemini-otel.sh"' >> ~/.zshrc
  ```

  At every start it evaluates `tempa otel-env --harness gemini-cli` for the repo it starts in, which prints
  `GEMINI_TELEMETRY_ENABLED=true`, `TARGET=local`, `OTLP_ENDPOINT=<otlp>`, `OTLP_PROTOCOL=http` (Gemini's default
  is gRPC), `OTLP_HEADERS` (the token, as JSON) and `LOG_PROMPTS`. Over HTTP Gemini sends to
  `<otlp>/v1/logs`, `/v1/metrics` and `/v1/traces`. The function runs in a subshell, so nothing stays in the
  developer's shell, and the token never goes on a command line. It runs `unset -f gemini` before `exec gemini`:
  zsh's `exec` would run the function again.
- **Prompts.** Gemini logs prompts by default. `GEMINI_TELEMETRY_LOG_PROMPTS` is `true` only where the profile
  sets `telemetry.log_prompts`, and the render also sets `telemetry.logPrompts: false` in
  `~/.gemini/settings.json`, so a session started without the wrapper (or exporting to a developer's own target)
  logs no prompts either.
- **Off or offline.** When the profile turns telemetry off, `otel-env` prints only
  `GEMINI_TELEMETRY_LOG_PROMPTS=false`; when no token can be had, the same line. Gemini then starts with its own
  settings.
- **Personal data and content.** Gemini puts `user.email` on every event; ingest replaces it with the tenant
  pseudonym. Its content keys `function_args`, `request_text` and `response_text` are dropped unless the profile
  opts in to content ([Content and opt-in](#content-and-opt-in)).
- **Tokens.** `gemini_cli.token.usage` `input` is `promptTokenCount`, which includes the cached tokens, and Gemini
  records input and output again in the `gen_ai.client.token.usage` histogram. So the views leave Gemini's
  histogram out, add no `cache` points to session tokens, and `token_usage` takes input minus cache; `tool`
  (tool-use prompt) tokens count as input ([Harnesses](#harnesses)).
- **Not covered:** Gemini Code Assist in an IDE and a Gemini started outside a POSIX shell (PowerShell on Windows)
  do not run the wrapper. Tempa's own events still come from the hook. `tempa doctor` checks that a shell profile
  loads the wrapper (`Telemetry (Gemini CLI)`).
- **Unverified (TEMPA-158):** the exact attribute names on a real export, that `user.email` is the only personal
  attribute, and that the HTTP exporter takes the JSON headers.

### Antigravity (TEMPA-182)

Antigravity exports no OpenTelemetry: the request for Gemini CLI-compatible OTLP is open (antigravity-cli#366),
and the `OTEL_*` variables do nothing (checked 2026-11-05, TEMPA-176). So Tempa's
own hook is its telemetry (degrade rule `telemetry-from-hook`, `client/src/telemetry/from-hook.ts`):

- **What the hook reports.** The adapter that answers an event (once, also when the plugin's hook and a user-level
  group both run it) spools a Tempa event for it, under the conversation's `conversationId` as `session.id` and
  `harness: antigravity`: `hook.session_start` (SessionStart), `hook.prompt` and `hook.model_call` (the first
  PreInvocation of a turn), `hook.model_call` (every later one), `hook.tool_call` (PreToolUse, with Tempa's
  answer), `hook.tool_result` (PostToolUse) and `hook.turn_end` (Stop). PostInvocation reports nothing. The
  model is `modelName`, the version `agy --version`. Tempa's `policy.decision`, `profile.synced` and the work
  board's `work.*` events come from the hook as for every harness.
- **What it never reports.** `lastUserInput`, `toolCall.args`, a tool's `error` text, `transcriptPath`,
  `workspacePaths` and `artifactDirectoryPath` stay on the laptop; a test sends a whole conversation and looks for
  each of them in what was sent. An unknown `terminationReason` is reported as `other`, never as free text.
- **How the views count it.** `events.activity` maps `hook.prompt` to a prompt, `hook.model_call` to an API
  request and `hook.tool_result` to a tool result (`deploy/clickhouse/views.sql`), so Antigravity's sessions,
  prompts and tool results show in the KPIs and on the work board next to the other harnesses.
- **Gaps.** The hooks carry no token counts or cost: `sessions.tokens` and `cost_usd` stay 0 in the views, and the
  `harness_use` KPI reports `tokens` and `cost_usd` as `null` (not reported, never 0) for a `telemetry-from-hook`
  harness ([kpis.md](kpis.md)). `agy -p --output-format json` reports usage, which only a CI run reads. Events are
  shipped at Stop and PostInvocation (and session start); the Stop event itself is spooled before that flush, so a
  turn arrives whole. An `agy -p` run that ends on a soft-denied permission sends no PostInvocation or Stop, so its
  events wait in the spool for the next flush.
- **Recorded on `agy -p` 1.5.2 (TEMPA-185).** `modelName` is `gemini-3.8-flash-high`; `terminationReason` is
  `NO_TOOL_CALL` when the model answers; `error` is `""` on PostToolUse and Stop when nothing failed. An MCP call
  is `call_mcp_tool` and counted with `tool_kind: mcp`. Every model call fires PreInvocation and PostInvocation;
  with the plugin's and a user-level group installed, Tempa's two hook processes added about 0.5 s before and 0.8 s
  after each model call on this Mac (half that with one group). `agy -p --output-format json` reports usage
  (`input_tokens`, `output_tokens`, `thinking_tokens`, `cache_read_tokens`) and `denied_actions`. Whether the
  events reach the KPIs on a running control plane is not checked yet (TEMPA-208).
- **Antigravity's own "Enable Telemetry".** It sends interaction data to Google, is saved with the developer's
  Google account and is always off for business accounts (Gemini Enterprise). Tempa cannot read or switch it off:
  developers on a personal account turn it off themselves in Antigravity's settings
  ([install.md](install.md#antigravity)).
- When Antigravity ships OTLP, a follow-up maps it the way TEMPA-156 did for Gemini CLI.

### `work.item`: what a session works on (TEMPA-033)

Sent when the issue or story a session works on changes, for the live work board. `source` says how the CLI
knows:

- `explicit`: `tempa work start <ref>` or the `tempa` MCP proxy's `work_item` tool (the agent calls it when it
  starts on an issue). These also send one event without `session.id` at the moment they are set; sessions in
  that repo pick the item up at their next hook event. `tempa work stop` sends `cleared: true`.
- `prompt`: a reference in a prompt, found locally in the UserPromptSubmit hook: a GitHub, GitLab, Jira,
  Linear or Azure DevOps URL, or a pattern from the `work_references` setting. **Only the reference is sent,
  never the prompt** (and nothing at all for a prompt blocked for a secret).
- `branch`: a key in the branch name (`TEMPA-033-…`, `feat/SHOP-174-…`, or `174-…` for the repo's own issue),
  read at SessionStart, after tool calls and at Stop; not in PreToolUse, which stays free of git calls.

Strongest first: explicit, prompt, branch. The same item twice sends nothing.

### `work.step`: the SDLC step (TEMPA-034)

Sent when the session's step or sub-step changes, from the step model in the profile
([config.md](config.md#stepsyaml-the-sdlc-step-model)). `source` is `skill` when a skill reported it with the
proxy's `work_step` tool, `inferred` when a rule matched a tool call in PostToolUse (only the step is sent, not
the command or path). A reported step is taken when it is newer than the current one; an inferred step only
when it differs.

## Attributes ingest adds

Every resource gets, from the verified token (client supplied `tempa.*` keys are removed everywhere first):

| Attribute               | Value                                                  |
| ----------------------- | ------------------------------------------------------ |
| `tempa.tenant`          | `tenant`                                               |
| `tempa.node`            | `node`                                                 |
| `tempa.node_path`       | `node_path`, when set                                  |
| `tempa.team`            | `team`, when set                                       |
| `tempa.profile_version` | `profile_version`, when set                            |
| `tempa.device`          | `sub`                                                  |
| `tempa.user`            | pseudonym of `user`                                    |
| `tempa.content`         | `true` or `false`                                      |
| `tempa.retention_days`  | `retention.events_days` on logs, `aggregates_days` on metrics |
| `tempa.work_board`      | `team` or `named`: the node's `work_board` visibility when the row was recorded (TEMPA-035) |
| `tempa.harness`         | the coding harness the resource's `service.name` belongs to (TEMPA-136, [Harnesses](#harnesses)); not set for `tempa-cli` or an unknown service |

## Pseudonymisation

Personal attributes keep their key but their value becomes a pseudonym, wherever they appear (resource,
scope, log record, data point, exemplar, structured body): `user.email`, `user.account_uuid`,
`user.account_id`, `user.id`, `user.name`, `enduser.id`, `enduser.directory_id`, GitHub Copilot's
`enduser.pseudo.id`, `host.name`. Per-user counts still work, names and addresses never reach ClickHouse.

The tempa CLI's `repo` (the repository's remote in `render.drift`) gets the same treatment (#648): a remote can
name a customer or a project, so ClickHouse holds a code that is the same for one repository in one tenant and
different in another tenant. Nothing in tempa-api, the web app or the views shows `repo` today. Should a view
need the name, tempa-api can compute the code of each repository the tenant's config lists (`repos:` of its
nodes) and show the name to a viewer who may see that node; ClickHouse never needs the remote itself.

```
tenant_salt = HMAC-SHA256(TEMPA_TELEMETRY_PSEUDONYM_SECRET, "tempa-telemetry-pseudonym:" + tenant)
pseudonym   = hex(HMAC-SHA256(tenant_salt, lower(trim(value))))[:32]
```

- Per tenant: the same address gives unrelated pseudonyms in two tenants.
- Keyed: without the secret nobody can confirm a guess by hashing it. Keep the secret out of ClickHouse and
  away from people with query access.
- Stable: rotating `TEMPA_TELEMETRY_PSEUDONYM_SECRET` starts every user over with a new pseudonym. Only rotate
  on a leak.
- Re-identification for a lawful request is done by computing the pseudonym of a known address with the
  secret, not by reversing stored values. Code: `api/tempa_api/telemetry/pseudonym.py`.

## Content and opt-in

Ingest drops content keys from log records, spans, span events and data points alike, per opt-in of the repo's
profile (#590):

- **Prompts**, kept only when the token says `prompts: true` (`log_prompts`): `prompt`, `prompt_text`,
  `user_prompt`, `response`, `response.model_output`, `new_context`, `system_prompt`, Gemini CLI's
  `request_text` and `response_text`, Codex's `content`, and the GenAI `gen_ai.prompt`, `gen_ai.completion`,
  `gen_ai.input.messages`, `gen_ai.output.messages` and `gen_ai.system_instructions`.
- **Tool details**, kept only when the token says `tool_details: true` (`log_tool_details`): `tool_parameters`,
  `tool_input`, `tool.output`, `full_command`, `hook_definitions`, `workspace.host_paths`, Gemini CLI's
  `function_args`, Codex's `arguments` and `output`, the GenAI `gen_ai.tool.call.arguments`,
  `gen_ai.tool.call.result` and `gen_ai.tool.definitions`, the tempa CLI's `decision_reason` (TEMPA-259), the
  `title`, `url` and `branch` of its `work.item` (#648), and an `error` message a coding agent reports (Claude
  Code's `api_error` and failed `tool_result`, #648). An `error` that is a yes or no (the CLI's `hook.*` events)
  is kept either way (`FLAG_KEYS`).
- **Raw API bodies** (`body`, `body_ref`), which hold both, kept only with both.

Lengths and counts (`prompt_length`, `tool_input_size_bytes`) stay, and so does a work item's `key`: without tool
details the work board shows the item by its key, with its step, people and counts, and no title, link or branch.
The collector's `transform/content` processor deletes all of these keys again unless `tempa.content` is `true`
(`prompts` or `tool_details`; the GenAI ones on spans; `error` only when its value is not a bool), a coarser
backstop. The lists live in `api/tempa_api/telemetry/processing.py` and `deploy/otel-collector/config.yaml`; a
test keeps them equal.

Codex's `mcp_servers` (on `codex.conversation_starts`) keeps server names only (#648): ingest keeps the entries
of a comma-separated string or a list that look like a name (letters, digits, `-` and `_`, at most 64) and drops
anything else, such as a URL, a command, its arguments or environment; with no name left, the attribute goes.

Rows stored before #648 keep the values they arrived with: the remote in `repo`, work item titles, links and
branches, error messages and Codex's `mcp_servers` as sent. Nothing rewrites them. They go with their
[retention](#retention): the table TTL deletes each row once the retention it was stamped with has passed (90 days
for events by default), and the retention purge deletes rows older than the tenant's current retention when that
is shorter.

The opt-ins are node settings resolved into the profile (config as code, TEMPA-008); the token issuer copies the
profile of the token's repo into `prompts` and `tool_details`.

## What Tempa collects: the public page and the Privacy page (TEMPA-292)

Two pages say what this pipeline keeps, for a works council or a data protection officer:

- **`/privacy/collected`, public.** Every field telemetry can hold, grouped by how it is kept (as sent, replaced
  by a pseudonym, only with `log_prompts`, only with `log_tool_details`, only with both), what it holds, the
  default retention and each public plan's cap, what is per person, and what Tempa receives outside telemetry.
  The same for every organisation: no tenant data, no sign-in. The fields are in `web/src/lib/collected.json`.
  `api/tests/test_collected_page.py` keeps that file in line with the code: the content groups equal
  `PROMPT_KEYS`, `TOOL_DETAIL_KEYS` and `RAW_KEYS`, the pseudonymised group equals `PSEUDONYMISED_KEYS`, the stamped
  group equals what `Scrubber.stamp` adds, and the collector's content backstop, every attribute our own queries
  read (the views in `deploy/clickhouse/`, the ClickHouse store's `api/tempa_api/telemetry_store/clickhouse/sql/*.sql` and the SQL in tempa-api's
  Python), every attribute of the CLI's events (the table above) and every attribute of every sample and recorded export
  after ingest are listed. On real ClickHouse, `tests/integration/test_otel_pipeline.py` checks the same for
  every attribute key the pipeline run left in the tables. A new attribute in a sample or recorded export fails
  there until the page lists it, because ingest drops what the page does not list ([below](#only-listed-attributes-are-kept-648)).
- **`/evidence/privacy`, in the app** (*Evidence* → *Privacy*). For the tenant's platform owners and auditors of the
  whole tenant (`evidence.read` on the tenant node, as the evidence report; never with a device token):
  `GET /v1/tenant/privacy` and MCP `get_privacy` answer, per node of the live version as its developers get it
  (the evidence report's rows, `evidence_report.node_settings`), telemetry on or off, `prompts` (`log_prompts`),
  `tool_details` (`log_tool_details`), the work board's visibility with its `approved_ref`, and the account
  policy; the retention that applies (`retention`, as `GET /v1/tenant/settings`); and whether
  the [retention purge](#retention) deletes (`purge.deletes`: only with `TEMPA_CLICKHOUSE_WRITER_USER` set and
  `TEMPA_TELEMETRY_RETENTION_PURGE_HOURS` above 0). Per node also whether the [decision
  trail](#decision-trail-678) is on (off on every node without the plan), and `decision_trail`: whether the plan
  includes it, its retention and how many trails are kept. It names no person and is not audited. Tests:
  `api/tests/test_privacy.py`.

### Only listed attributes are kept (#648)

The page's file is also ingest's allowlist. `api/tempa_api/telemetry/listed.py` (`LISTED_KEYS`) is generated
from `web/src/lib/collected.json`: when the page changes, `api/tests/test_collected_page.py` rewrites the module
and fails once, so the change is committed with it. Ingest drops every attribute it does not list, from the
resource, scope, record, structured body, data point, exemplar, span, span event and span link alike, before the
content and pseudonym rules above (which only apply to listed keys). The list is one for all event types; the
page does not split fields per event.

A dropped attribute's name is counted per tenant (`telemetry/unlisted.py`), never its value, so a field a new
harness version sends is noticed: one warning line per tenant at most once a minute,
`telemetry ingest dropped attributes the public page does not list: tenant=<id> dropped=<name>=<count>,...`
(structured as `unlisted_attributes` in the log record). To keep the counts small, a name that is not made of
letters, digits, dots, dashes and underscores (or is longer than 100 characters) counts as `(other)`, and so does
every name past a tenant's first 50. The counts live in the process and reset with it. To keep a new field, add
it to `collected.json` with what it holds, run the test and commit both files.

A view or query that reads an attribute the page does not list gets an empty string, not an error. The work item
log lost the HTTP status code of a model error that way (`status_code`, read by the ClickHouse store's `item_events.sql`),
so the page lists it now, and `test_every_attribute_our_queries_read_is_listed` fails for any attribute a query
reads that the page does not list: list the field, or stop reading it.

The collector's backstop has no allowlist: it only accepts tempa-api, which already drops what is not listed, and it
deletes the content keys again unless `tempa.content` is `true`. An allowlist in the collector would be a copy of
the page's list in the deployment's manifests, updated by hand.

## Retention

Retention is per tenant and follows the plan (TEMPA-285, `telemetry/retention.py`). How long, in days, for
events (logs and spans) and aggregates (metrics), is the first of:

1. the tenant's own setting, `telemetry_retention: {events_days, aggregates_days}` in its platform settings:
   Settings, Plan and billing, Telemetry retention in tempa-web, or the `update_tenant_settings` MCP tool, both
   `PATCH /v1/tenant/settings` (platform owners only, audited as `tenant.settings_change`);
2. `retention_days: {events, aggregates}` in `tenant.yaml` (see [config.md](config.md#tenantyaml));
3. the installation default: `TEMPA_TELEMETRY_RETENTION_EVENTS_DAYS` (default 90) and
   `TEMPA_TELEMETRY_RETENTION_AGGREGATES_DAYS` (default 396, 13 months).

The plan's `telemetry_retention_days` (Tempa Cloud's plans) then caps both values: a Free tenant keeps events
and aggregates for at most 14 days, whatever `tenant.yaml` says. A plan without a limit (Enterprise, "Custom")
caps nothing, and neither does any plan for the installation's home tenant (`TEMPA_TENANT_ID`): it keeps its own
setting, `tenant.yaml` or the installation default. The cap applies to aggregates too, because they also describe a person's activity over time
(per pseudonym), and the plan's figure is what the tenant was promised as its activity history. A setting
longer than the plan is refused with 422 and a message that names the plan's limit; a plan that gets smaller
later caps a stored setting without changing it. `GET /v1/tenant/settings` answers the retention that applies
as `retention: {events_days, aggregates_days, plan_days, plan}`.

Both values go into the telemetry token (`retention`) and from there into `tempa.retention_days` on every row:
the events value on logs and spans, the aggregates value on metrics (Claude Code's metrics are already
aggregated counters).

The TTL on each `otel_*` table reads that attribute per row, falls back to 90 or 396 days when it is missing,
and clamps to 1..3650 days. `ttl_only_drop_parts = 0` makes ClickHouse delete expired rows inside daily parts,
so a short-retention tenant is not kept as long as a long-retention one in the same part. A changed setting or
plan applies to rows written after the next token refresh (at most the token TTL).

**The retention purge** (`services/telemetry_retention.py`) handles the rows written before: a row keeps the
retention it was stamped with, so a row written under 90 days would outlive a new 14-day retention. Every
`TEMPA_TELEMETRY_RETENTION_PURGE_HOURS` (default 24, 0 turns it off) tempa-api goes over every tenant that is
not being deleted. Per telemetry table it asks the reader, bound to that tenant, whether any row is older than
the tenant's retention, and only then has the writer (`TEMPA_CLICKHOUSE_WRITER_USER`) delete those rows with a
lightweight `DELETE FROM`, which masks the rows instead of rewriting whole parts. Most runs find nothing and
send ClickHouse no delete at all; a second run, or a second replica, deletes nothing more. A purge that deleted
something is in the tenant's audit log (`telemetry.retention_purge`, the tables and the days). One tenant's
failure is logged and the run goes on with the next. Without a writer the purge only logs, per tenant, the
tables that hold rows beyond the retention. The exporter's trace-id index (`otel_traces_trace_id_ts`) has no
tenant and keeps the 90-day TTL; it holds trace ids and times only.

**The rollups** ([below](#rollups)) follow their raw rows. Each rollup row carries the retention stamped on the
rows it adds up (`retention_days`) and whether that is the events or the aggregates retention
(`retention_kind`): a session's counters are kept as long as metrics, its events as long as logs. Its TTL is
`toDateTime(day) + retention_days`, so a day's row goes at the start of the day its retention ends, never after
its raw rows. The purge covers them as `rollup_session_days.events`, `rollup_session_days.aggregates` and
`rollup_decision_days.events` (by their `tenant` column), after the `otel_*` tables, so a refused rollup delete
never keeps raw rows.

Tests: the rules (`modules/cloud/tests/test_telemetry_retention.py`: the cap on events and aggregates, the setting over
`tenant.yaml`, a longer setting refused, the token, the audit entry, the MCP tool, the purge against an
in-memory store), the defaults and the token endpoint (`tests/test_telemetry_token.py`), the stamp on logs and
metrics (`tests/test_telemetry.py`), the TTL expression on every table (`tests/test_telemetry_deploy.py`), and
on real ClickHouse in the `telemetry` CI job (the TTLs, and the purge in
`tests/integration/test_retention_purge.py`).

## Decision trail (#678)

The decision trail keeps the agent's complete history, from the first prompt to the output, so that an auditor
can show which decisions led to the result. It is not telemetry: it does not go through the collector or
ClickHouse, and it is stored in tempa-api's Postgres. It has two forms:

- **A trail per session.** Where the trail is on, **every session is captured whole, not only a session that
  creates a pull request**: the CLI uploads the new part of the transcript after every turn and at the session's
  end, and tempa-api can tell whether all of it arrived ([below](#a-trail-per-session)).
- **A trail per pull request** an agent creates, with the transcript up to that point and what later pushes
  added. This is what older CLIs send, and it did not change.

**Who decides.** A node turns it on with the setting `decision_trail` ([config.md](config.md#decision_trail-the-agents-history-of-every-session),
default off). It needs the plan's `decision_trail` entitlement, which Enterprise and Partner have (the installation's
home tenant always has it; plans are Tempa Cloud's). Without it the profile carries `decision_trail: false` with
`needs_plan: Enterprise`, the CLI captures nothing, and every endpoint below answers 403 with the plan's
message. Developers see in their profile where it is on; no consent from teams or developers is asked
(decided 2026-11-29).

**What is captured per pull request** (CLI, Claude Code first). When a tool call creates a pull request (PostToolUse of a shell
`gh pr create` whose output holds the pull request's URL, or a GitHub MCP `create_pull_request`), the CLI reads
the session's transcript (`transcript_path` in the hook input: Claude Code's JSONL) from the first line to that
point and uploads it as the trail's first segment. A later `git push` to that pull request's branch in the same
session uploads the lines since the previous segment. The transcript holds the prompts, the agent's answers
and reasoning summaries, every tool call with its full input and output (not truncated), and Tempa's decisions
as the hook's reasons. Each segment also names the session, the harness, the profile version, the head commit
and the work item the session was on. The upload runs in the background and never blocks
or fails the developer's tool call; one that failed waits on the laptop and is tried again for 30 days (a CLI from
before the trail per session drops it). One upload carries at most 4 MiB of
transcript (the server takes up to `TEMPA_DECISION_TRAIL_MAX_UPLOAD_BYTES`, default 8 MiB): a longer
transcript goes in several segments, and a single transcript line over that is replaced by a marker that
names its size.

| Harness | Transcript | Per pull request | Per session |
|---------|------------|------------------|-------------|
| Claude Code | `transcript_path`, JSONL | yes | yes, with the subagents' own files |
| Codex | `transcript_path` (its rollout file), JSONL, when Codex keeps one | yes, the same way (shell tool calls) | built, not checked with a real session |
| Copilot CLI | `transcriptPath` on its agent hooks, JSONL | no: its tool hooks carry no path (below) | yes, tested with recorded hook events; resume and compaction not checked |
| Copilot in VS Code | not checked | no | not checked: captured only if its hooks name a `.jsonl` transcript |
| Gemini CLI | `transcript_path`, one JSON document, not lines | no: appending needs lines | no, for the same reason |
| Antigravity | `transcriptPath` | when it is a `.jsonl` file | the same, not checked; it has no session end, so never `complete` |

**What the transcripts hold.** Checked with real sessions of Claude Code 2.1.358 and the Copilot CLI 1.0.114 on
macOS (December 2026). Each session edited a file, ran a command that failed, used a subagent, committed and
pushed. Neither file format is a documented, stable interface.

| | Claude Code | Copilot CLI |
|---|---|---|
| Events with a transcript path | every event | only `agentStop`, `subagentStart` and `subagentStop` (`Stop` in the VS Code-compatible shape); not `postToolUse`, in either shape, and not `sessionEnd` |
| Captured per pull request | yes | **no**: the CLI looks for the path on `PostToolUse` |
| Prompts, answers, tool calls with input and output | yes | yes |
| Reasoning | the thinking block was empty: it shows that the model thought, not what | a text for some messages of a GPT model, none for a Claude model |
| Tempa's decisions | yes, as hook records | yes, as `hook.end` records |
| Subagents | **a file of its own**, named by `agent_transcript_path` on `SubagentStop`; the session's file has only the task and its result | in the session's file, as records with an `agentId`; its own hook events have the subagent's id as `sessionId` and the session's as `parentAgentId`, also on the `agentStop` it sends |
| Complete when the hook runs | `Stop` has the final answer; `PostToolUse` has the call but not yet its result | **no**: the final answer came after `agentStop` and was there at `sessionEnd` |
| Resumed session | the same file, appended | not checked |
| Compacted context | the same file, nothing earlier removed | not checked |
| A hook that times out | not checked | the tool call runs, also on `preToolUse` |

Not checked yet: Copilot in VS Code, and policy hooks deployed by an administrator.

A pull request opened outside an agent session (by hand, or on GitHub) has no trail of its own, but the session
that did the work has one, and its commits lead to it ([below](#from-a-commit-to-its-sessions)).

### A trail per session

**On the laptop.** A hook only writes a small note in `~/.tempa/trails/` (which session, where its transcript is
and how large; no text of it) and starts `tempa trail upload` in the background. It reads no transcript and sends
nothing, a note that cannot be written changes nothing in the hook's answer, and tool calls make none. The worker,
one at a time per laptop:

1. waits 3 seconds for the harness to finish writing, reads the complete lines since the last part (at most
   3.5 MiB a part), removes the secrets, and only then writes the part to the queue. A line that is still being
   written waits for the next turn. Directories are mode 0700 and files 0600;
2. sends the queue in order. A part leaves it only when tempa-api confirmed that part. A failed upload is tried
   again after 1 minute, doubling to 15, by whichever session's worker comes next, also after a restart. A failure
   holds up its own session; the login's other sessions wait too only when it is about the login (no network, no
   valid login, 429, a 503 with `Retry-After`) or when three sessions in a row fail, and then what failed least goes
   first. The uploads per pull request wait the same way. Only the person who was logged in when the part was made
   sends it;
3. drops the oldest content over 100 MiB, or after 30 days. The part's number stays and is sent as a **gap**, so what
   was dropped shows. `tempa doctor` lists the parts that wait and those dropped in the last 30 days.

A resumed session goes on with the next number, and compacting the context changes nothing that was captured. A
Claude Code subagent's own transcript is read at `SubagentStop`, and at the next turn when that hook did not come; its
parts carry `agent_id` and `agent_type`. Copilot's subagents are in the session's file. A session the harness left
without an end is read to where it stopped by a later worker, after 12 hours. Lines a harness still writes after the
session's end are read by the next worker, which then sends a new end; until it runs, the trail can say `complete`
without them. A transcript that is missing or unreadable at the end, a subagent's included, is a gap.

**What stays out.** With `decision_trail` off nothing is noted, read or queued. When it is turned on during a
session, what was written before stays out; when it is turned off, so does what follows. Both are gaps.

**On the server.** `decision_trail_sessions` has one record per (tenant, person, session) and
`decision_trail_session_parts` its parts, redacted again, compressed and hash-chained in the order they arrived, so
the chain holds when parts arrive out of order. The CLI numbers the parts from 1. The same part again stores
nothing; other content under a taken number is refused (409 `seq_conflict`), never written over. A device can only
add to its own person's sessions. Half a character (text cut in the middle of an emoji) stays in the stored record
and the JSONL download as its JSON escape, and is U+FFFD where records are shown; so is one, or a NUL, in a branch
or work item.

| `status` | When |
|----------|------|
| `complete` | the last part is the session's end, every number up to it arrived, and there is no gap |
| `incomplete` | a gap was reported, a number is missing, or nothing came for 7 days without an end |
| `in_progress` | none of these: it is not known yet whether anything is missing |

Gap reasons: `before_capture`, `turned_off`, `other_login`, `queue_size`, `queue_age`, `line_too_long` (a line over
3.5 MiB), `transcript_replaced`, `transcript_missing` and `refused`.

### From a commit to its sessions

Somebody who asks how a change came about has a commit, not a session. The same background worker that reads the
transcripts therefore also reports which commits a session made, from the transcript and from git's own records
(the reflog, the objects, the remote-tracking branches). Nothing is written to the repo: no note, no hook, no line
in a commit message. Nothing is fetched, and no tool call waits for it.

| `how` | A session is linked to a commit when |
|-------|--------------------------------------|
| `tool_call` | a shell command of the session made it: git recorded the new commit while the command ran, and the command's output names it, or the command makes commits, worked and named none (`git commit --quiet`) |
| `content` | the commit has a file with exactly the content it had when a turn of the session that edited it ended. `files_matched` of `files_changed` say how much of the commit that is. This is how a commit a person makes by hand of the agent's work is linked |
| `same_change` | it is the same change as a linked commit (`source_sha`), by `git patch-id`: rebased, cherry-picked, or amended in its message only |

Everything else is **unlinked**, and shown as such; nothing is guessed. A person's commit that an agent rebases or
cherry-picks stays the person's. A commit that was amended with other changes, or a file that was edited again before
it was committed, is not linked. One commit can have several sessions, and one session commits in several repos
and branches.

**Pull requests.** When a session creates a pull request, and whenever this clone sees its branch move, the worker
reports the commits on it, so the ones without a session show. `gh pr create`, `az repos pr create` and the
`create_pull_request` tools of the GitHub and Azure DevOps MCP servers are recognised. A pull request is known by its repo
(host included) and number. When the base branch has it, the worker reports what it was merged as: a merge commit, a
squash commit (the same change as the whole branch) or rebased commits. Such a commit leads to the sessions of the
commits it stands for. All forms of a repo's remote, such as Azure DevOps' SSH and HTTPS addresses, are one repo.

**What a link proves.** That the developer's computer reported it, with that person's login, and that it was not
changed since: links are append-only and hash-chained per session and per pull request. It is not a signature on the
commit, and somebody with control over their own computer can report something false or nothing at all. "No session"
means that nothing is known, not that a person wrote it.

**What it cannot see.** The links are made by the next worker, so after the person's next turn with an agent; a push
or merge by someone else shows after their next `git fetch`. Commits older than git's reflog, from a clone or worktree the
session never worked in, or made by a background command after it returned, are only linked by `content` or
`same_change`, or not. A file changed by a shell command (`sed -i`, a generator) is not tracked by content, nor is a
deletion. `git patch-id` ignores white space.

**Stored.** `decision_trail_commits` (a session's links) and `decision_trail_pull_commits` (a pull request's commits and what
it was merged as): commit ids, patch ids, repo, branch, times and who reported them. No commit message, author, file
name or diff. Both have row-level security and are in the tenant's export. On the laptop reports wait in
`~/.tempa/trails/reports/`, with the same retries and 30 days as the parts; an older tempa-api answers 404 and gets
them after its upgrade.

### The timeline

Somebody who asks why a change was made, and who or what decided it, should not have to read raw transcripts. A pull
request therefore has one timeline, from the first prompt to the merge, in order of time across all its sessions,
harnesses and people; a session has one too. tempa-api reads it from the stored trails on every request and stores
nothing, so it cannot say anything else than the trail does. The page, the export and the MCP tools share it.

| Kind | What |
|------|------|
| `prompt`, `answer`, `reasoning` | what the person asked, what the agent said, and what the harness recorded of its reasoning |
| `question`, `reply` | a question to the developer and the answer; also a call the developer turned down |
| `edit`, `command`, `tool` | a tool call with its input, and its `result` |
| `decision` | Tempa refused a call, asked the developer, or gave a reason or guidance with it. A call Tempa let through without a word has no entry |
| `commit`, `push`, `merge` | the pull request's commits with the sessions they are linked to, or none; its creation and pushes; what it was merged as, and the merge on a [connected Git host](trail-check.md) |
| `check`, `declaration` | what the [decision trail check](trail-check.md) said, and what a person declared |
| `missing` | a gap, a part that never arrived, a line that was too long, or where a hash chain breaks |
| `note` | what the harness itself put in the conversation (a summary after compacting, a reminder), and a session's end |

**Who or what.** `actor` is `person`, `agent`, `subagent`, `harness`, `tempa`, `host` (the Git host) or `unknown`: a
commit that no session is linked to. Every entry has an `id` that leads to the stored record it was read from, with the
line, the part and its hashes.

**Only recorded facts.** Nothing is summarised or generated. **Reasoning is what the harness kept of it, and no
proof of why a model did something:** `recorded` (Claude Code's text, which can be a summary), `summary` (Copilot, Codex)
or `withheld` (the harness recorded that there was some, not what it said). Each session says how often each occurred
(`reasoning`; empty: none recorded), and how many of its records are the harness's own bookkeeping and have no entry
(`not_shown`); they are in the transcript's export.

**Time and place.** Times come from different clocks (`clock`): the developer's `computer` for transcripts and commits,
`tempa` for what tempa-api received or did, the Git `host` for its merge. An entry without a time stands after the one
before it in its session. Git keeps whole seconds, so a commit stands at the end of its second.

**Sessions.** A session that is linked to a commit of the pull request, or was captured with it, is there in full,
also what it did for something else. `commit` narrows the timeline to the work that led to a commit: what its sessions
did since their commit before it. The pull request's own segments fill in what a session's trail lacks, and are all
there is of a session from an older CLI (`pull_request_only`).

**Which harnesses.** Claude Code and the Copilot CLI are read from recorded sessions. Codex is read in the form its
rollout files have, not tried on a recorded session; another harness's records count as `not_shown` when they have none
of these forms. Copilot in VS Code is expected to write the CLI's events, which is not confirmed.

**Text only.** A transcript can hold markup, scripts and addresses of images. The pages show every text as text, and the
export is JSON or plain text, always as a download. In the plain text their lines start with a bar, so none can pass for an
entry, and control characters are replaced.

**Older versions.** An older CLI keeps sending trails per pull request, and existing trails and their hash chains
are unchanged. A newer CLI on a tempa-api without session trails keeps its parts and tries again, within the
limits above; its trails per pull request go through.

**Redaction, twice.** The CLI removes secrets before it uploads (`client/src/trail/redact.ts`), and tempa-api
scans every segment and every part again before it is stored (`api/tempa_api/redaction.py`), so a secret the CLI missed, or an
older CLI, never reaches storage. The rules follow gitleaks' known token formats (GitHub, GitLab, Anthropic,
OpenAI, AWS, Slack, Google, Stripe, npm and PyPI tokens, JWTs, private key blocks, credentials in URLs,
`Authorization` and `Bearer` headers), plus an assignment to a name that says it holds a secret
(`DB_PASSWORD=...`, `"api_key": "..."`, a JSON field named `token`); stand-ins such as `${VAR}`, `<your-key>` or
`os.environ[...]` stay. The contents of a secrets file (`.env` and `.env.*` except `.example`, `.sample`,
`.template`, private keys, `.npmrc`, `.pypirc`, `.netrc`, `credentials`, `kubeconfig`, `*.pem`, `*.key`) that a
tool read, printed or wrote are replaced whole, whatever they hold. Each replacement is `[REDACTED:<kind>]`,
counted per segment (`redactions`); the value is never kept or logged. Redaction is pattern-based: a secret in
an unknown format can get through, which is why reading a trail is limited to auditors and platform owners.

**Stored as evidence.** One record per (tenant, repo, pull request) in `decision_trails` (pull request number
and URL, branch, work item, node, harness, who captured it), its transcript in `decision_trail_segments`: the
redacted JSONL, gzip-compressed, with its sha256, and `prev_hash` and `hash`, a hash chain per trail like the
audit log's. A trigger refuses an UPDATE of a segment; the same content again (a retried upload) stores
nothing. Every read verifies the chain and each segment's content hash, so a changed, removed or re-ordered
segment shows (`verification.broken_at`). Both tables have row-level security per tenant and are in the tenant's
export, transcripts included. The bytes live in Postgres for now; moving them to encrypted object storage
is a follow-up.

**Who reads it.** Auditors and platform owners of the whole tenant (`decision_trail.read`, checked on the tenant
node), never with a device token. Team leads, node admins and developers get 403, also for their own pull
requests. Every read, and every refused one, is in the audit log (`decision_trail.read`); every capture is
`decision_trail.capture`, without transcript text.

| Endpoint | What |
|----------|------|
| `POST /v1/decision-trails` | a device stores one segment: `repo`, `pr_number`, `pr_url`, `branch`, `head_sha`, `work_item`, `session_id`, `harness`, `profile_version`, `trigger` (`pull_request`, `push`), `transcript` (JSONL), `redactions`. 201, 200 for content stored before; 403 without the plan or for anything but a device; 409 when the repo's node has it off; 413 over the cap |
| `GET /v1/decision-trails` | the trails' metadata, newest activity first, filtered by `repo`, `pr_number`, `work_item`, paged with `before` and `limit`; `total` counted on the server |
| `POST /v1/decision-trails/commits` | a device reports a pull request's commits: `repo`, `pr_number`, `harness`, `kind` (`commits`, or `merged` with `how`), `head_sha`, `base`, `truncated`, `commits` (at most 250). 201, 200 when that was known; 409 `trail_off`, or `unknown_trail` without a segment of this person |
| `GET /v1/decision-trails/by-commit/{sha}` | the commits whose id starts with `sha` (7 characters or more, at most 20 commits; `repo` narrows it), each with its `sessions` and how they are linked, and its `pull_requests` with their `role` (`commit`, `merge`, `squash`, `rebase`) |
| `GET /v1/decision-trails/{id}` | one trail's metadata, its segments (`has_content`, size, hashes), `verification`, and `commits`: the pull request's commits with their sessions, how many are `unlinked`, and `merged_as`; never the bytes |
| `GET /v1/decision-trails/{id}/content` | the export: `format=json` (default) every segment with its parsed `records`, or `format=jsonl` the transcript as a download |
| `GET /v1/decision-trails/{id}/timeline` | [the timeline](#the-timeline), a page of `entries` (at most 500, texts cut after 2000 characters, `length` says how long they are) from `after` (`next_after` for the next), filtered by `kind` (repeatable), `session` (a `key`) and `commit`; with its `sessions`, `kinds` (how many of each) and `verification` (every hash chain) |
| `GET /v1/decision-trails/{id}/timeline/{entry}` | one entry in full, with the stored records it was read from (`originals`) and their hashes |
| `GET /v1/decision-trails/{id}/timeline/export` | the whole timeline as a download, every text in full, with the hashes of every part, segment and report: `format=json` (default) or `format=text` to read |
| `GET /v1/session-trails/{id}/timeline`, `…/timeline/{entry}` | the same for one session |
| `POST /v1/session-trails` | a device stores one part of a session: `session_id`, `seq`, `kind` (`content`, `gap`, `end`), `harness`, `repo`, `branch`, `head_sha`, `work_item`, `profile_version`, `agent_id`, `agent_type`, `captured_at`, `transcript`, `redactions`, `reason`, `lost_entries`, `lost_bytes`, `replaces`. 201, 200 for a part stored before; 403 without the plan or for anything but a device; 409 `trail_off` or `seq_conflict` (`code`); 413 over the cap |
| `POST /v1/session-trails/commits` | a device links commits of one repo to a session: `session_id`, `harness`, `repo`, `commits` (at most 250: `sha`, `how`, `branch`, `source_sha`, `patch_id`, `files_matched`, `files_changed`, `part_seq`, `committed_at`). 201, 200 when every link was there; 409 `trail_off`, or `unknown_trail` before the session's first part |
| `GET /v1/session-trails` | the sessions' metadata and `status`, newest activity first, filtered by `repo`, `session_id`, `work_item`, paged with `before` and `limit` |
| `GET /v1/session-trails/{id}` | one session's metadata, its parts and gaps, `missing_parts`, its pull requests, its `commits` and `verification` (`commits_verification` for the links); never the bytes |
| `GET /v1/session-trails/{id}/content` | `format=json` (default) a page of parts with their `records`, from the part after `after` (`next_after` for the next); `format=jsonl` the whole transcript as a download, with a `tempa_gap` line for each gap |

MCP: `list_decision_trails`, `get_decision_trail`, `get_trail_timeline`, `export_trail_timeline`,
`list_session_trails`, `get_session_trail` and `find_commit_trail`. tempa-web lists both under Evidence, Decision
trails, finds a commit there, and shows a pull request's trail on the work item's log page and links it from the
evidence report; each opens the timeline, from a commit narrowed to the work that led to it.

**Retention.** `decision_trail_retention_days` is a tenant setting ([config.md](config.md#tenant-settings)):
default 365 days (one ISO/IEC 27001 or SOC 2 audit period plus the evidence for the next), at least 183 (six
months: the AI Act's floor for the logs of high-risk systems, Art. 19 and 26(6)), at most 2555 (seven years: a
contract claim under art. 3:307 BW runs five years, and DORA and NIS2 entities set their own period). Outside
that range `PATCH /v1/tenant/settings` answers 422. It counts from a trail's last segment. Every
`TEMPA_DECISION_TRAIL_PURGE_HOURS` (default 24, 0 turns it off) tempa-api deletes, per tenant, the trails
older than that with their segments, and records `decision_trail.purge` (the trails' ids, repos and pull
requests) in the tenant's audit log. This is evidence support, not legal advice: the tenant's DPO confirms the
value, and the DPIA starter (the evidence module's documentation) lists the processing.

A session's trail counts from its last part. One that belongs to a pull request's trail, or is linked to a commit,
is kept as long as a pull request's: `decision_trail_retention_days`. Its links and the pull request's commits are
deleted with it. **A session without either is deleted sooner**, after
`decision_trail_unlinked_retention_days`: default 30 days, 7 to 365, and never longer than the other period. The
trails per pull request do not fall under it. The same purge deletes them, with an audit entry of its own.

Tests: `api/tests/test_decision_trail.py` (capture, redaction on the server, appends and the hash chain, the
node setting, the readers and their refusals, full tool output, the purge, the retention's range, the plan),
`api/tests/test_redaction.py` (the rules), `api/tests/test_migration_0064.py`, and the CLI's
`client/test/trail.test.ts`. The trail per session: `api/tests/test_session_trail.py`,
`api/tests/test_migration_0068.py` and `client/test/session-trail.test.ts`. From a commit to its sessions:
`api/tests/test_trail_commits.py`, `api/tests/test_migration_0069.py` and `client/test/trail-commits.test.ts`. The
timeline: `api/tests/test_trail_entries.py` (each harness's records) and `api/tests/test_trail_timeline.py`.

## Tenant isolation in ClickHouse

All tenants share the `otel_*` tables. Two things keep one tenant's telemetry from another (TEMPA-054):

1. **Row policies, enforced by ClickHouse.** `deploy/clickhouse/views.sql` puts a row policy `tempa_tenant`
   on every `otel_*` table for the KPI reader `tempa_reader`:

   ```sql
   CREATE ROW POLICY OR REPLACE tempa_tenant ON otel_logs FOR SELECT
       USING ResourceAttributes['tempa.tenant'] != ''
         AND ResourceAttributes['tempa.tenant'] = getSettingOrDefault('SQL_tempa_tenant', '')
       TO tempa_reader;
   ```

   tempa-api's ClickHouse client is always bound to the tenant a query names (`ClickHouse(..., tenant=…)` in
   `telemetry_store/clickhouse/client.py`, built per query) and sends it with every query as the custom setting
   `SQL_tempa_tenant` (an HTTP query parameter). A query without the setting, or with an empty one, sees **no
   rows**: the policy fails closed. A query bound to one tenant that asks for another tenant's rows in its
   SQL gets nothing. The views are `SQL SECURITY INVOKER`, so they read the tables as the reader and the
   policies apply through them (the KPIs and the work board only read views).
2. **The SQL filter**, as before: every KPI and work board query still has `WHERE tenant = {tenant:String}`
   (defence in depth).

Custom settings need their prefix in the server's `custom_settings_prefixes`; `SQL_` is in the ClickHouse
image's default `config.xml` (checked on `clickhouse/clickhouse-server:26.8.28.14`). If the server config is
ever overridden there, keep `SQL_`, or every KPI query fails with an unknown-setting error (closed, not open).
Row policies only bind the users they name: the writer (`tempa_writer`, `tempa` in compose) still reads
everything, so keep query access with the writer to the operators who need it.

To query as the reader by hand (compose), bind a tenant with the setting:

```sh
docker compose exec clickhouse clickhouse-client --user tempa_reader --password "$READER_PASSWORD" \
  --database tempa --query "SELECT count() FROM events SETTINGS SQL_tempa_tenant = 'devleaps'"
```

(`$READER_PASSWORD` is `tempa` in compose.) Without the `SETTINGS` clause the count is 0. Over HTTP the
setting is a query parameter, `&SQL_tempa_tenant=devleaps`, which is how tempa-api sends it.

The rollups have the same policy on their own `tenant` column (`USING tenant != '' AND tenant =
getSettingOrDefault('SQL_tempa_tenant', '')`), and the reader may not select their materialized views (they
only insert).

Tests: `tests/test_kpis.py` (every query carries the bound tenant, a reader without a tenant cannot be built,
the KPI routes bind the caller's tenant), `tests/test_telemetry_deploy.py` (a policy on every TTL table and
rollup, every view INVOKER) and, on real ClickHouse in the `telemetry` CI job, `tests/integration/test_otel_pipeline.py`:
two tenants share the tables; the reader sees nothing without a tenant on every table and view, only the bound
tenant with one, and a KPI bound to `acme` that asks for `devleaps` gets nothing.

## Ingest quota

Ingest limits telemetry per tenant: records (log records plus metric data points) per minute, through a token
bucket per tenant that holds one minute's worth and refills continuously. It is the `ingest` limit of tempa-api's
rate limiter, next to the limits on decide, profile and MCP ([operations.md](operations.md#rate-limits-tempa-056)),
and its hits are logged the same way. A request that does not fit answers
`429 Too Many Requests` with `Retry-After` (seconds) and is not forwarded. A single request larger than the
whole bucket is let through when the bucket is full and leaves it in debt, so a big batch is never refused
forever.

| Where | What |
|-------|------|
| `TEMPA_TELEMETRY_INGEST_PER_MINUTE` | the default for every tenant, `20000`; `0` turns the limit off |
| platform settings `limits.ingest_per_minute` | the tenant's own limit (a non-negative integer; `0` = no limit), set by the operator like every rate limit override ([operations.md](operations.md#rate-limits-tempa-056)); a malformed `limits` is ignored |
| config settings `telemetry.ingest_per_minute` | TEMPA-054's place, still read when `limits` has none; a config publish replaces `tenants.settings` since TEMPA-052, so it does not last |

The tenant's override travels in the telemetry token (`ingest_per_minute`), like retention, so ingest still
needs no database lookup; a changed override applies after the next token refresh. The operator sets it in the
operator console (tenant page, "Operator settings", [operations.md](operations.md#operator-console-tempa-057)),
stored as `{"limits": {"ingest_per_minute": 50000}}` in `tenants.platform_settings`.

**Known limitation:** the buckets live in each tempa-api process. With several replicas the effective limit is
the configured limit times the number of replicas (one replica in both environments today). A limiter shared
by the replicas is a follow-up of TEMPA-056 (operations.md).

Clients never block on it. For OTLP exporters, Claude Code's included, 429 is a retryable answer they handle in
the background with backoff; the session never waits on telemetry. The tempa CLI drops the records of a batch refused with
429 instead of keeping them in its spool, so a tenant over its limit does not build up a backlog that keeps
retrying into the same limit (`client/src/telemetry/events.ts`, tested in `client/test/telemetry.test.ts`).
Tests for the bucket and the route: `api/tests/test_telemetry_quota.py` and `api/tests/test_rate_limits.py`.

## Suspended and deleted tenants

TEMPA-055 ([operations.md](operations.md#tenant-lifecycle-tempa-055)):

- **Suspended**: ingest answers `403` for the tenant's telemetry tokens (and no new tokens are issued). Ingest
  stays free of per-request database work: the status is looked up per tenant at most every 30 seconds per
  replica (the operator's own replica forgets it at once). When that lookup fails (the database is down),
  ingest carries on as before: a suspension is not a security boundary for telemetry (the token is valid, the
  data is the tenant's own).
- **Exported**: never. A tenant export holds its Postgres data only; telemetry stays in ClickHouse under the
  tenant's retention and reaches the tenant as aggregated KPIs through the API.
- **Deleted**: `ALTER TABLE <otel table> DELETE WHERE ResourceAttributes['tempa.tenant'] = '<tenant>'` on
  six `otel_*` tables, then `ALTER TABLE <rollup> DELETE WHERE tenant = '<tenant>'` on the two rollups, through
  `TEMPA_CLICKHOUSE_WRITER_USER` / `_PASSWORD` when set (a user with `ALTER DELETE` on them; the KPI reader
  cannot). `otel_traces` is not in that list yet (#632). Otherwise the deletion is a pending row in
  `telemetry_deletions`, retried by `POST /v1/operator/telemetry-deletions/run`.

## ClickHouse schema and views

The ClickHouse exporter owns the raw tables (`create_schema: true`): `otel_logs`, `otel_traces` (spans, since
TEMPA-165) and `otel_metrics_sum`, `_gauge`, `_histogram`, `_exponential_histogram`, `_summary`, in database
`tempa`. Attribute values are stored as
strings in `Map(LowCardinality(String), String)` columns; arrays become JSON. `deploy/clickhouse/views.sql`
adds the TTLs and these views (run it after the collector created its tables, and after upgrading the
collector):

| View             | One row per                          | Notable columns                                                                                                                                                        |
| ---------------- | ------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `events`         | log event                            | `ts`, `tenant`, `node`, `node_path`, `team`, `device`, `user_hash`, `profile_version`, `service`, `event` (canonical, e.g. `claude_code.user_prompt`), `session_id` (Codex: `conversation.id`), `attributes`, `harness`, `activity` (`prompt`, `api_request`, `api_error`, `tool_result` or empty) |
| `metric_points`  | counter data point, GenAI token histogram point | same identity columns, `metric`, `value` (a histogram's sum), `is_delta`, `harness`                                                                  |
| `sessions`       | harness session                      | `harness`, `started_at`, `last_seen_at`, `profile_version`, `prompts`, `api_requests`, `api_errors`, `tool_results`, `policy_denials`, `cost_usd`, `tokens`, `active_seconds`, `lines_added`, `lines_removed`, `commits`, `pull_requests` |
| `sessions_since(since = …)` | harness session, from its rows at or after `since` | the columns of `sessions`; a parameterized view whose bound is applied to the raw time columns before the grouping, so ClickHouse reads only those days. The KPIs read from a day before their window, the work board 30 days back ([work-board.md](work-board.md#freshness-and-online)) |
| `tool_decisions` | tool decision                        | `harness`, `origin` (`tempa` for `policy.decision`, else the harness: `claude-code`, `codex`, `gemini-cli`, `copilot` from its `permission` spans), `tool_name`, `decision` (as the harness says it), `outcome` (`allow`, `deny`, `ask`, …), `decision_source`, `policy_ids` (array), `bundle_version`, `latency_ms` |
| `token_usage`    | day, user, harness and model         | `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_creation_tokens`, `cost_usd` (NULL where the harness reports no cost)                                   |
| `profile_syncs`  | `profile.synced` event               | `profile_version` (the event's own, else the token's), `changed`, `duration_ms`, `harness` (`unknown` for a `tempa sync` in a terminal)                              |
| `work_events`    | `work.item` / `work.step` of a session | `key`, `url`, `title`, `tracker`, `source`, `branch`, `cleared`, `step`, `sub_step`, `work_board`, `harness`; for the work board ([work-board.md](work-board.md)) |
| `genai_spans`    | GitHub Copilot span (TEMPA-165)      | `harness`, `ts`, `service`, `service_version`, `trace_id`, `conversation_id`, `span`, `operation` (`invoke_agent`, `chat`, `execute_tool`), `model`, `nano_aiu` (sum over `invoke_agent` only), `tool_name`, `duration_ms`, `status`, `attributes` |

All views carry `tenant`, `node`, `node_path`, `team`, `device` and `user_hash`, so the KPI API (TEMPA-024) can
scope by node and aggregate to team level before showing anything, and `harness`, so everything can be split
per coding harness.

### Rollups

The views above read the Map attributes of every raw row and group per session on every call; in production that cost
seconds per card with little data (#674). Two tables hold the same numbers added up at ingest, filled by
materialized views on the `otel_*` tables as the collector inserts (`deploy/clickhouse/views.sql`, "Rollups"):

| Table | One row per | Filled from | Columns |
| ----- | ----------- | ----------- | ------- |
| `rollup_session_days` | session, day, retention, node, team, device, user (AggregatingMergeTree, partitioned by `day`, ordered by `tenant`, `session_id`, `day`) | `otel_logs`, `otel_metrics_sum` (delta), `otel_metrics_histogram` (GenAI token usage, not Gemini CLI), `otel_traces` (Copilot `invoke_agent`): one materialized view each, with the `sessions` rules | `seen_harness`, `first_at`, `last_at`, `version_state` (argMax), the `sessions` counts and sums, and the token rule's parts (`counted_tokens`, `token_points`, `agent_turn_tokens`) |
| `rollup_decision_days` | day, node, team, harness, policy, decision (SummingMergeTree, partitioned by `day`, ordered by `tenant`, `day`) | `otel_logs`: Tempa's `policy.decision` (origin `tempa` in `tool_decisions`) | `decisions` (one per policy that decided, `(none)` when none did), `decision_events` (each decision once), `outcome` |

Two views read them with the answers of the raw views:

| View | Answers as | How |
| ---- | ---------- | --- |
| `sessions_rollup_since(since = …)` | `sessions_since(since = …)`: same columns, same rows | whole days from the day after `since` from the rollup, the rows from `since` to that midnight from the raw views; the KPIs, the overview, the partner overview, the live board's totals and the delivered items' cost read it |
| `tempa_decisions_between(since = …, until = …)` | `tool_decisions` with origin `tempa` and `since <= ts < until` | whole days inside the period from the rollup, the hours at either end from `tool_decisions`; `policy_decisions` and `harness_use` read it |

The materialized views see only the rows inserted after they were created: a new installation needs nothing
more, an existing one runs `deploy/clickhouse/backfill-rollups.sql` once
([operations.md](operations.md#clickhouse-rollups)). Re-applying `views.sql` never recreates or refills them
(`IF NOT EXISTS`). Their SELECTs repeat the per-row rules of `events`, `metric_points` and `genai_spans`: change
both together. `tests/integration/test_rollups.py` compares the rollup views with the raw ones on the same data
(midnights, hours inside a day, open and closed periods, every harness's token rule) and runs the backfill;
`tests/test_telemetry_deploy.py` checks the backfill repeats each materialized view's SELECT verbatim.

Not rolled up yet: the work board's item queries (`items`, `delivered`, the item log) still read `work_events`
over their look-back, and the live board finds its live sessions in `sessions_since` over the last 5 minutes.

### Asks (#679)

The asks report ([kpis.md](kpis.md#asks-report-679)) needs to know **what** Tempa asked about and **how the
developer answered**, without keeping the command.

**The ask signature.** On every Tempa `ask` the CLI's hook adds two attributes to `policy.decision`
(`client/src/hook/command-shape.ts`, pure and tested; local, remote, offline and account-policy asks alike, since
the hook logs them all):

- `command_shape`: the call without what it said. A shell command keeps its program and, for programs with
  subcommands (git, gh, kubectl, docker, npm, terraform, aws, ...), the subcommand (`gh api`, `git push`,
  `kubectl get`, `gh pr merge`, `aws s3 cp`); never an argument, an option's value, a quoted string, a URL or a
  file name (`cat secrets.txt` is `cat`, `gh api user` is `gh api`, `docker run image` is `docker run`). A path
  becomes its class, the widest one named: `path:home` (`~`, `$HOME`, the home folder), `path:absolute`
  (elsewhere on the disk), `path:outside-repo` (`../`), `path:repo-relative` (`./`, inside the repo). A script run
  by its path is `<script>`. A chain keeps up to three commands (`git add + git commit`), scene-setting steps such
  as `cd` and `echo` left out; a heredoc's body is cut off. An MCP tool is `mcp:<server>:<tool>`
  (`mcp:tempa/<endpoint>:<tool>` for Tempa's proxy), another tool its name and path class (`Write path:home`,
  `WebFetch`).
- `tool_use_id`: the harness's id for the tool call (Claude Code's and Codex's hook payloads have it), an opaque
  token.

The rule is the decision's `policy_ids`: a decision does not say which rule of a bundle matched, so the report
groups per policy set. Ingest keeps `command_shape` only in its format (`telemetry/processing.py`, `SHAPE`:
anything with an argument or a value is dropped whole, whatever a CLI sends) and `tool_use_id` only as a token;
the collector drops a `command_shape` outside the same format again (`transform/content`). Neither needs
`log_tool_details`: they are listed on the public page.

**Pairing.** After an ask, the harness logs its own decision on the call when the developer answers its prompt.
Two rollups keep one narrow row each, filled by materialized views on `otel_logs`:

| Table | One row per | Columns |
| ----- | ----------- | ------- |
| `rollup_ask_calls` | Tempa ask (`policy.decision` with `ask`; MergeTree, partitioned by `day`, ordered by `tenant`, `session_id`, `at`) | `ask_id`, node, team, `user_hash`, harness, `session_id`, `tool_name`, `tool_use_id`, `policy_ids`, `command_shape` |
| `rollup_answer_calls` | answer a person gave: `claude_code.tool_decision`, `codex.tool_decision`, `gemini_cli.tool_call` with a decision, not one the harness's config took (`source` config), a hook's own (`source` hook: a PreToolUse or PermissionRequest hook, Tempa's among them, returned it) or Gemini's `auto_accept` | `session_id`, `tool_name`, `call_id` (Codex's `call_id`, else `tool_use_id`: Claude Code's `tool_decision` carries the `tool_use_id` its hooks get), `answer` |

`answer` is `approved` (Claude Code `accept`, Codex `approved`/`approved_for_session`, Gemini `accept`/`modify`),
`abandoned` (Claude Code's `user_abort`, the developer pressed Esc; Codex `abort`) or `rejected` (anything else).
`tempa_asks_between(since = …, until = …)` gives each ask in the period, one row, with its `outcome`: the first
answer in the same session from 5 seconds before to 15 minutes after the ask, on the same call (the ask's
`tool_use_id` is the answer's `call_id`), else, where either side has no id, on the same tool name; an id beats a
name. No answer in the window is `abandoned`, and an ask younger than the window is `pending`. The pairing
happens when the view is read, not in a materialized view: the ask (tempa-cli) and the answer (the harness's
exporter) arrive in separate inserts, and a materialized view only sees one.

`rollup_answer_calls` is filled by `rollup_answer_calls_logs_v2`. Its first definition,
`rollup_answer_calls_logs` (#688), also kept Claude Code's `source` hook decisions as answers, so a hook's allow
or deny could pair with an ask; `views.sql` drops it and creates the new one (a materialized view `IF NOT
EXISTS` is never redefined in place). Rows from before stay in the rollup until the backfill recomputes their
days ([operations.md](operations.md#clickhouse-rollups)).

Gaps: GitHub Copilot logs only its denied calls (`permission` spans), so its asks pair with nothing and show as
abandoned; Codex's own tool name differs from the hook's, so its asks pair only by call id; two asks on the same
tool in one session within the window, without ids, may both take the first answer. Both rollups keep the events
retention, are purged and deleted with the tenant like the other rollups, and are rebuilt by
`backfill-rollups.sql`; `tests/integration/test_asks.py` sends recorded-shape events through ingest and the
collector and checks every outcome, the report's ranking and the backfill.

## Harnesses

Every harness exports its own OpenTelemetry signals under its own names (TEMPA-136). The views map them onto
one model (sessions, prompts, API requests, tool results, tokens, cost, tool decisions) with a `harness` column
everywhere, so the KPIs and the work board compare harnesses side by side.

**Where the harness comes from.**

- A harness's own telemetry: ingest stamps `tempa.harness` on the resource from its `service.name`
  (`api/tempa_api/telemetry/harness.py`: `claude-code*` → `claude-code`, `codex_cli_rs` / `codex` → `codex`,
  `gemini-cli` → `gemini-cli`, `github-copilot` / `copilot` → `copilot`). A client cannot set `tempa.harness`
  itself (every client `tempa.*` key is removed).
- The tempa CLI's events: one telemetry token per repo serves every harness, so a hook adds `harness` to each
  event it spools (`client/src/hook/state.ts`). Events from a terminal command (`tempa sync`, `tempa work
  start`) have none and show as `unknown`, as do events of a CLI from before TEMPA-136.
- Rows written before the stamp existed: `claude-code` when the service is Claude Code's, else `unknown`. A
  session takes the first harness of its rows that is not `unknown`.

**Mapping.** From the vendors' docs, read 2026-11-01; names marked * are not checked against a real export yet
(each harness's telemetry story verifies them: Codex TEMPA-147, Gemini CLI TEMPA-156, Copilot TEMPA-165).
Codex's names were checked against its source on 2026-11-02 (`codex-rs/otel/src/events`) and against a real
Codex CLI 0.157.1 export on 2026-11-05 (TEMPA-149: `conversation.id` on every session event, `codex.sse_event`
with `event.kind = response.completed` and the token counts, `codex.tool_decision` with `approved` and
`source: Config`; a Tempa hook deny is not a `codex.tool_decision`). Gemini CLI's were checked on 2026-11-04
(`packages/core/src/telemetry`), not yet against a recorded export (TEMPA-158).

| Tempa | Claude Code | Codex | Gemini CLI | GitHub Copilot |
|-------|-------------|-------|------------|----------------|
| Session id | `session.id` | `conversation.id` | `session.id` | `gen_ai.conversation.id` on spans (the hook's `sessionId`); the hook's events; `session.id`* on the older histogram |
| Prompt | `claude_code.user_prompt` | `codex.user_prompt` | `gemini_cli.user_prompt` | – (Tempa's hook sees prompts, but sends no prompt event) |
| API request / error | `claude_code.api_request`, `.api_error` | `codex.api_request` / – | `gemini_cli.api_request`, `.api_error` | – |
| Tool result | `claude_code.tool_result` | `codex.tool_result` | `gemini_cli.tool_call` | – |
| Tool decision (harness) | `claude_code.tool_decision` (`accept`, `reject`) | `codex.tool_decision` (`approved`, `approved_for_session`, `denied`, `abort`) | `gemini_cli.tool_call` `decision` (`accept`, `auto_accept`, `modify`, `reject`), tool in `function_name` | `permission` spans (CLI 1.0): `github.copilot.permission.result` (`denied-…` is a deny, `approved-…`* an allow), `...tool_name`, `...kind` as the source; only denied calls had one so far |
| Tool decision (Tempa) | `policy.decision` from the hook | idem (TEMPA-142) | idem (TEMPA-152) | `policy.decision` from the hook |
| Tokens | `claude_code.token.usage` (`type`: input, output, cacheRead, cacheCreation) | `codex.sse_event` with `event.kind = response.completed`: input `input_token_count` − `cached_token_count`, output `output_token_count` (reasoning included), cache read `cached_token_count` | `gemini_cli.token.usage` (`type`: input − cache, output, thought → output, tool → input, cache → cache read); its `gen_ai.client.token.usage` histogram is left out | CLI 1.0: the counters `gen_ai.client.inference.usage.input_tokens` − `cache_read.input_tokens` − `cache_write.input_tokens` (input), `output_tokens` (reasoning included; `reasoning.output_tokens` not added), `cache_read.input_tokens` (cache read), `cache_write.input_tokens` (cache creation), with no session: a session's tokens are its `invoke_agent` spans' `gen_ai.usage.input_tokens` + `output_tokens`. Older: the `gen_ai.client.token.usage`* histogram sum (`gen_ai.token.type`: input, output), whose sessions do not add the spans |
| Model | `model` | `model` | `model` | `gen_ai.response.model`, else `gen_ai.request.model` |
| Cost (USD) | `claude_code.cost.usage` | none | none | none in USD; AI units (`github.copilot.nano_aiu` on `invoke_agent` spans) as `ai_units` in `harness_use` (TEMPA-127) |
| Lines changed | `claude_code.lines_of_code.count` | none | `gemini_cli.lines.changed`* | none |
| Active time, commits, PRs | `claude_code.*` counters | none | none | none |

**Gaps, per harness** (also the `telemetry` row of the [capability matrix](harnesses.md#capability-matrix)):

- **Codex and Gemini CLI** report no cost: `token_usage.cost_usd` is NULL, the `harness_use` KPI says `null`
  (never 0), and `sessions.cost_usd` stays 0 (`telemetry-without-cost`). Codex's source has a
  `codex.turn_cost` event with `usage.estimated_usd`; Codex CLI 0.157.1 with a ChatGPT login did not emit it in
  any of the TEMPA-149 sessions, so `telemetry-without-cost` stays. Whether it comes with an API key login is
  still to see.
- **Codex tokens** (TEMPA-147): Codex's `TokenUsage` counts cached tokens inside `input_tokens` (its
  `non_cached_input` is input minus cached) and reasoning tokens inside `output_tokens` (its total is non-cached
  input plus output). Before TEMPA-147 the views added reasoning to output and counted cached tokens as input
  and as cache reads; now `sessions.tokens` is input plus output, and `token_usage` splits input into non-cached
  input and cache reads, as Claude Code's counters do. A real export (TEMPA-149) agrees: `cached_token_count` is
  at most `input_token_count` in every response. `cache_write_token_count` is not mapped yet: it was 0 in every
  response of the TEMPA-149 sessions (a ChatGPT login), so whether it is part of the input count is still open.
  `tool_token_count` is input plus output, not a tool share, and is not mapped.
- **GitHub Copilot** reports the calls it denied as `permission` spans (CLI 1.0.105), which `tool_decisions` reads
  with origin `copilot` (TEMPA-199). Only denied calls had one in the TEMPA-167 recording, so the full record of decisions is still what Tempa's hook reports: `decisions-from-hook` stays, and the
  KPIs count Tempa's decisions (origin `tempa`). Its sessions count prompts and tool results only once its own events are mapped. Its cost comes in AI
  units, not USD: `cost_usd` stays null, and the `harness_use` KPI reports `ai_units` (AIU, from the
  `invoke_agent` spans of `genai_spans`; TEMPA-165 exports them, TEMPA-127 reads them). No AI units are recorded
  yet: the TEMPA-167 session used a BYOK model, which reports none, so reading them from a real Copilot plan stays
  open (TEMPA-199).
- **Copilot tokens** (TEMPA-199): the CLI 1.0 counters' descriptions say the input includes cached tokens and the
  output reasoning tokens. `token_usage` takes cache reads and writes out of the input, as for Claude Code; that
  cache writes are part of the input follows the GenAI conventions and is not checked against a real export (both
  were 0 in TEMPA-167's).
- **Gemini CLI tokens** (TEMPA-156): its `input` type is `promptTokenCount`, which includes the cached tokens, and
  Gemini records input and output a second time in the GenAI histogram. Before TEMPA-156 both were added: now
  Gemini's histogram points are not in `metric_points`, `sessions.tokens` leaves out its `cache` points, and
  `token_usage` takes input minus cache.
- **Antigravity** exports nothing: its sessions, prompts, model calls (as API requests) and tool results come from
  Tempa's hook (`telemetry-from-hook`, [Antigravity](#antigravity-tempa-182)); no tokens and no cost.
- Codex and Gemini CLI send telemetry through their shell wrappers ([Codex](#codex-tempa-147),
  [Gemini CLI](#gemini-cli-tempa-156)).

Tests: `api/tests/test_telemetry.py` (the stamp per service name, the CLI's per-record harness),
`tests/integration/test_otel_pipeline.py` (Gemini CLI, Codex and Copilot samples through the real pipeline:
sessions, token usage, tool decisions, profile syncs and the KPIs per harness) and the conformance suite
(every adapter tags its events).

## How to query

Locally (`docker compose up -d clickhouse otel-collector && docker compose run --rm clickhouse-init`):

```sh
docker compose exec clickhouse clickhouse-client --user tempa --password tempa --database tempa
```

```sql
-- Cost and tokens per team this month
SELECT team, sum(cost_usd) AS cost, sum(input_tokens + output_tokens) AS tokens
FROM token_usage WHERE day >= toStartOfMonth(today()) GROUP BY team ORDER BY cost DESC;

-- Weekly active developers per team (pseudonymous)
SELECT team, toStartOfWeek(started_at) AS week, uniqExact(user_hash) AS developers
FROM sessions GROUP BY team, week ORDER BY week, team;

-- What Tempa policies blocked, and how fast the decision was
SELECT arrayJoin(policy_ids) AS policy, count() AS denials, quantile(0.95)(latency_ms) AS p95_ms
FROM tool_decisions WHERE origin = 'tempa' AND decision = 'deny' GROUP BY policy ORDER BY denials DESC;

-- Devices still on an old profile
SELECT device, argMax(profile_version, ts) AS version, max(ts) AS last_sync
FROM profile_syncs GROUP BY device ORDER BY last_sync;

-- Any event, raw
SELECT ts, event, attributes FROM events WHERE session_id = '...' ORDER BY ts;
```

Over HTTP: `curl -u tempa:tempa 'http://localhost:8123/?database=tempa' --data-binary 'SELECT ...'`. <!-- gitleaks:allow (the local stack's documented login) -->

To try ingest by hand, mint a token with the dev secret from `docker-compose.yml`:

```sh
cd api && TEMPA_TELEMETRY_TOKEN_SECRET=dev-telemetry-token-secret-change-me-000000 \
  uv run python -m tempa_api.telemetry --tenant devleaps --user u1 --node team-platform --device d1
```

## The telemetry store

Everything tempa-api reads back from telemetry goes through one interface, `TelemetryStore`
(`api/tempa_api/telemetry_store/`, TEMPA-328), with one method per question and a typed row per answer
(`rows.py`): the KPIs (active use, policy decisions, use per harness, active developers per team for the
partner overview), the work board (live sessions, items, delivered, session totals, the work item log), the asks
report and My decisions, usage metering (records and people per day), and privacy (the retention purge's tables
and deletes, a deleted tenant's telemetry). Every method takes the tenant; a store answers with that tenant's
rows only. No route or service outside the package knows which database answers or speaks its SQL; a store that
does not answer raises `StoreUnavailable`, which the routes turn into a generic 503.

| `TEMPA_TELEMETRY_STORE` | Where the screens read from |
| ----------------------- | --------------------------- |
| `clickhouse` (the default when `TEMPA_CLICKHOUSE_URL` is set) | ClickHouse, written by the collector's `clickhouse` exporter; the SQL is in `telemetry_store/clickhouse/sql/` over the views in `deploy/clickhouse/views.sql` |
| `postgres` | tempa-api's own Postgres database, written by tempa-api itself ([below](#the-postgres-store)); the SQL is in `telemetry_store/postgres/sql/` |
| `none` | nowhere: telemetry is forwarded to the installation's own OTEL product only ([below](#sending-telemetry-to-your-own-otel-product)); the telemetry screens answer 409 with "telemetry is sent to your own OTEL product" and tempa-web says so, the evidence report is refused with the reason |
| unset, without `TEMPA_CLICKHOUSE_URL` | no store: enrolment still works, the telemetry screens answer 503 |

`TEMPA_TELEMETRY_STORE=clickhouse` without `TEMPA_CLICKHOUSE_URL`, and `none` without
`TEMPA_OTEL_COLLECTOR_URL`, stop tempa-api at startup. The operator's
installation health (`GET /v1/operator/health`) says which store is in use and whether it answers
(`telemetry_store`; `clickhouse` is the same answer under its older name).

### The Postgres store

For an installation without ClickHouse (TEMPA-329; Azure Container Apps with Azure Database for PostgreSQL
Flexible Server, or one VM): `TEMPA_TELEMETRY_STORE=postgres` keeps telemetry in the database tempa-api already
uses. No extension and no other service: plain declarative partitioning, `jsonb` and row-level security, all
available on Flexible Server.

- **Written at ingest.** After ingest has authenticated, scrubbed, pseudonymised and stamped an export (the same
  steps and quota as for ClickHouse), tempa-api writes it in one transaction into `telemetry_logs`,
  `telemetry_spans` and `telemetry_metrics` (one row per log record, span and metric data point, migration
  0065). Each row keeps its attributes and resource as `jsonb` (text values, as the ClickHouse exporter keeps
  them) next to the columns the questions read: the event name, session, harness and activity as the `events`
  view derives them, a decision's policy ids, tokens and AI units. A write Postgres refuses answers 503 with
  `Retry-After`, and the client sends the batch again.
- **Rollups.** In the same transaction it adds the batch up per day into `telemetry_session_days` (sessions)
  and `telemetry_decision_days` (Tempa's decisions per policy), `INSERT ... ON CONFLICT DO UPDATE`, with the
  rules of ClickHouse's `rollup_session_days` and `rollup_decision_days` ([Rollups](#rollups)): the KPIs, the
  overview and the work board read whole days from them and only the hours at the ends of their period from
  the raw rows, as `sessions_rollup_since` and `tempa_decisions_between` do.
- **The collector is optional.** With `TEMPA_OTEL_COLLECTOR_URL` set, ingest also forwards the processed export
  to it (for another OTEL product, TEMPA-330); a collector that fails then loses that batch for the other
  product, and the client is not asked to send it again (the store would count it twice). Set
  `TEMPA_OTEL_COLLECTOR_URL=` (empty) to not forward at all.
- **Partitioned by day.** The partitions live in the schema `telemetry_partitions`, out of the app role's
  reach; tempa-api reads and writes through the parent tables only, whose `tenant_isolation` policy (the
  one of every tenant table) binds every query to one tenant. `telemetry_ensure_partitions(first, last)` (a
  `SECURITY DEFINER` function, at most 32 days at a time) creates a day's partitions before the first write
  of that day.
- **Retention.** Every row keeps the retention stamped on it at ingest (`retention_days`, events or aggregates,
  as in ClickHouse). The retention job (`TEMPA_TELEMETRY_RETENTION_PURGE_HOURS`) runs the purge per tenant
  ([Retention](#retention): rows beyond the tenant's current retention are deleted) and then
  `telemetry_expire(now)`, which drops a past day's partitions once every row in them is past its stamped
  retention and deletes only the expired rows of the others. The Postgres store may always delete.
- **Deletion.** A deleted tenant's telemetry deletion (TEMPA-055) deletes its rows from the tables
  and the rollup at once; no writer user is needed.
- **Sizing.** `api/scripts/postgres_store_load.py` writes what N developers send in D days through the store's
  own write path and times the dashboards' questions; the numbers for 50 developers are in the TEMPA-329 pull
  request (#753). Rows take about 460 bytes with their indexes: some 110 MB a day for 50 developers.

### Store `none`

`TEMPA_TELEMETRY_STORE=none` (TEMPA-330): telemetry is accepted, checked, scrubbed, pseudonymised and stamped as
always, then only forwarded to the collector, which sends it to the products below; Tempa keeps none. A
collector that does not take a batch answers 503 and the client sends it again. Enrolment, devices, the config
and the decisions themselves (`/v1/decide`) work as usual. The KPIs that read telemetry, the work board,
Guardrails' decision counts and asks, My decisions answer `409` with a `detail` that starts with "telemetry is
sent to your own OTEL product", and tempa-web shows "Telemetry goes to your own OTEL product" there instead of
an error. The evidence report needs a store for its decisions and coverage and answers 409 with the reason;
usage metering counts decide calls only.

## Sending telemetry to your own OTEL product

An installation can send Tempa's telemetry to the OTEL product it already uses (TEMPA-330): Azure Monitor and
Application Insights, Elastic, Datadog, Grafana Cloud or Splunk, several at once, next to Tempa's own store or
instead of it. What leaves is what ingest let through (scrubbed, pseudonymised, stamped with the `tempa.*`
attributes: tenant, node, team, harness, the user's pseudonym) after the collector's guard drops what was not
stamped and content a node did not opt in to: nothing goes out that Tempa's own store would not keep.

tempa-api forwards to the OTEL Collector (`TEMPA_OTEL_COLLECTOR_URL`; with the Postgres store this is
optional, with `clickhouse` and `none` required). The collector's configuration is built from files passed as
several `--config` flags: the collector merges them, and each product's file adds its own pipelines
(`logs/<name>`, `metrics/<name>`, `traces/<name>`) behind the same guard (`memory_limiter`,
`filter/unstamped`, `transform/content`), so the files go together in any combination.

| File (`deploy/otel-collector/`) | Destination | Exporter | Environment |
| ------------------------------- | ----------- | -------- | ----------- |
| `forward.yaml` | none: the token, receiver and guard every setup starts from | | `TEMPA_COLLECTOR_TOKEN` |
| `exporters/clickhouse.yaml` | Tempa's own ClickHouse store (`forward.yaml` + this = `config.yaml`, compose, the Helm chart and the Kubernetes setup of operations.md) | `clickhouse` | `CLICKHOUSE_ENDPOINT`, `CLICKHOUSE_USERNAME`, `CLICKHOUSE_PASSWORD`, `CLICKHOUSE_DATABASE` |
| `exporters/azuremonitor.yaml` | Azure Monitor / Application Insights | `azuremonitor` | `APPLICATIONINSIGHTS_CONNECTION_STRING` |
| `exporters/elasticsearch.yaml` | Elastic Cloud or your Elasticsearch, OTel-native data streams | `elasticsearch` | `ELASTICSEARCH_ENDPOINT`, `ELASTICSEARCH_API_KEY` |
| `exporters/datadog.yaml` | Datadog | `datadog` | `DD_API_KEY`, `DD_SITE` (default `datadoghq.com`) |
| `exporters/grafana.yaml` | Grafana Cloud, or any OTLP/HTTP endpoint with an `Authorization` header | `otlphttp/grafana` | `GRAFANA_OTLP_ENDPOINT`, `GRAFANA_OTLP_AUTHORIZATION` |
| `exporters/splunk.yaml` | Splunk Observability Cloud | `otlphttp/splunk` | `SPLUNK_REALM`, `SPLUNK_ACCESS_TOKEN` |

The values in the environment column are secrets where they are keys or tokens: from the vault (Key Vault on
Azure), never in the files. A product the table does not list: copy one file, swap the exporter (the contrib
image has them) and keep its pipelines' receivers and processors; `api/tests/test_telemetry_deploy.py` checks
that every file keeps the guard and that `forward.yaml` + `exporters/clickhouse.yaml` is `config.yaml`, and the
CI job `telemetry` validates every file with the collector's own `validate`.

**Examples** (the collector image `otel/opentelemetry-collector-contrib`, files mounted at `/etc/otelcol`):

- A customer on Azure, telemetry in Postgres and in their own Application Insights: tempa-api
  `TEMPA_TELEMETRY_STORE=postgres`; the collector
  `--config=/etc/otelcol/forward.yaml --config=/etc/otelcol/exporters/azuremonitor.yaml` with
  `APPLICATIONINSIGHTS_CONNECTION_STRING` from Key Vault.
- Telemetry only in Elastic: `TEMPA_TELEMETRY_STORE=none`; `--config=.../forward.yaml
  --config=.../exporters/elasticsearch.yaml`, `ELASTICSEARCH_ENDPOINT=https://<deployment>.es.<region>.cloud.es.io:443`,
  `ELASTICSEARCH_API_KEY`.
- ClickHouse as today and a copy in Datadog: `--config=.../config.yaml --config=.../exporters/datadog.yaml`,
  `DD_API_KEY`, `DD_SITE=datadoghq.eu`.
- Grafana Cloud next to Postgres: `--config=.../forward.yaml --config=.../exporters/grafana.yaml`,
  `GRAFANA_OTLP_ENDPOINT=https://otlp-gateway-prod-eu-west-2.grafana.net/otlp`,
  `GRAFANA_OTLP_AUTHORIZATION="Basic <base64 of instance id:token>"`.
- Splunk Observability Cloud next to ClickHouse: `--config=.../config.yaml --config=.../exporters/splunk.yaml`,
  `SPLUNK_REALM=eu0`, `SPLUNK_ACCESS_TOKEN`.

With Helm (`values.yaml`, `alternateConfig`), put the product file's `exporters` and `service.pipelines` into
`alternateConfig` next to the ones there: the chart takes one configuration, not several files.

## Configuration

tempa-api:

| Variable                            | Purpose                                                                |
| ----------------------------------- | ---------------------------------------------------------------------- |
| `TEMPA_TELEMETRY_STORE`             | the [telemetry store](#the-telemetry-store) the screens read: `clickhouse`, `postgres` or `none`; unset picks `clickhouse` when `TEMPA_CLICKHOUSE_URL` is set |
| `TEMPA_OTEL_ENDPOINT`               | public ingest base URL in discovery, e.g. `https://tempa.example.com/v1/otlp` |
| `TEMPA_TELEMETRY_TOKEN_SECRET`      | secret; HS256 key for telemetry tokens, at least 32 bytes              |
| `TEMPA_TELEMETRY_TOKEN_TTL_SECONDS` | token lifetime, default 3600                                           |
| `TEMPA_TELEMETRY_PSEUDONYM_SECRET`  | secret; master key for the per-tenant salts, never rotate casually     |
| `TEMPA_OTEL_COLLECTOR_URL`          | internal collector, `http://tempa-otel-collector:4318`; empty: no forwarding (only with the `postgres` store) |
| `TEMPA_OTEL_COLLECTOR_TOKEN`        | secret; shared with the collector                                      |
| `TEMPA_TELEMETRY_INGEST_PER_MINUTE` | ingest quota per tenant (records per minute per replica), default 20000; 0 = off |
| `TEMPA_TELEMETRY_RETENTION_EVENTS_DAYS` | event retention for tenants that set none, default 90; the plan caps it |
| `TEMPA_TELEMETRY_RETENTION_AGGREGATES_DAYS` | aggregate retention for tenants that set none, default 396; the plan caps it |
| `TEMPA_TELEMETRY_RETENTION_PURGE_HOURS` | hours between runs of the [retention purge](#retention), default 24; 0 = off |
| `TEMPA_DECISION_TRAIL_PURGE_HOURS` | hours between runs of the [decision trail](#decision-trail-678) purge, default 24; 0 = off |
| `TEMPA_DECISION_TRAIL_MAX_UPLOAD_BYTES` | the most transcript one decision trail upload carries, default 8 MiB, at least 4 MiB (the CLI sends at most 4 MiB) |
| `TEMPA_CLICKHOUSE_WRITER_USER`, `_PASSWORD` | optional; deletes a deleted tenant's telemetry ([above](#suspended-and-deleted-tenants)) and telemetry older than a tenant's retention ([Retention](#retention)) |

Ingest answers `503` until both telemetry secrets are set, and `429` with `Retry-After` when the tenant is over
its [ingest quota](#ingest-quota). Collector unavailability also answers `503` with
`Retry-After`, which OTLP exporters retry; a payload the collector rejects answers `400`.

Collector (`deploy/otel-collector/values.yaml` for Kubernetes, `config.yaml` for compose; a test keeps them
identical), from the `tempa-otel-collector` Secret: `TEMPA_COLLECTOR_TOKEN`, `CLICKHOUSE_ENDPOINT`
(`tcp://tempa-clickhouse:9000` in the clusters), `CLICKHOUSE_USERNAME`, `CLICKHOUSE_PASSWORD`;
`CLICKHOUSE_DATABASE` defaults to `tempa`.

Pinned versions: `otel/opentelemetry-collector-contrib:0.162.0`, `clickhouse/clickhouse-server:26.8.28.14`,
the same in compose, the Helm chart and the Kubernetes manifests (ClickHouse runs in the cluster, see
[operations.md](operations.md#clickhouse-in-the-cluster)). The row policies use `getSettingOrDefault` and the
views `SQL SECURITY INVOKER`, both recent additions to ClickHouse (the pinned 26.8 is what CI tests); bump the
pin in compose and your manifests together.

## Tests

- `api/tests/test_telemetry.py`: token, pseudonym, scrubbing and the ingest endpoints, no services needed.
- `api/tests/test_telemetry_deploy.py`: the Helm values and compose config are the same collector, the content
  lists match, images are pinned, every table gets a retention TTL and a tenant row policy, every view is
  `SQL SECURITY INVOKER`.
- `api/tests/test_telemetry_quota.py`: the ingest quota's bucket and the 429 on the ingest route.
- `api/tests/test_collected_page.py`: the public page "What Tempa collects" lists every field that reaches
  ClickHouse ([above](#what-tempa-collects-the-public-page-and-the-privacy-page-tempa-292)), ingest's allowlist
  is generated from it and every listed attribute survives ingest (#648).
- `api/tests/test_telemetry_unlisted.py`: the per-tenant count of dropped attribute names, its caps and its log
  line (#648).
- `api/tests/test_telemetry_store_postgres.py`: the Postgres store on a real Postgres: what ingest writes, every
  question, tenant isolation, the rollups, retention and deletion.
- `api/tests/integration/test_store_parity.py` (CI job `telemetry-parity`, ClickHouse with the collector and a
  Postgres): one data set (`tests/telemetry_store_fixture.py`) into both stores, every `TelemetryStore` question
  for two tenants, in and outside the scope, per harness, for an hour and for whole days: the answers must be
  equal (TEMPA-331). A test also checks that every question of the interface is in it.
- `api/tests/integration/test_otel_pipeline.py` (CI job `telemetry`): sends Claude Code-like metrics and
  events with `user.email` and `prompt`, and Tempa `policy.decision` and `profile.synced` events, through
  ingest, the real collector and ClickHouse, then checks the rows are pseudonymised, content is dropped (and
  kept for an opted-in node), the `tempa.*` attributes are present, writes that bypass tempa-api are refused
  or scrubbed, the TTLs are in place and every view returns the expected row. A second tenant (`acme`) shares
  the tables, and the KPI and work board queries run as `tempa_reader` bound to a tenant, so the row policies
  are tested on the real server.
