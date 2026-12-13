// What a profile looks like on disk for Google Antigravity (TEMPA-180): the Antigravity implementation of the
// renderer interface (plan.ts). Pure. From Antigravity's customization docs (antigravity.google/docs, read
// 2026-11-05, the TEMPA-176 spike); what only a real `agy` can confirm is listed in TEMPA-185:
// - standards: `.agents/rules/<name>.md`, each with frontmatter (`trigger`: `always_on`, `glob`, `model_decision`,
//   `manual`; `description`; `globs` as a comma-separated string) or Antigravity silently drops it. At most 24,000
//   bytes per file. `AGENTS.md` and `GEMINI.md` are read too, always on;
// - skills: `.agents/skills/<name>/SKILL.md`, offered as `/<name>` in the CLI; Codex renders the same folder;
// - commands: none (plugins carry none and IDE workflows are retired), so `commands-as-skills`;
// - agents: `.agents/agents/<name>.md` with `name`, `description`, `tools` (an unknown tool name can hang the
//   subagent), `subagent`, `mainAgent`, `model` (`inherit`, `flash`, `pro`);
// - permissions: the CLI's user settings, from antigravity-rules.ts (TEMPA-179, TEMPA-181).
import type { Asset, Profile } from "../generated/index.js";
import { antigravitySettings } from "../harness/antigravity-rules.js";
import { ANTIGRAVITY_TOOLS } from "../harness/tools.js";
import { commandsAsSkills } from "./commands-as-skills.js";
import { pathsOf } from "./copilot.js";
import {
  NAME_PATTERN,
  removeFrontmatterKey,
  renderMarkdown,
  skillFiles,
  splitFrontmatter,
  yamlString,
} from "./markdown.js";
import type { PlannedFile, RenderEnvironment, RenderPlan, Renderer } from "./plan.js";
import { header } from "./plan.js";
import { standardsWithinSizeCap } from "./standards-cap.js";

export const ANTIGRAVITY_DIRS = {
  standard: ".agents/rules",
  skill: ".agents/skills",
  agent: ".agents/agents",
  /** The full text of a standard its rule only summarises: outside `.agents/rules`, so it is no rule itself. */
  fullText: ".agents/tempa-standards",
} as const;

/** Antigravity's limit per rule file, in bytes. */
export const ANTIGRAVITY_RULE_MAX_BYTES = 24_000;

/** The always-on context files Codex's and Gemini's renders write and Antigravity reads (TEMPA-180). */
const SHARED_CONTEXT_FILES = ["AGENTS.md", "GEMINI.md"];

/**
 * Claude Code's tool names as Antigravity's: `claudeCodeNames` in harness/tools.ts the other way round, the first
 * name per tool (the docs' `view_file`, not `read_file`, which `agy -p` gave one model, TEMPA-185).
 */
const ANTIGRAVITY_TOOL_NAMES: Readonly<Record<string, string>> = Object.fromEntries(
  Object.entries(ANTIGRAVITY_TOOLS.claudeCodeNames ?? {})
    .reverse()
    .map(([agy, claude]) => [claude, agy]),
);

/** Claude Code agent frontmatter Antigravity has no use for: its model aliases (`sonnet`) are not Antigravity's. */
const CLAUDE_ONLY_AGENT_KEYS = ["model", "color"];

type Skipped = RenderPlan["skipped"];

const hasKey = (lines: string[], key: string) => lines.some((l) => new RegExp(`^${key}\\s*:`).test(l));
const bytes = (text: string) => Buffer.byteLength(text, "utf8");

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

/** A rule's frontmatter: locked standards and those without `paths` always on, the others on their globs. */
function ruleFrontmatter(asset: Asset): string[] {
  const lines = splitFrontmatter(asset.content).frontmatter ?? [];
  const description =
    asset.description?.trim().split("\n")[0] || frontmatterValue(lines, "description") || asset.name;
  const globs = asset.why?.mode === "locked" ? undefined : pathsOf(lines);
  return [
    `trigger: ${globs ? "glob" : "always_on"}`,
    `description: ${yamlString(description)}`,
    ...(globs ? [`globs: ${JSON.stringify(globs.join(","))}`] : []),
  ];
}

/**
 * A standard as an Antigravity rule. Over Antigravity's 24,000 bytes, the rule summarises it with a pointer to its
 * full text (`standards-within-size-cap`), which the renderer writes beside it. Pure.
 */
export function ruleMarkdown(
  asset: Asset,
  profileVersion: string,
): { content: string; fullTextPath?: string } {
  const { body } = splitFrontmatter(asset.content);
  const front = `---\n${ruleFrontmatter(asset).join("\n")}\n---\n`;
  const content = renderMarkdown({ ...asset, content: `${front}${body}` }, "standard", profileVersion);
  if (bytes(content) <= ANTIGRAVITY_RULE_MAX_BYTES) return { content };
  const fullTextPath = `${ANTIGRAVITY_DIRS.fullText}/${asset.name}.md`;
  const packed = standardsWithinSizeCap([asset], {
    capBytes: ANTIGRAVITY_RULE_MAX_BYTES - bytes(front),
    preamble: header(profileVersion, asset.content_hash),
    fullTextPath: () => fullTextPath,
  });
  return { content: `${front}${packed.content}`, fullTextPath };
}

/**
 * An agent as an Antigravity subagent: `name` `tempa-<name>`, Claude Code's tools as Antigravity's (tools without
 * an Antigravity name, MCP tools included, are dropped and reported, since an unknown name can hang the subagent),
 * offered as a subagent and not as a main agent, Claude-only keys dropped. Pure.
 */
export function agentMarkdown(
  asset: Asset,
  profileVersion: string,
): { content: string; dropped: string[]; droppedTools: string[] } {
  const { frontmatter, body } = splitFrontmatter(asset.content);
  let lines = frontmatter ?? [];
  const dropped = CLAUDE_ONLY_AGENT_KEYS.filter((k) => hasKey(lines, k));
  for (const key of [...dropped, "subagent", "mainAgent"]) lines = removeFrontmatterKey(lines, key);
  const tools = toolsOf(lines);
  const droppedTools: string[] = [];
  if (tools) {
    lines = removeFrontmatterKey(lines, "tools");
    const mapped = tools.flatMap((t) => {
      const name = ANTIGRAVITY_TOOL_NAMES[t];
      if (!name) droppedTools.push(t);
      return name ? [name] : [];
    });
    // An agent left with no tool at all is written with an empty list, never without the key.
    lines = [...lines, `tools: ${JSON.stringify([...new Set(mapped)])}`];
  }
  lines = [...lines, "subagent: true", "mainAgent: false"];
  const content = `---\n${lines.join("\n")}\n---\n${body}`;
  return { content: renderMarkdown({ ...asset, content }, "agent", profileVersion), dropped, droppedTools };
}

function valid(assets: Asset[], skipped: Skipped): Asset[] {
  return assets.filter((a) => {
    if (NAME_PATTERN.test(a.name)) return true;
    skipped.push({ asset: a.name, reason: "invalid name" });
    return false;
  });
}

/** The always-on file a Tempa render of Codex or Gemini wrote here, which Antigravity reads with the standards. */
export function sharedStandards(env: RenderEnvironment | undefined): string | undefined {
  const codex = new Set(env?.codexFiles ?? []);
  const gemini = new Set(env?.geminiFiles ?? []);
  for (const name of SHARED_CONTEXT_FILES) {
    if (codex.has(name)) return `Codex's ${name}`;
    if (gemini.has(name)) return `Gemini CLI's ${name}`;
  }
  return undefined;
}

function standardsFiles(standards: Asset[], v: string, env: RenderEnvironment | undefined, skipped: Skipped) {
  if (!standards.length) return [];
  const shared = sharedStandards(env);
  if (shared) {
    skipped.push({ asset: "standards", reason: `Antigravity reads them from ${shared}` });
    // Both always on: Tempa cannot take one away, since each belongs to the harness that reads it.
    if (env?.codexFiles?.includes("AGENTS.md") && env.geminiFiles?.includes("GEMINI.md"))
      skipped.push({
        asset: "standards",
        reason:
          "Antigravity reads Codex's AGENTS.md and Gemini CLI's GEMINI.md, so it sees them twice; set Gemini's " +
          "context.fileName to AGENTS.md to keep one",
      });
    return [];
  }
  const files: PlannedFile[] = [];
  for (const s of standards) {
    const { content, fullTextPath } = ruleMarkdown(s, v);
    files.push({
      path: `${ANTIGRAVITY_DIRS.standard}/tempa-${s.name}.md`,
      content,
      kind: "standard",
      asset: s.name,
    });
    if (!fullTextPath) continue;
    files.push({
      path: fullTextPath,
      content: renderMarkdown(s, "standard", v),
      kind: "standard",
      asset: s.name,
    });
    skipped.push({
      asset: s.name,
      reason: `over Antigravity's ${ANTIGRAVITY_RULE_MAX_BYTES} bytes per rule: summarised, full text in ${fullTextPath}`,
    });
  }
  return files;
}

export function planAntigravity(profile: Profile, env?: RenderEnvironment): RenderPlan {
  const v = profile.version;
  const skipped: Skipped = [];
  const handedOver: string[] = [];
  const files = standardsFiles(valid(profile.standards ?? [], skipped), v, env, skipped);

  // Codex renders the same `.agents/skills/tempa-<name>/`: a skill its render holds is Codex's, and shows once.
  const codex = new Set(env?.codexFiles ?? []);
  const addSkill = (skill: Asset) => {
    const rendered = skillFiles(ANTIGRAVITY_DIRS.skill, skill, v);
    const theirs = rendered.files[0]?.path ?? "";
    if (codex.has(theirs)) {
      handedOver.push(...rendered.files.map((f) => f.path));
      skipped.push({ asset: skill.name, reason: `Antigravity reads Codex's ${theirs}` });
      return;
    }
    files.push(...rendered.files);
    skipped.push(...rendered.skipped);
  };
  const skills = valid(profile.skills ?? [], skipped);
  for (const skill of skills) addSkill(skill);
  const commands = commandsAsSkills(valid(profile.commands ?? [], skipped), skills);
  skipped.push(...commands.skipped);
  for (const skill of commands.skills) addSkill(skill);

  for (const agent of valid(profile.agents ?? [], skipped)) {
    const { content, dropped, droppedTools } = agentMarkdown(agent, v);
    files.push({
      path: `${ANTIGRAVITY_DIRS.agent}/tempa-${agent.name}.md`,
      content,
      kind: "agent",
      asset: agent.name,
    });
    if (dropped.length)
      skipped.push({ asset: agent.name, reason: `as an Antigravity agent without ${dropped.join(", ")}` });
    if (droppedTools.length)
      skipped.push({
        asset: agent.name,
        reason: `tools without an Antigravity name left out: ${droppedTools.join(", ")}`,
      });
  }

  // The shell ask and deny rules, and Tempa's MCP server, in the CLI's user settings (TEMPA-179, TEMPA-181).
  const permissions = antigravitySettings(profile);
  skipped.push(...permissions.skipped);
  return {
    harness: "antigravity",
    profileVersion: v,
    files,
    settings: [permissions.settings],
    skipped,
    handedOver,
  };
}

export const antigravityRenderer: Renderer = { id: "antigravity", plan: planAntigravity };
