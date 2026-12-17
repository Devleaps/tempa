// What a profile looks like on disk for the Gemini CLI (TEMPA-154): the Gemini implementation of the renderer
// interface (plan.ts). Pure. From Gemini's docs and source (read 2026-11-04):
// - standards: Gemini reads its context files (`GEMINI.md`, or the names `context.fileName` sets) in the
//   workspace and its parents up to the git root (`utils/memoryDiscovery.ts`, which does not apply ignore rules, so
//   a git-excluded file is read). Tempa writes one such file at the repo root with every standard in full;
// - skills: `.gemini/skills/<name>/SKILL.md` (`.agents/skills` too, which wins on a name clash);
// - commands: `.gemini/commands/<name>.toml` with `description` and `prompt`, `{{args}}` for the arguments;
// - agents: `.gemini/agents/<name>.md`, frontmatter `name` (lowercase, digits, `-`, `_`), `description`, `tools`.
import type { Asset, Profile } from "../generated/index.js";
import { GEMINI_USER_POLICY, geminiRules, policyFile, policyOrigin } from "../harness/gemini-rules.js";
import { tomlString } from "./codex.js";
import {
  NAME_PATTERN,
  removeFrontmatterKey,
  renderMarkdown,
  skillFiles,
  splitFrontmatter,
} from "./markdown.js";
import type { JsonSettingsMerge, PlannedFile, RenderEnvironment, RenderPlan, Renderer } from "./plan.js";
import { MANAGED_MARKER, header, sha256 } from "./plan.js";
import { standardsWithinSizeCap } from "./standards-cap.js";

export const GEMINI_DIRS = {
  skill: ".gemini/skills",
  command: ".gemini/commands",
  agent: ".gemini/agents",
} as const;

/** Gemini's context file name when `context.fileName` sets none. */
export const GEMINI_MD = "GEMINI.md";

/** Tempa's own context file, for a repo that commits every name Gemini reads. */
export const TEMPA_MD = "TEMPA.md";

/** The project settings Gemini reads (`.gemini/settings.json`), where Tempa can add `TEMPA.md` to the names. */
export const GEMINI_PROJECT_SETTINGS = ".gemini/settings.json";

/** Claude Code's tool names as Gemini's (`claudeCodeNames` in harness/tools.ts, the other way round). */
const GEMINI_TOOL_NAMES: Readonly<Record<string, string>> = {
  Bash: "run_shell_command",
  Read: "read_file",
  Write: "write_file",
  Edit: "replace",
  MultiEdit: "replace",
  Glob: "glob",
  Grep: "grep_search",
  LS: "list_directory",
  WebFetch: "web_fetch",
  WebSearch: "google_web_search",
  TodoWrite: "write_todos",
};

/** Claude Code agent frontmatter Gemini has no use for: its model aliases (`sonnet`) are not Gemini's. */
const CLAUDE_ONLY_AGENT_KEYS = ["model", "color"];

/** Claude Code command frontmatter a Gemini command has no field for. */
const CLAUDE_ONLY_COMMAND_KEYS = ["allowed-tools", "model", "disable-model-invocation"];

type Skipped = RenderPlan["skipped"];

const hasKey = (lines: string[], key: string) => lines.some((l) => new RegExp(`^${key}\\s*:`).test(l));

function frontmatterValue(lines: string[], key: string): string | undefined {
  const line = lines.find((l) => new RegExp(`^${key}\\s*:`).test(l));
  const value = line?.replace(new RegExp(`^${key}\\s*:\\s*`), "").trim();
  if (!value || /^[>|]/.test(value)) return undefined;
  return value.replace(/^(["'])(.*)\1$/, "$2");
}

/** A Claude Code `tools:` value (`Read, Grep`, `[Read, Grep]` or a block list) as tool names. */
function toolsOf(lines: string[]): string[] | undefined {
  const index = lines.findIndex((l) => /^tools\s*:/.test(l));
  if (index === -1) return undefined;
  const inline = (lines[index] as string).replace(/^tools\s*:\s*/, "").trim();
  const items = inline
    ? inline.replace(/^\[|\]$/g, "").split(",")
    : lines
        .slice(index + 1)
        .map((l) => /^\s+-\s*(.*)$/.exec(l)?.[1])
        .filter((t): t is string => t !== undefined);
  return items.map((t) => t.trim().replace(/^(["'])(.*)\1$/, "$2")).filter(Boolean);
}

/**
 * An agent as a Gemini subagent: `name` `tempa-<name>`, Claude Code's tools as Gemini's (tools without a Gemini
 * counterpart, MCP tools included, are dropped and reported), Claude-only keys dropped. Pure.
 */
export function agentMarkdown(
  asset: Asset,
  profileVersion: string,
): { content: string; dropped: string[]; droppedTools: string[] } {
  const { frontmatter, body } = splitFrontmatter(asset.content);
  let lines = frontmatter ?? [];
  const dropped = CLAUDE_ONLY_AGENT_KEYS.filter((k) => hasKey(lines, k));
  for (const key of dropped) lines = removeFrontmatterKey(lines, key);
  const tools = toolsOf(lines);
  const droppedTools: string[] = [];
  if (tools) {
    lines = removeFrontmatterKey(lines, "tools");
    const mapped = tools.flatMap((t) => {
      const name = GEMINI_TOOL_NAMES[t];
      if (!name) droppedTools.push(t);
      return name ? [name] : [];
    });
    const unique = [...new Set(mapped)];
    // An agent left with no tool at all would get every tool (Gemini's default); say none instead.
    lines = [...lines, `tools: ${JSON.stringify(unique)}`];
  }
  const content = frontmatter ? `---\n${lines.join("\n")}\n---\n${body}` : asset.content;
  return { content: renderMarkdown({ ...asset, content }, "agent", profileVersion), dropped, droppedTools };
}

/**
 * A command as a Gemini TOML command: its `description`, and the body as `prompt` with Claude Code's
 * `$ARGUMENTS` as Gemini's `{{args}}`. Gemini has no positional arguments, so a body with `$1`, `$2` keeps them
 * as text after a note, and the command is reported. Pure.
 */
export function commandToml(
  asset: Asset,
  profileVersion: string,
): { content: string; dropped: string[]; notes: string[] } {
  const { frontmatter, body } = splitFrontmatter(asset.content);
  const lines = frontmatter ?? [];
  const dropped = CLAUDE_ONLY_COMMAND_KEYS.filter((k) => hasKey(lines, k));
  const description =
    frontmatterValue(lines, "description") ?? asset.description?.trim().split("\n")[0] ?? asset.name;
  const hint = frontmatterValue(lines, "argument-hint");
  const notes: string[] = [];
  let prompt = body.replace(/^\n+/, "").replace(/\$ARGUMENTS/g, "{{args}}");
  const intro: string[] = [];
  if (/\$\d/.test(prompt)) {
    notes.push("positional arguments ($1, $2) have no Gemini equivalent: kept as text with a note");
    intro.push("`$1`, `$2` below stand for the first, second word the developer wrote after the command.");
  }
  if (hint) intro.push(`Arguments: ${hint}.`);
  if (intro.length && !prompt.includes("{{args}}")) intro.push("The developer wrote: {{args}}");
  if (intro.length) prompt = `${intro.join(" ")}\n\n${prompt}`;
  const content = [
    header(profileVersion, asset.content_hash, "#"),
    `description = ${tomlString(description)}`,
    `prompt = ${tomlString(prompt, true)}`,
    "",
  ].join("\n");
  return { content, dropped, notes };
}

function valid(assets: Asset[], skipped: Skipped): Asset[] {
  return assets.filter((a) => {
    if (NAME_PATTERN.test(a.name)) return true;
    skipped.push({ asset: a.name, reason: "invalid name" });
    return false;
  });
}

/** Where the standards go, given the names Gemini reads, the ones the repo commits and Codex's render. */
export interface ContextTarget {
  /** The file Tempa writes, or undefined when it writes none. */
  path?: string;
  /** Set when Gemini must be told to read `TEMPA.md` too (`context.fileName` in `.gemini/settings.json`). */
  addName?: string[];
  reason?: string;
}

/**
 * The first context file name the repo does not commit. Where Codex's render already writes one of the names
 * (`AGENTS.md` through `context.fileName`), Gemini reads Tempa's standards there and Tempa writes no second copy.
 * Where the repo commits every name, `TEMPA.md`, added to the names in the project's `.gemini/settings.json`.
 */
export function contextTarget(env: RenderEnvironment | undefined): ContextTarget {
  const names = env?.geminiContextFileNames?.length ? env.geminiContextFileNames : [GEMINI_MD];
  const codex = new Set(env?.codexFiles ?? []);
  const shared = names.find((n) => codex.has(n));
  if (shared) return { reason: `Gemini reads them from Codex's ${shared}` };
  const committed = new Set(env?.committedFiles ?? []);
  const free = names.find((n) => !committed.has(n));
  if (free) return { path: free };
  return {
    path: TEMPA_MD,
    addName: [...names, TEMPA_MD],
    reason: `the repo commits ${names.join(", ")}, so they are in ${TEMPA_MD}, added to context.fileName in ${GEMINI_PROJECT_SETTINGS}`,
  };
}

function standardsFiles(
  standards: Asset[],
  v: string,
  env: RenderEnvironment | undefined,
  skipped: Skipped,
): { files: PlannedFile[]; settings: JsonSettingsMerge[] } {
  if (!standards.length) return { files: [], settings: [] };
  const target = contextTarget(env);
  if (target.reason) skipped.push({ asset: "standards", reason: target.reason });
  if (!target.path) return { files: [], settings: [] };
  const hash = `sha256:${sha256(standards.map((s) => s.content_hash).join("\n")).slice(0, 12)}`;
  const preamble = [
    header(v, hash),
    "",
    "# Company standards (Tempa)",
    "",
    "Your company's standards for this repository, from Tempa. Follow them in everything you do here.",
  ].join("\n");
  // Gemini documents no size limit for context files, so every standard goes in full (locked ones first).
  const packed = standardsWithinSizeCap(standards, {
    capBytes: Number.MAX_SAFE_INTEGER,
    preamble,
    fullTextPath: (s) => s.name,
  });
  const files: PlannedFile[] = [
    { path: target.path, content: packed.content, kind: "standard", asset: "standards" },
  ];
  const settings: JsonSettingsMerge[] = target.addName
    ? [
        {
          format: "json",
          path: GEMINI_PROJECT_SETTINGS,
          what: "the context file names",
          lists: [{ key: ["context", "fileName"], entries: target.addName }],
        },
      ]
    : [];
  return { files, settings };
}

export function planGemini(profile: Profile, env?: RenderEnvironment): RenderPlan {
  const v = profile.version;
  const skipped: Skipped = [];
  const standards = standardsFiles(valid(profile.standards ?? [], skipped), v, env, skipped);
  const files = [...standards.files];
  const settings = [...standards.settings];

  // Gemini reads `.agents/skills` too, and prefers it: a skill Codex rendered there is not rendered twice.
  const codex = new Set(env?.codexFiles ?? []);
  const skills = valid(profile.skills ?? [], skipped);
  for (const skill of skills) {
    const theirs = `.agents/skills/tempa-${skill.name}/SKILL.md`;
    if (codex.has(theirs)) {
      skipped.push({ asset: skill.name, reason: `Gemini reads Codex's ${theirs}` });
      continue;
    }
    const rendered = skillFiles(GEMINI_DIRS.skill, skill, v);
    files.push(...rendered.files);
    skipped.push(...rendered.skipped);
  }

  const skillNames = new Set(skills.map((s) => s.name));
  for (const command of valid(profile.commands ?? [], skipped)) {
    if (skillNames.has(command.name)) {
      // `/tempa-<name>` would name both: the skill wins, as in the other harnesses.
      skipped.push({ asset: command.name, reason: "a skill has the same name; command not rendered" });
      continue;
    }
    const { content, dropped, notes } = commandToml(command, v);
    files.push({
      path: `${GEMINI_DIRS.command}/tempa-${command.name}.toml`,
      content,
      kind: "command",
      asset: command.name,
    });
    if (dropped.length)
      skipped.push({ asset: command.name, reason: `as a Gemini command without ${dropped.join(", ")}` });
    for (const note of notes) skipped.push({ asset: command.name, reason: note });
  }

  for (const agent of valid(profile.agents ?? [], skipped)) {
    const { content, dropped, droppedTools } = agentMarkdown(agent, v);
    files.push({
      path: `${GEMINI_DIRS.agent}/tempa-${agent.name}.md`,
      content,
      kind: "agent",
      asset: agent.name,
    });
    if (dropped.length)
      skipped.push({ asset: agent.name, reason: `as a Gemini agent without ${dropped.join(", ")}` });
    if (droppedTools.length)
      skipped.push({
        asset: agent.name,
        reason: `tools without a Gemini name left out: ${droppedTools.join(", ")}`,
      });
  }

  files.push(...permissionPolicies(profile, skipped));
  // Telemetry (TEMPA-156): the `gemini` wrapper and prompt logging off in the user's settings, both the same for
  // every repo, rendered where the session knows this CLI's command line.
  if (env?.cli) {
    files.push(geminiOtelScript(env.cli));
    settings.push(promptLoggingOff());
  }
  return { harness: "gemini-cli", profileVersion: v, files, settings, skipped };
}

/** Where the `gemini` wrapper lives, relative to the home directory. */
export const GEMINI_OTEL_SCRIPT = ".tempa/gemini-otel.sh";

/** The Gemini CLI's user settings, relative to the home directory. */
export const GEMINI_USER_SETTINGS = ".gemini/settings.json";

/**
 * The Gemini CLI's telemetry (TEMPA-156): a `gemini` shell function the developer loads from their shell profile.
 * Gemini reads every telemetry setting from `GEMINI_TELEMETRY_*` too, and a token in a settings file would expire,
 * so the wrapper asks `tempa otel-env` for the repo's settings and a fresh token at every start. The same for every
 * repo: it holds no profile data or token.
 */
export function geminiOtelScript(cli: string): PlannedFile {
  const body = [
    "# Gemini CLI telemetry for Tempa. Load it once from your shell profile (~/.zshrc, ~/.bashrc):",
    '#   [ -f "$HOME/.tempa/gemini-otel.sh" ] && . "$HOME/.tempa/gemini-otel.sh"',
    "# Every `gemini` then exports to Tempa with the settings of the repo it starts in (GEMINI_TELEMETRY_*, the",
    "# token in GEMINI_TELEMETRY_OTLP_HEADERS), and starts as usual when the profile turns telemetry off or Tempa",
    "# cannot be reached. Prompts are only sent where the profile opts in.",
    "gemini() (",
    `  tempa_env="$(${cli} otel-env --harness gemini-cli 2>/dev/null)" && eval "$tempa_env"`,
    "  # zsh's exec would run this function again; the subshell's copy goes, the shell's stays.",
    "  unset -f gemini",
    '  exec gemini "$@"',
    ")",
    "",
  ].join("\n");
  const hash = `sha256:${sha256(body).slice(0, 12)}`;
  return {
    path: GEMINI_OTEL_SCRIPT,
    content: `# ${MANAGED_MARKER}, content ${hash}. tempa sync overwrites changes.\n${body}`,
    kind: "telemetry",
    asset: "telemetry",
    target: "user",
  };
}

/**
 * `telemetry.logPrompts: false` in the user's settings (TEMPA-156): Gemini logs prompts by default, also to a
 * developer's own telemetry target and in a session started without the wrapper. The wrapper's
 * GEMINI_TELEMETRY_LOG_PROMPTS wins over it where a profile opts in to prompt capture.
 */
export function promptLoggingOff(): JsonSettingsMerge {
  return {
    format: "json",
    path: GEMINI_USER_SETTINGS,
    target: "user",
    what: "prompt logging off",
    values: [{ key: ["telemetry"], values: { logPrompts: false } }],
  };
}

/**
 * The permission rules as Gemini user policies (TEMPA-153): ask as `ask_user`, deny prefixes as `deny`, in
 * `~/.gemini/policies/tempa-permissions.toml`. User level, because Gemini's workspace policies are disabled in its
 * source; so the file holds the rules of the repo whose session rendered last, and its origin line says which.
 * Allow rules are not rendered: an allow rule would skip Gemini's own confirmation for every repo on the machine.
 */
function permissionPolicies(profile: Profile, skipped: Skipped): PlannedFile[] {
  const { rules, skipped: left } = geminiRules(profile.permissions);
  for (const s of left) skipped.push({ asset: "permissions", reason: `${s.rule}: ${s.reason}` });
  if (profile.permissions?.allow.length)
    skipped.push({
      asset: "permissions",
      reason: "allow rules are left to Gemini's approval settings; Tempa's hook applies the policies",
    });
  if (!rules.length) return [];
  const head = [
    header(profile.version, `sha256:${sha256(JSON.stringify(rules)).slice(0, 12)}`, "#"),
    policyOrigin(profile),
    "# Your company's permission rules from Tempa, as Gemini CLI policies. Gemini reads them when it starts.",
  ].join("\n");
  return [
    {
      path: GEMINI_USER_POLICY,
      content: policyFile(rules, head),
      kind: "permissions",
      asset: "permissions",
      target: "user",
    },
  ];
}

export const geminiRenderer: Renderer = { id: "gemini-cli", plan: planGemini };
