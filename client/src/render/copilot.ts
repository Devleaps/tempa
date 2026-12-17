// What a profile looks like on disk for GitHub Copilot (TEMPA-162): the Copilot implementation of the renderer
// interface (plan.ts). Pure. Paths from GitHub's and VS Code's customization docs (read 2026-11-01):
// - standards: `.github/instructions/<name>.instructions.md` with `applyTo` (the Copilot CLI, VS Code and the
//   cloud agent read them; the CLI does not read `.claude/rules`);
// - skills: `.github/skills/<name>/SKILL.md` (the CLI invokes a skill as `/<name>`);
// - agents: `.github/agents/<name>.agent.md`;
// - commands: no command file format in the Copilot CLI, so `commands-as-skills`.
import type { Asset, Profile } from "../generated/index.js";
import { commandsAsSkills } from "./commands-as-skills.js";
import {
  NAME_PATTERN,
  removeFrontmatterKey,
  renderMarkdown,
  setFrontmatterKey,
  skillFiles,
  splitFrontmatter,
  yamlString,
} from "./markdown.js";
import type {
  AssetKind,
  PlannedFile,
  RenderEnvironment,
  RenderPlan,
  Renderer,
  SettingsMerge,
} from "./plan.js";
import { MANAGED_MARKER, sha256 } from "./plan.js";

export const COPILOT_DIRS = {
  standard: ".github/instructions",
  skill: ".github/skills",
  agent: ".github/agents",
} as const;

/** Claude Code agent frontmatter Copilot has no use for: its model aliases (`sonnet`) are not Copilot's. */
const CLAUDE_ONLY_AGENT_KEYS = ["model", "color"];

const hasKey = (lines: string[], key: string) => lines.some((l) => new RegExp(`^${key}\\s*:`).test(l));

const unquote = (value: string) => value.trim().replace(/^(["'])(.*)\1$/, "$2");

/**
 * Claude Code's `paths` frontmatter (a scalar, an inline list or a block list) as glob patterns; undefined when
 * the standard has none.
 */
export function pathsOf(lines: string[]): string[] | undefined {
  const index = lines.findIndex((l) => /^paths\s*:/.test(l));
  if (index === -1) return undefined;
  const inline = (lines[index] as string).replace(/^paths\s*:\s*/, "").trim();
  let items: string[];
  if (inline.startsWith("[")) {
    items = inline.replace(/^\[|\]$/g, "").split(",");
  } else if (inline) {
    items = inline.split(",");
  } else {
    items = [];
    for (const line of lines.slice(index + 1)) {
      const item = /^\s+-\s*(.*)$/.exec(line);
      if (!item) break;
      items.push(item[1] as string);
    }
  }
  const globs = items.map(unquote).filter(Boolean);
  return globs.length ? globs : undefined;
}

/**
 * A standard as a Copilot instructions file: `applyTo` from the standard's own `applyTo`, else its `paths`
 * (Claude Code's rules), else `**` (always on). Pure.
 */
export function instructionsMarkdown(asset: Asset, profileVersion: string): string {
  const { frontmatter, body } = splitFrontmatter(asset.content);
  let lines = frontmatter ?? [];
  if (!hasKey(lines, "applyTo")) {
    const globs = pathsOf(lines) ?? ["**"];
    lines = setFrontmatterKey(lines, "applyTo", JSON.stringify(globs.join(",")));
  }
  lines = removeFrontmatterKey(lines, "paths");
  if (!hasKey(lines, "description") && asset.description)
    lines = [...lines, `description: ${yamlString(asset.description)}`];
  return renderMarkdown(
    { ...asset, content: `---\n${lines.join("\n")}\n---\n${body}` },
    "standard",
    profileVersion,
  );
}

/** An agent as a Copilot `.agent.md`: Claude Code-only keys dropped (and reported). Pure. */
export function agentMarkdown(asset: Asset, profileVersion: string): { content: string; dropped: string[] } {
  const { frontmatter, body } = splitFrontmatter(asset.content);
  let lines = frontmatter ?? [];
  const dropped = CLAUDE_ONLY_AGENT_KEYS.filter((k) => hasKey(lines, k));
  for (const key of dropped) lines = removeFrontmatterKey(lines, key);
  const content = frontmatter ? `---\n${lines.join("\n")}\n---\n${body}` : asset.content;
  return { content: renderMarkdown({ ...asset, content }, "agent", profileVersion), dropped };
}

function addSkill(asset: Asset, v: string, out: PlannedFile[], skipped: RenderPlan["skipped"]): void {
  const rendered = skillFiles(COPILOT_DIRS.skill, asset, v);
  out.push(...rendered.files);
  skipped.push(...rendered.skipped);
}

function valid(assets: Asset[], skipped: RenderPlan["skipped"]): Asset[] {
  return assets.filter((a) => {
    if (NAME_PATTERN.test(a.name)) return true;
    skipped.push({ asset: a.name, reason: "invalid name" });
    return false;
  });
}

export function planCopilot(profile: Profile, env?: RenderEnvironment): RenderPlan {
  const v = profile.version;
  const files: PlannedFile[] = [];
  const skipped: RenderPlan["skipped"] = [];
  const add = (path: string, content: string, kind: AssetKind, asset: string) =>
    files.push({ path, content, kind, asset });

  for (const s of valid(profile.standards ?? [], skipped))
    add(
      `${COPILOT_DIRS.standard}/tempa-${s.name}.instructions.md`,
      instructionsMarkdown(s, v),
      "standard",
      s.name,
    );

  const skills = valid(profile.skills ?? [], skipped);
  // The Copilot CLI reads `.claude/skills` too: a skill Claude Code rendered here is not rendered twice.
  const claude = new Set(env?.claudeCodeFiles ?? []);
  for (const skill of skills) {
    const theirs = `.claude/skills/tempa-${skill.name}/SKILL.md`;
    if (claude.has(theirs))
      skipped.push({ asset: skill.name, reason: `Copilot reads Claude Code's ${theirs}` });
    else addSkill(skill, v, files, skipped);
  }
  const commands = commandsAsSkills(valid(profile.commands ?? [], skipped), skills);
  skipped.push(...commands.skipped);
  // On disk a command is a skill like any other (kind `skill`, so Copilot is told skills changed).
  for (const skill of commands.skills) addSkill(skill, v, files, skipped);

  for (const agent of valid(profile.agents ?? [], skipped)) {
    const { content, dropped } = agentMarkdown(agent, v);
    add(`${COPILOT_DIRS.agent}/tempa-${agent.name}.agent.md`, content, "agent", agent.name);
    if (dropped.length)
      skipped.push({ asset: agent.name, reason: `as a Copilot agent without ${dropped.join(", ")}` });
  }

  const p = profile.permissions;
  if (p && p.allow.length + p.ask.length + p.deny.length > 0)
    skipped.push({
      asset: "permissions",
      reason: "Copilot has no permission rules file Tempa can write; Tempa's hook applies the policies",
    });
  if (env?.cli) files.push(otelScript(env.cli));
  const settings = env?.cliArgv ? [headersProvider(env.cliArgv)] : [];
  return { harness: "copilot", profileVersion: v, files, settings, skipped };
}

/** The Copilot CLI's user settings, relative to the home directory (`COPILOT_HOME` is not followed). */
export const COPILOT_SETTINGS = ".copilot/settings.json";

/**
 * `telemetry.headersProvider` in Copilot's user settings (TEMPA-165): Copilot runs it from the home directory every
 * 29 minutes and sends its JSON output as the OTLP headers, so a session never outlives its telemetry token. Only
 * the provider: the endpoint and content capture are per repo, in the environment the wrapper sets.
 */
export function headersProvider(cliArgv: string[]): SettingsMerge {
  const [path, ...args] = cliArgv as [string, ...string[]];
  return {
    format: "json",
    path: COPILOT_SETTINGS,
    target: "user",
    what: "the telemetry headers provider",
    values: [
      {
        key: ["telemetry"],
        values: { headersProvider: { path, args: [...args, "otel-headers", "--harness", "copilot"] } },
      },
    ],
  };
}

/** Where the `copilot` wrapper lives, relative to the home directory. */
export const COPILOT_OTEL_SCRIPT = ".tempa/copilot-otel.sh";

/**
 * Copilot's telemetry (TEMPA-165): a `copilot` shell function the developer loads from their shell profile. Copilot
 * reads its OpenTelemetry settings only from the environment, and a token in a static file would expire, so the
 * wrapper asks `tempa otel-env` for the repo's settings and a fresh token at every start, and has it record the repo
 * under the process id Copilot will have, for the headers provider (TEMPA-199). The same for every repo
 * (it holds no profile data), so the user-level file never changes between repos.
 */
export function otelScript(cli: string): PlannedFile {
  const body = [
    "# GitHub Copilot telemetry for Tempa. Load it once from your shell profile (~/.zshrc, ~/.bashrc):",
    '#   [ -f "$HOME/.tempa/copilot-otel.sh" ] && . "$HOME/.tempa/copilot-otel.sh"',
    "# Every `copilot` then exports to Tempa with the settings of the repo it starts in, and without them",
    "# when the profile turns telemetry off or Tempa cannot be reached. Prompts are only captured where the",
    "# profile opts in. No token is stored here: Copilot refreshes it with `tempa otel-headers` (its",
    "# telemetry.headersProvider in ~/.copilot/settings.json), which finds the repo by this subshell's process id:",
    "# `exec copilot` gives Copilot that id.",
    "copilot() (",
    `  tempa_pid="$(exec sh -c 'echo "$PPID"')"`,
    `  tempa_env="$(${cli} otel-env --harness copilot --pid "$tempa_pid" 2>/dev/null)" && eval "$tempa_env"`,
    "  # zsh's exec would run this function again; the subshell's copy goes, the shell's stays.",
    "  unset -f copilot",
    '  exec copilot "$@"',
    ")",
    "",
  ].join("\n");
  const hash = `sha256:${sha256(body).slice(0, 12)}`;
  return {
    path: COPILOT_OTEL_SCRIPT,
    content: `# ${MANAGED_MARKER}, content ${hash}. tempa sync overwrites changes.\n${body}`,
    kind: "telemetry",
    asset: "telemetry",
    target: "user",
  };
}

export const copilotRenderer: Renderer = { id: "copilot", plan: planCopilot };
