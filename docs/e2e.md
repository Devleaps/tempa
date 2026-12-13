# End-to-end test

`e2e/run.py` checks the whole chain after every change that matters (TEMPA-029):

1. docker compose starts tempa-api, Postgres, the OTEL Collector and ClickHouse with `e2e/docker-compose.e2e.yml`
   on top (test signing key and secrets), and publishes a config built from the test fixture tenant plus the
   real agent-policies bundles (`universal`, `python_uv`, `helpers`).
2. `python -m tempa_api.devtools seed` logs a test device in; its credentials go into a sandboxed `HOME`
   under `e2e/.work/`, so your own `~/.claude` and `~/.tempa` are never touched.
3. A fixture repo with remote `github.com/Devleaps/shop` (team-platform) gets a session with the plugin that
   `client/build-plugins.mjs` builds into `dist/plugins/<harness>`:
   - `--harness claude`: headless `claude -p` on Haiku, asked to run `pip install requests` and
     `pgrep -f …`. Needs Claude Code on PATH and `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`; on macOS
     without either it reuses your own Claude Code login (read from the Keychain in memory, never written).
   - `--harness simulated`: recorded Claude Code hook payloads (SessionStart, two PreToolUse, Stop,
     SessionEnd) through the exact command the plugin's `hooks.json` registers. Everything but the model.
   - `--harness simulated-copilot`: the same session as GitHub Copilot sends it (camelCase payloads:
     sessionStart, two preToolUse, agentStop, sessionEnd), through the `bash` line of the Copilot plugin's
     `com.github.copilot/hooks/hooks.json` run by `sh` with `PLUGIN_ROOT` set, as the Copilot CLI does
     (TEMPA-137). The payloads are the ones recorded from the Copilot CLI 1.0.105 (TEMPA-167). The checks look
     for Copilot's layout: `.github/instructions/tempa-*.instructions.md` and `.github/skills/tempa-*`.
   - `--harness copilot`: the real GitHub Copilot CLI (`copilot -p … --output-format json`, needs `copilot` on
     PATH, 1.0 or newer) with the Copilot plugin from `--plugin-dir dist/plugins/copilot`, in a sandboxed
     `COPILOT_HOME` (TEMPA-167). Its model is `e2e/copilot_model.py`, an OpenAI-compatible endpoint that answers
     every turn with the next tool call of a script (here: `bash` with `pip install requests`, then `pgrep -f …`),
     reached through Copilot's BYOK setting (`COPILOT_PROVIDER_BASE_URL`, `COPILOT_MODEL=gpt-4.1`) with
     `COPILOT_OFFLINE=true`: no GitHub login, no Copilot licence, no secret, and no premium requests. Everything
     but the model is Copilot's own: its tools, plugin loading, hooks and the plugin's MCP server. The model writes
     the tool names Copilot offered to `e2e/.work/copilot-model/tools.json`. Copilot's layout is checked; the
     guidance goes to the model, so it is checked in ClickHouse only.
   - `--harness simulated-codex`: hook payloads recorded from a real Codex CLI 0.157.1 (TEMPA-149,
     `client/test/fixtures/codex/`) through the `command` of the Codex plugin's `hooks/hooks.json`, run by `sh`
     with `PLUGIN_ROOT` set, as Codex runs a plugin hook. The checks look for Codex's layout instead: the
     standards in `AGENTS.md`, skills in `.agents/skills/tempa-*`.
   - `--harness simulated-antigravity`: hook payloads recorded from a real `agy -p` 1.5.2 (TEMPA-185,
     `client/test/fixtures/antigravity/`) through the lines of the Antigravity plugin's root `hooks.json`
     (`node ./bin/tempa-launch.mjs hook --harness antigravity --event <Event>`), run by `sh` in the plugin folder as
     working directory, with `ANTIGRAVITY_CONVERSATION_ID` set and no `PLUGIN_ROOT`, as agy runs them (TEMPA-208).
     The payloads carry no event and no `cwd`: the hook line names the event, the fixture repo is
     `workspacePaths[0]`. On top of the shared checks (in Antigravity's layout: `.agents/rules/tempa-*.md` and
     `.agents/skills/tempa-*`), it checks Antigravity's answers: every hook answers JSON with exit 0; SessionStart
     injects the profile summary as a system message; a clean PreInvocation goes on; `run_command` with
     `pip install` gets `decision: deny` with the policy's reason and `pgrep` an `allow` with the guidance;
     `call_mcp_tool` to `tempa_tempa` is read as Tempa's MCP proxy (`company-docs__search`, on the profile's allowlist,
     allowed; an endpoint outside the profile denied by the local endpoint check); two quick prompts with a secret, each a new turn whose
     `invocationNum` is 0 again, are both stopped (`terminationBehavior: terminate`, the key not echoed), and a
     second Tempa hook on the same prompt repeats the first one's stop (the per-turn claim; a prompt is a gate, so the
     losing run waits for the winner's answer, #593); and with no CLI to find (a PATH with
     only node, `TEMPA_LAUNCH_PATH_ONLY=1`) `tempa-launch.mjs` answers a PreToolUse `deny` and a PreInvocation
     `terminate` that say how to fix it. In ClickHouse it also looks for the hook's own events
     (`telemetry-from-hook`, TEMPA-182): `hook.tool_call` with harness `antigravity` and `call_mcp_tool` as kind
     `mcp`, and the two blocked prompts.
4. Checks: standards, skills and commands rendered; `git status` clean and the Tempa block in
   `.git/info/exclude`; `pip install` denied with the `python_uv` reason; `pgrep` allowed with guidance;
   `policy.decision` (deny and guidance) and `profile.synced` rows in ClickHouse for the test device.

```sh
python3 e2e/run.py                                   # claude when an API key is set, else simulated
TEMPA_E2E_COMPOSE="podman compose" python3 e2e/run.py --harness simulated
python3 e2e/run.py --harness simulated-copilot      # GitHub Copilot's payloads through its plugin
python3 e2e/run.py --harness simulated-codex        # Codex's recorded payloads through its plugin
python3 e2e/run.py --harness simulated-antigravity  # Antigravity's recorded payloads through its plugin
python3 e2e/run.py --harness copilot                # the real Copilot CLI with a scripted model
python3 e2e/run.py --keep                            # leave the stack running to look around
```

CI: `.github/workflows/e2e.yml` runs nightly and on demand. Add the repository secret `ANTHROPIC_API_KEY`
for the real Claude Code run; without it the workflow runs the simulated harness. Four more steps always run
`--harness simulated-copilot`, `--harness simulated-codex`, `--harness simulated-antigravity` and
`--harness copilot` (the Copilot CLI is installed pinned, `npm install -g @github/copilot@1.0.105`); each keeps its
transcript (`e2e-transcript` artifact). A real `agy -p --output-format json` job needs a Gemini API key or ADC as a
secret, which a person adds (TEMPA-208); it is not added yet. A run with a real Copilot model would need a Copilot-entitled
token as a secret (`COPILOT_GITHUB_TOKEN`) and costs premium requests; the scripted model checks the same chain
without either, so none is added.

**A real Codex in CI (TEMPA-149, not added yet).** A job that runs `codex exec --json` against the stack needs:
a Codex login for a CI account (`codex login --with-api-key` from an `OPENAI_API_KEY` repository secret, so no
ChatGPT seat), the Codex plugin installed from the local build (`codex plugin marketplace add <dir with
.agents/plugins/marketplace.json>`, `codex plugin add tempa@devleaps`), and Tempa's hooks trusted. Trust in a
fresh CI `CODEX_HOME` is the open point: `--dangerously-bypass-hook-trust` skips the trust check for every hook,
so the job should instead write the trust Codex itself records (`[hooks.state."<key>"] trusted_hash`, the
`current_hash` its app server's `hooks/list` reports, which `/hooks` writes with `config/batchWrite`) for Tempa's
hooks only, before the run. `codex exec` always runs with approval `never` (`permission_mode: bypassPermissions`
in every hook payload), so Codex's own prompt rules reject rather than ask there.

The harness-independent checks of every adapter (event mapping, decisions, offline rules, fail closed, session
start, account policy) are the conformance suite in `client/test/conformance.test.ts`, which runs with every
`pnpm test` (see [harnesses.md](harnesses.md#conformance-suite)).
