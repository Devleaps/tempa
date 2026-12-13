// What a profile looks like on disk for OpenAI Codex (TEMPA-144): the Codex implementation of the renderer
// interface (plan.ts). Pure. From Codex's docs (read 2026-11-02):
// - standards: Codex reads one instructions file per directory from the project root down (`AGENTS.override.md`,
//   else `AGENTS.md`) and stops adding files once they reach 32 KiB together, so the standards are packed into the
//   root file with `standards-within-size-cap`; the summarised ones point at their full text;
// - skills: `.agents/skills/<name>/SKILL.md`; custom prompts are deprecated, so commands become skills;
// - agents: one TOML file per agent in `.codex/agents/`, with `name`, `description` and `developer_instructions`.
// Checked on Codex CLI 0.157.1 (TEMPA-149): it reads all three from git-excluded files, prefers AGENTS.override.md,
// cuts AGENTS.md at `project_doc_max_bytes`, and spawns an agent by its `name` (a hyphen in it works too).
import type { Asset, Profile } from "../generated/index.js";
import { prefixRules, rulesFile } from "../harness/codex-rules.js";
import { commandsAsSkills } from "./commands-as-skills.js";
import { NAME_PATTERN, renderMarkdown, skillFiles, splitFrontmatter } from "./markdown.js";
import type { BlockSettingsMerge, PlannedFile, RenderEnvironment, RenderPlan, Renderer } from "./plan.js";
import { shellQuote } from "../shell.js";
import { MANAGED_MARKER, header, sha256 } from "./plan.js";
import { standardsWithinSizeCap } from "./standards-cap.js";

export const CODEX_DIRS = {
  skill: ".agents/skills",
  agent: ".codex/agents",
  /** The full text of standards AGENTS.md only summarises. */
  standard: ".codex/tempa-standards",
} as const;

/**
 * Tempa's share of Codex's 32 KiB (`project_doc_max_bytes`): the rest is left for the repo's own `AGENTS.md`
 * files in subdirectories, which Codex adds after the root's.
 */
export const AGENTS_MD_BUDGET_BYTES = 24 * 1024;

type Skipped = RenderPlan["skipped"];

/** Control characters other than tab and newline, which a TOML literal string cannot hold. */
const hasControl = (text: string) =>
  [...text].some((c) => {
    const code = c.charCodeAt(0);
    return (code < 0x20 && c !== "\t" && c !== "\n") || code === 0x7f;
  });

/** A TOML string: a multi-line literal string where the text allows it, else a basic string. */
export function tomlString(text: string, multiline = false): string {
  const plain = !hasControl(text) && !text.includes("'''");
  if (multiline && plain) return `'''\n${text.endsWith("\n") ? text : `${text}\n`}'''`;
  if (!multiline && plain && !/['\n]/.test(text)) return `'${text}'`;
  return JSON.stringify(text).replace(/\u007f/g, "\\u007f");
}

/** Codex's examples name agents in snake_case; the file stays `tempa-<name>.toml` like every Tempa file. */
export const agentName = (name: string) => `tempa_${name.replace(/-/g, "_")}`;

function frontmatterValue(lines: string[], key: string): string | undefined {
  const line = lines.find((l) => new RegExp(`^${key}\\s*:`).test(l));
  const value = line?.replace(new RegExp(`^${key}\\s*:\\s*`), "").trim();
  if (!value || /^[>|]/.test(value)) return undefined;
  return value.replace(/^(["'])(.*)\1$/, "$2");
}

/** An agent as Codex TOML. Frontmatter other than name and description (Claude Code's tools, model) is dropped. */
export function agentToml(asset: Asset, profileVersion: string): { content: string; dropped: string[] } {
  const { frontmatter, body } = splitFrontmatter(asset.content);
  const lines = frontmatter ?? [];
  const description =
    frontmatterValue(lines, "description") ?? asset.description?.trim().split("\n")[0] ?? asset.name;
  const dropped = lines
    .map((l) => /^([A-Za-z][\w-]*)\s*:/.exec(l)?.[1])
    .filter((k): k is string => !!k && k !== "name" && k !== "description");
  const content = [
    header(profileVersion, asset.content_hash, "#"),
    `name = ${tomlString(agentName(asset.name))}`,
    `description = ${tomlString(description)}`,
    `developer_instructions = ${tomlString(body.replace(/^\n+/, ""), true)}`,
    "",
  ].join("\n");
  return { content, dropped };
}

function valid(assets: Asset[], skipped: Skipped): Asset[] {
  return assets.filter((a) => {
    if (NAME_PATTERN.test(a.name)) return true;
    skipped.push({ asset: a.name, reason: "invalid name" });
    return false;
  });
}

/**
 * The repo-root instructions file: `AGENTS.md`, or `AGENTS.override.md` with the repo's committed `AGENTS.md`
 * first when there is one (Tempa never overwrites a committed file, and Codex reads only one file per directory).
 */
function standardsFiles(standards: Asset[], v: string, env: RenderEnvironment | undefined, skipped: Skipped) {
  const files: PlannedFile[] = [];
  if (!standards.length) return files;
  const committed = env?.committedAgentsMd?.replace(/\s+$/, "");
  const hash = `sha256:${sha256(standards.map((s) => s.content_hash).join("\n")).slice(0, 12)}`;
  const tempa = [
    header(v, hash),
    "",
    "# Company standards (Tempa)",
    "",
    "Your company's standards for this repository, from Tempa. Follow them in everything you do here.",
  ].join("\n");
  const preamble = committed ? `${committed}\n\n${tempa}` : tempa;
  const packed = standardsWithinSizeCap(standards, {
    capBytes: AGENTS_MD_BUDGET_BYTES,
    preamble,
    fullTextPath: (s) => `${CODEX_DIRS.standard}/${s.name}.md`,
  });
  const path = committed ? "AGENTS.override.md" : "AGENTS.md";
  files.push({ path, content: packed.content, kind: "standard", asset: "standards" });
  for (const s of standards.filter((x) => packed.summarised.includes(x.name)))
    files.push({
      path: `${CODEX_DIRS.standard}/${s.name}.md`,
      content: renderMarkdown(s, "standard", v),
      kind: "standard",
      asset: s.name,
    });
  if (committed)
    skipped.push({
      asset: "standards",
      reason: "the repo commits AGENTS.md, so they are in AGENTS.override.md after its text",
    });
  if (!packed.fits)
    skipped.push({
      asset: "standards",
      // Codex 0.157 cuts the text at project_doc_max_bytes, mid-line, and adds no later file (TEMPA-149).
      reason: `${path} is ${packed.bytes} bytes, over Tempa's ${AGENTS_MD_BUDGET_BYTES}; Codex cuts what passes its limit`,
    });
  return files;
}

export function planCodex(profile: Profile, env?: RenderEnvironment): RenderPlan {
  const v = profile.version;
  const skipped: Skipped = [];
  const files = standardsFiles(valid(profile.standards ?? [], skipped), v, env, skipped);
  const addSkill = (skill: Asset) => {
    const rendered = skillFiles(CODEX_DIRS.skill, skill, v);
    files.push(...rendered.files);
    skipped.push(...rendered.skipped);
  };

  const skills = valid(profile.skills ?? [], skipped);
  for (const skill of skills) addSkill(skill);
  const commands = commandsAsSkills(valid(profile.commands ?? [], skipped), skills);
  skipped.push(...commands.skipped);
  for (const skill of commands.skills) addSkill(skill);

  for (const agent of valid(profile.agents ?? [], skipped)) {
    const { content, dropped } = agentToml(agent, v);
    files.push({
      path: `${CODEX_DIRS.agent}/tempa-${agent.name}.toml`,
      content,
      kind: "agent",
      asset: agent.name,
    });
    if (dropped.length)
      skipped.push({ asset: agent.name, reason: `as a Codex agent without ${dropped.join(", ")}` });
  }

  files.push(...permissionRules(profile.permissions, v, skipped));
  const mcp = env?.cliArgv ? mcpCommand(env, env.cliArgv) : undefined;
  const settings = mcp ? [mcpServer(mcp.argv)] : [];
  if (mcp?.script) files.push(mcp.script);
  if (env?.cli) files.push(codexOtelScript(env.cli));
  if (env?.cli && env.home) files.push(...codexUserHookFiles(env.cli, env.home, env.codexHookTrust));
  return { harness: "codex", profileVersion: v, files, settings, skipped };
}

/**
 * How Codex's user-level hooks are trusted unless `codex_hook_trust` in ~/.tempa/config.json says otherwise
 * (TEMPA-145; the choice between the two is open, see the PR):
 * - `once`: the hooks run `~/.tempa/codex-hook.sh`, whose path never changes, so the developer trusts them once and
 *   a Tempa release only changes the script behind them;
 * - `per-release`: the hooks run the CLI directly, so their definition changes with every release and Codex asks
 *   the developer to trust them again, as its trust model intends.
 */
export const DEFAULT_CODEX_HOOK_TRUST: "once" | "per-release" = "once";

export function codexUserHookFiles(
  cli: string,
  home: string,
  trust: "once" | "per-release" = DEFAULT_CODEX_HOOK_TRUST,
): PlannedFile[] {
  if (trust === "per-release") return [codexUserHooks(`${cli} hook --harness codex`)];
  const script = shellQuote(`${home.replace(/\/+$/, "")}/${CODEX_HOOK_SCRIPT}`);
  return [codexHookScript(cli), codexUserHooks(script)];
}

/** The script Codex's user-level hooks run, relative to the home directory (TEMPA-145). */
export const CODEX_HOOK_SCRIPT = ".tempa/codex-hook.sh";
/** Codex's user-level hooks file, relative to the home directory (`CODEX_HOME` is not followed). */
export const CODEX_USER_HOOKS = ".codex/hooks.json";

/** The events the plugin hooks, with its timeouts in seconds (plugins/overlays/codex/hooks/hooks.json). */
export const CODEX_HOOK_EVENTS: readonly (readonly [string, number])[] = [
  ["SessionStart", 15],
  ["UserPromptSubmit", 5],
  ["PreToolUse", 10],
  ["PostToolUse", 5],
  ["Stop", 5],
  ["SessionEnd", 3],
];

/**
 * The CLI behind Codex's user-level hooks (TEMPA-145). A Tempa release changes this script's content (the CLI's
 * path), never the hooks' definition, so the developer trusts the hooks once, not after every release.
 */
export function codexHookScript(cli: string): PlannedFile {
  const body = [
    "# Runs Tempa's hook for Codex's user-level hooks (~/.codex/hooks.json): the IDE extension loads no plugins.",
    `exec ${cli} hook --harness codex`,
    "",
  ].join("\n");
  const hash = `sha256:${sha256(body).slice(0, 12)}`;
  return {
    path: CODEX_HOOK_SCRIPT,
    content: `#!/bin/sh\n# ${MANAGED_MARKER}, content ${hash}. tempa sync overwrites changes.\n${body}`,
    kind: "hooks",
    asset: "hooks",
    target: "user",
    mode: 0o755,
  };
}

/**
 * `~/.codex/hooks.json` (TEMPA-145): Tempa's hooks for the IDE extension and every other Codex client, each running
 * `command`. The marker goes in `description`, the field Codex ignores, so a hooks.json the developer wrote is never
 * taken for Tempa's.
 */
export function codexUserHooks(command: string): PlannedFile {
  const hooks = Object.fromEntries(
    CODEX_HOOK_EVENTS.map(([event, timeout]) => [
      event,
      [{ hooks: [{ type: "command", command, timeout }] }],
    ]),
  );
  const hash = `sha256:${sha256(JSON.stringify(hooks)).slice(0, 12)}`;
  const description = `${MANAGED_MARKER}, content ${hash}. tempa sync overwrites changes. Tempa's hooks for Codex (TEMPA-145).`;
  return {
    path: CODEX_USER_HOOKS,
    content: `${JSON.stringify({ description, hooks }, null, 2)}\n`,
    kind: "hooks",
    asset: "hooks",
    target: "user",
  };
}

/** Where the `codex` wrapper lives, relative to the home directory. */
export const CODEX_OTEL_SCRIPT = ".tempa/codex-otel.sh";

/**
 * Codex's telemetry (TEMPA-147): a `codex` shell function the developer loads from their shell profile. Codex's
 * `[otel]` headers are static and a token in a file would expire, so the wrapper asks `tempa otel-env` for the
 * repo's settings and a fresh token at every start. The same for every repo: it holds no profile data or token.
 */
export function codexOtelScript(cli: string): PlannedFile {
  const body = [
    "# OpenAI Codex telemetry for Tempa. Load it once from your shell profile (~/.zshrc, ~/.bashrc):",
    '#   [ -f "$HOME/.tempa/codex-otel.sh" ] && . "$HOME/.tempa/codex-otel.sh"',
    "# Every `codex` then exports its logs to Tempa with the settings of the repo it starts in (as -c otel.*",
    "# overrides, the token in OTEL_EXPORTER_OTLP_HEADERS), and starts as usual when the profile turns",
    "# telemetry off or Tempa cannot be reached. Prompts are only sent where the profile opts in.",
    "codex() (",
    `  tempa_env="$(${cli} otel-env --harness codex 2>/dev/null)" && eval "$tempa_env"`,
    "  # zsh's exec would run this function again; the subshell's copy goes, the shell's stays.",
    "  unset -f codex",
    '  exec codex "$@"',
    ")",
    "",
  ].join("\n");
  const hash = `sha256:${sha256(body).slice(0, 12)}`;
  return {
    path: CODEX_OTEL_SCRIPT,
    content: `# ${MANAGED_MARKER}, content ${hash}. tempa sync overwrites changes.\n${body}`,
    kind: "telemetry",
    asset: "telemetry",
    target: "user",
  };
}

/** Codex's user config, relative to the home directory (`CODEX_HOME` is not followed). */
export const CODEX_CONFIG = ".codex/config.toml";

/** The script Codex's MCP server entry runs, relative to the home directory (TEMPA-195). */
export const CODEX_MCP_SCRIPT = ".tempa/codex-mcp.sh";

/**
 * What `[mcp_servers.tempa]` runs (TEMPA-195). It must know `mcp --harness codex`, and the `tempa` on the PATH may be
 * an older CLI (the `/tempa:install-cli` wrapper runs whichever plugin's CLI ran last), so in this order:
 * - `tempaPath`: the command a lock-down's MCP identity names, or the `tempa` on the PATH when it is this CLI;
 * - `~/.tempa/codex-mcp.sh`, whose path never changes: it runs the newest Codex plugin's launcher, which carries the
 *   CLI of the plugin's hooks, else the CLI that rendered it (the one behind the user-level hooks);
 * - this CLI's own command line.
 */
function mcpCommand(env: RenderEnvironment, cliArgv: string[]): { argv: string[]; script?: PlannedFile } {
  if (env.tempaPath) return { argv: [env.tempaPath] };
  if (!env.cli || !env.home) return { argv: cliArgv };
  return {
    argv: [`${env.home.replace(/\/+$/, "")}/${CODEX_MCP_SCRIPT}`],
    script: codexMcpScript(env.cli, env.tempaHome),
  };
}

/**
 * The script behind Codex's MCP server (TEMPA-195). Codex starts MCP servers with a small environment of its own
 * (`HOME`, `PATH`, `USER`, … but no `TEMPA_*`), so a `TEMPA_HOME` other than `~/.tempa` is written into it. The
 * plugin's launcher finds Node without the developer's PATH, as it does for the IDE extension's hooks.
 */
export function codexMcpScript(cli: string, tempaHome?: string): PlannedFile {
  const body = [
    "# Starts Tempa's MCP server for Codex ([mcp_servers.tempa] in ~/.codex/config.toml) with a tempa that knows",
    "# `mcp --harness codex`: the newest installed Codex plugin's launcher, which runs the CLI of the plugin's hooks,",
    "# else the CLI that wrote this file.",
    ...(tempaHome ? [`export TEMPA_HOME=${shellQuote(tempaHome)}`] : []),
    'plugins="${CODEX_HOME:-$HOME/.codex}/plugins/cache/devleaps/tempa"',
    'newest=$(ls -1 "$plugins" 2>/dev/null | sort -t. -k1,1n -k2,2n -k3,3n | tail -n 1)',
    'if [ -n "$newest" ] && [ -x "$plugins/$newest/bin/tempa-launch" ]; then',
    '  exec "$plugins/$newest/bin/tempa-launch" "$@"',
    "fi",
    `exec ${cli} "$@"`,
    "",
  ].join("\n");
  const hash = `sha256:${sha256(body).slice(0, 12)}`;
  return {
    path: CODEX_MCP_SCRIPT,
    content: `#!/bin/sh\n# ${MANAGED_MARKER}, content ${hash}. tempa sync overwrites changes.\n${body}`,
    kind: "mcp",
    asset: "mcp",
    target: "user",
    mode: 0o755,
  };
}

/**
 * The command `[mcp_servers.tempa]` must run under a lock-down (TEMPA-148): `identity = { command = … }` in
 * Codex's `requirements.toml`, which allows that command and no other. Undefined when the file names none.
 */
export function mcpIdentityCommand(requirements: string): string | undefined {
  const lines = requirements.split("\n").map((l) => l.trim());
  const start = lines.findIndex((l) => /^\[\s*mcp_servers\s*\.\s*(tempa|"tempa"|'tempa')\s*\]/.test(l));
  if (start === -1) return undefined;
  for (const line of lines.slice(start + 1)) {
    if (line.startsWith("[")) return undefined;
    const match = /^identity\s*=\s*\{.*\bcommand\s*=\s*("(?:[^"\\]|\\.)*"|'[^']*')/.exec(line);
    if (match?.[1]) return tomlStringValue(match[1]);
  }
  return undefined;
}

/** A TOML basic ("…") or literal ('…') string's value. */
export function tomlStringValue(token: string): string {
  if (token.startsWith("'")) return token.slice(1, -1);
  try {
    return JSON.parse(token) as string;
  } catch {
    return token.slice(1, -1);
  }
}

/**
 * Tempa's MCP server in Codex's user config (TEMPA-146): the CLI, the IDE extension (which loads no plugins) and the
 * desktop app share `~/.codex/config.toml`. The same for every repo: the proxy reads the profile of the directory
 * Codex starts it in.
 */
export function mcpServer(argv: string[]): BlockSettingsMerge {
  const [command, ...args] = argv as [string, ...string[]];
  return {
    format: "block",
    path: CODEX_CONFIG,
    target: "user",
    what: "the tempa MCP server",
    comment: "#",
    text: [
      "[mcp_servers.tempa]",
      `command = ${tomlString(command)}`,
      `args = [${[...args, "mcp", "--harness", "codex"].map((a) => tomlString(a)).join(", ")}]`,
    ].join("\n"),
  };
}

/**
 * The `requirements.toml` lines that allow exactly Tempa's MCP server (TEMPA-146): an administrator who locks MCP
 * down lists it by name and command. `tempaPath` is where the administrator installs `tempa` on every machine.
 */
export function codexMcpRequirements(tempaPath: string): string {
  return [
    "# Tempa's MCP server, by name and command. Other servers need their own entry; an empty",
    "# [mcp_servers] table would disable every server.",
    "[mcp_servers.tempa]",
    `identity = { command = ${tomlString(tempaPath)} }`,
    "",
  ].join("\n");
}

/** Where Codex reads the project's execpolicy rules (once the project is trusted). */
export const CODEX_RULES_FILE = ".codex/rules/tempa-permissions.rules";

/**
 * The permission rules as Codex execpolicy rules (TEMPA-143): ask as `prompt`, deny prefixes as `forbidden`.
 * Allow rules are not rendered: an `allow` rule would run the command outside Codex's sandbox.
 */
function permissionRules(permissions: Profile["permissions"] | undefined, v: string, skipped: Skipped) {
  const { rules, skipped: left } = prefixRules(permissions);
  for (const s of left) skipped.push({ asset: "permissions", reason: `${s.rule}: ${s.reason}` });
  if (permissions?.allow.length)
    skipped.push({
      asset: "permissions",
      reason: "allow rules are left to Codex's approval settings; Tempa's hook applies the policies",
    });
  if (!rules.length) return [];
  const head = [
    header(v, `sha256:${sha256(JSON.stringify(rules)).slice(0, 12)}`, "#"),
    "# Your company's permission rules from Tempa, as Codex prefix rules. Codex reads them once the project is",
    "# trusted; the most restrictive matching rule wins.",
  ].join("\n");
  return [
    {
      path: CODEX_RULES_FILE,
      content: rulesFile(rules, head),
      kind: "permissions" as const,
      asset: "permissions",
    },
  ];
}

export const codexRenderer: Renderer = { id: "codex", plan: planCodex };
