// What each harness can enforce, from the research in the per-harness epics (TEMPA-E14 Codex, TEMPA-E15 Gemini,
// TEMPA-E16 Copilot; research 2026-10-31, to verify when each epic starts). Shown in docs/harnesses.md, which a
// test keeps in line with this file.
import type { HarnessDescriptor } from "./adapter.js";

export const CLAUDE_CODE: HarnessDescriptor = {
  id: "claude-code",
  name: "Claude Code",
  support: "supported",
  epic: "TEMPA-E1",
  failMode: "closed",
  capabilities: {
    standards: { level: "native", how: "`.claude/rules/tempa-*.md` and the SessionStart summary" },
    skills: { level: "native", how: "`.claude/skills/tempa-<name>/SKILL.md`" },
    commands: { level: "native", how: "`.claude/commands/tempa-*.md`" },
    subagents: { level: "native", how: "`.claude/agents/tempa-*.md`" },
    deny: { level: "native", how: "PreToolUse `permissionDecision: deny`; exit 2 and `onFailure: block`" },
    ask: { level: "native", how: "PreToolUse `permissionDecision: ask`" },
    mcp_proxy: { level: "native", how: "the plugin's `.mcp.json` starts `tempa mcp`" },
    telemetry: {
      level: "native",
      how: "OTEL `env` in `~/.claude/settings.json`; tokens, cost, tool decisions",
    },
    lock_down: { level: "native", how: "`managed-settings.json` through MDM" },
  },
};

export const CODEX: HarnessDescriptor = {
  id: "codex",
  name: "Codex",
  support: "supported",
  epic: "TEMPA-E14",
  failMode: "open",
  capabilities: {
    standards: {
      level: "degraded",
      rule: "standards-within-size-cap",
      how: "`AGENTS.md`, 32 KiB combined by default",
    },
    skills: { level: "native", how: "`.agents/skills`" },
    commands: {
      level: "degraded",
      rule: "commands-as-skills",
      how: "custom prompts are deprecated in favour of skills",
    },
    subagents: { level: "native", how: "TOML in `.codex/agents`" },
    deny: {
      level: "native",
      how: "PreToolUse `permissionDecision: deny` or exit 2; other errors and timeouts let the call run",
    },
    ask: {
      level: "degraded",
      rule: "ask-as-deny",
      how: "hooks have no ask; execpolicy `prefix_rules` with `prompt` for shell prefixes (TEMPA-143)",
    },
    mcp_proxy: { level: "native", how: "`[mcp_servers.<name>]` in `config.toml`" },
    telemetry: {
      level: "degraded",
      rule: "telemetry-without-cost",
      how: "`-c otel.*` from the `codex` wrapper (TEMPA-147); `codex.tool_decision` and tokens, no cost",
    },
    lock_down: { level: "native", how: "`requirements.toml` (managed hooks, MCP, marketplaces) through MDM" },
  },
};

export const GEMINI_CLI: HarnessDescriptor = {
  id: "gemini-cli",
  name: "Gemini CLI",
  support: "supported",
  epic: "TEMPA-E15",
  failMode: "open",
  capabilities: {
    standards: { level: "native", how: "`GEMINI.md`, or `AGENTS.md` through `context.fileName`" },
    skills: { level: "native", how: "extension `skills/`" },
    commands: { level: "native", how: "extension `commands/*.toml`" },
    subagents: { level: "native", how: "extension `agents/`" },
    deny: {
      level: "native",
      how: "BeforeTool `decision: deny` or exit 2 with a reason; a timeout, exit 1 or no answer lets the call run",
    },
    ask: {
      level: "native",
      how: "BeforeTool `decision: ask` from v0.36.0; `ask-as-deny` for an older or unknown version",
    },
    mcp_proxy: {
      level: "native",
      how: "extension `mcpServers` (`tempa mcp --harness gemini-cli`); `mcp.allowed` in system settings for locked tenants",
    },
    telemetry: {
      level: "degraded",
      rule: "telemetry-without-cost",
      how: "OTLP through the `gemini` wrapper; `tool_call` events with the decision, no cost; `logPrompts` false",
    },
    lock_down: {
      level: "degraded",
      rule: "lock-down-advisory",
      how: "system settings (hooks, yolo off, `mcp.allowed`) and admin policies through MDM, bypassable with `GEMINI_CLI_SYSTEM_SETTINGS_PATH`",
    },
  },
};

/**
 * Google Antigravity: the `agy` CLI, the App, the IDE and its editor extensions, which share one config folder and
 * one hooks contract (TEMPA-176 spike, 2026-11-05). Supported since the hook adapter (TEMPA-178); session start
 * renders the profile into `.agents/` (TEMPA-180).
 */
export const ANTIGRAVITY: HarnessDescriptor = {
  id: "antigravity",
  name: "Antigravity",
  support: "supported",
  epic: "TEMPA-E17",
  // Recorded on agy 1.5.2 in `-p` (TEMPA-185), against the docs' "fail open": a PreToolUse hook that exits 1 or 2,
  // times out or prints invalid JSON blocks the call; empty output is no opinion.
  failMode: "closed",
  capabilities: {
    standards: {
      level: "native",
      how: "`.agents/rules/tempa-<name>.md` with a `trigger` (`always_on`, or `glob` from `paths`)",
    },
    skills: { level: "native", how: "`.agents/skills/tempa-<name>/`, shared with Codex's render" },
    commands: {
      level: "degraded",
      rule: "commands-as-skills",
      how: "plugins carry no commands and workflows are retired; the CLI offers a skill as `/<name>`",
    },
    subagents: { level: "native", how: "`.agents/agents/tempa-<name>.md`" },
    deny: {
      level: "native",
      how: "PreToolUse `decision: deny` with exit 0, the reason reaches the model; the CLI blocks on a hook that fails (exit 1 or 2, a timeout, invalid JSON)",
    },
    ask: {
      level: "native",
      how: "PreToolUse `force_ask`; `ask-as-deny` headless, where `agy -p` denies a forced ask without the reason and ends the run; `permissions.ask` and `.deny` `command(...)` in the CLI settings",
    },
    mcp_proxy: {
      level: "native",
      how: "the plugin's `mcp_config.json` (`tempa_tempa`, called through `call_mcp_tool`); the repo from the MCP roots Antigravity sends, else the hook's workspace; `mcp(tempa_tempa/*)` allowed in the CLI settings",
    },
    telemetry: {
      level: "degraded",
      rule: "telemetry-from-hook",
      how: "no OTLP export; sessions, turns, decisions and the model from Tempa's hook, no tokens or cost",
    },
    lock_down: {
      level: "degraded",
      rule: "lock-down-advisory",
      how: "user-level files only: a hook group and deny entries an MDM merges per user (`tempa lockdown antigravity`); the Gemini Enterprise MCP allowlist",
    },
  },
};

export const COPILOT: HarnessDescriptor = {
  id: "copilot",
  name: "GitHub Copilot",
  support: "supported",
  epic: "TEMPA-E16",
  failMode: "open-on-timeout",
  capabilities: {
    standards: {
      level: "native",
      how: "`.github/instructions/*.instructions.md` with `applyTo`, `AGENTS.md`",
    },
    skills: { level: "native", how: "`.github/skills`" },
    commands: {
      level: "degraded",
      rule: "commands-as-skills",
      how: "the Copilot CLI has no command files; a skill in `.github/skills` is invoked as `/<name>` (TEMPA-162)",
    },
    subagents: { level: "native", how: "`.github/agents/*.agent.md`" },
    deny: { level: "native", how: "preToolUse `deny`; command hooks fail closed on errors, open on timeout" },
    ask: {
      level: "native",
      how: "preToolUse `ask`; the harness turns it into deny in prompt mode (`-p`), autopilot and the cloud agent",
    },
    mcp_proxy: {
      level: "native",
      how: "the plugin's `mcp.json`, the session's directory as `TEMPA_PROJECT_DIR`; `allowedMcpServers`",
    },
    telemetry: {
      level: "degraded",
      rule: "decisions-from-hook",
      how: "`COPILOT_OTEL_ENABLED` (HTTP); tokens and AIU cost units; its permission spans are not read yet",
    },
    lock_down: {
      level: "native",
      how: "`managed-settings.json` (MDM, `.github-private`, file) and `policy.d` hooks",
    },
  },
};
