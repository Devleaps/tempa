// The SessionStart additionalContext: a short profile summary with pointers to the rendered files. Pure.
import type { Asset, Profile } from "../generated/index.js";
import { splitFrontmatter } from "../render/claude-code.js";

/** Claude Code saves longer strings to a file and shows only a 2,000-character preview. */
export const HARD_CAP = 10_000;
/** Keep the summary well under the cap (TEMPA-004 spike). */
export const TARGET = 6_000;

/** Where the harness's renderer puts each asset kind, as the summary's section titles. */
export interface SummaryLayout {
  standards: string;
  skills: string;
  commands: string;
  agents: string;
  /** How the harness names the tempa proxy's tools. */
  mcpTools: string;
  /** The standards' heading when nothing was rendered; by default it says the directory is not a git repo. */
  unrendered?: string;
}

export const CLAUDE_CODE_LAYOUT: SummaryLayout = {
  standards: "Standards (full text in .claude/rules/tempa-<name>.md, loaded as rules):",
  skills: "Skills (.claude/skills/tempa-<name>/):",
  commands: "Commands:",
  agents: "Agents (.claude/agents/):",
  mcpTools: "mcp__tempa__<endpoint>__<tool>",
};

/** GitHub Copilot (TEMPA-162): commands are rendered as skills, which the developer invokes as /tempa-<name>. */
export const COPILOT_LAYOUT: SummaryLayout = {
  standards:
    "Standards (full text in .github/instructions/tempa-<name>.instructions.md, loaded as instructions):",
  skills: "Skills (.github/skills/tempa-<name>/):",
  commands: "Commands (rendered as skills in .github/skills/tempa-<name>/):",
  agents: "Agents (.github/agents/tempa-<name>.agent.md):",
  mcpTools: "<endpoint>__<tool> on the tempa server",
};

/**
 * OpenAI Codex (TEMPA-144): standards in the root AGENTS.md (or AGENTS.override.md), commands rendered as skills,
 * agents as TOML spawned by their name `tempa_<name>`.
 */
export const CODEX_LAYOUT: SummaryLayout = {
  standards:
    "Standards (in AGENTS.md, or AGENTS.override.md where the repo commits its own; summarised ones point at .codex/tempa-standards/<name>.md):",
  skills: "Skills (.agents/skills/tempa-<name>/):",
  commands: "Commands (rendered as skills in .agents/skills/tempa-<name>/):",
  agents: "Agents (.codex/agents/tempa-<name>.toml, spawned as tempa_<name>):",
  mcpTools: "mcp__tempa__<endpoint>__<tool>",
};

/**
 * Gemini CLI (TEMPA-154): standards in the repo-root GEMINI.md (or the context file Gemini is set to read), skills
 * in .gemini/skills, commands as TOML in .gemini/commands, agents in .gemini/agents.
 */
export const GEMINI_LAYOUT: SummaryLayout = {
  standards:
    "Standards (in the repo-root GEMINI.md, or the context file Gemini reads here: AGENTS.md or TEMPA.md through context.fileName):",
  skills: "Skills (.gemini/skills/tempa-<name>/):",
  commands: "Commands (.gemini/commands/tempa-<name>.toml):",
  agents: "Agents (.gemini/agents/tempa-<name>.md):",
  mcpTools: "mcp_tempa_<endpoint>__<tool>",
};

/**
 * Antigravity (TEMPA-180): standards as rules in .agents/rules (or in the AGENTS.md or GEMINI.md Codex or Gemini
 * rendered here), skills and commands as skills in .agents/skills, agents in .agents/agents.
 */
export const ANTIGRAVITY_LAYOUT: SummaryLayout = {
  standards:
    "Standards (rules in .agents/rules/tempa-<name>.md, or in the AGENTS.md or GEMINI.md Codex or Gemini CLI rendered here; a summarised one points at .agents/tempa-standards/<name>.md):",
  skills: "Skills (.agents/skills/tempa-<name>/):",
  commands: "Commands (rendered as skills in .agents/skills/tempa-<name>/, offered as /tempa-<name>):",
  agents: "Agents (.agents/agents/tempa-<name>.md, as subagents):",
  mcpTools: "<endpoint>__<tool> on the tempa_tempa server",
};

export interface SummaryInput {
  profile: Profile;
  /** Files were rendered into the repo (git); otherwise standards go inline. */
  rendered: boolean;
  /** Set when the profile came from the cache because the control plane failed. */
  offlineSince?: string;
  /** Default Claude Code's. */
  layout?: SummaryLayout;
}

function describe(asset: Asset): string {
  if (asset.description) return asset.description;
  const { frontmatter, body } = splitFrontmatter(asset.content);
  const desc = frontmatter?.find((l) => /^description\s*:/.test(l))?.replace(/^description\s*:\s*/, "");
  if (desc) return desc.replace(/^["']|["']$/g, "");
  const heading = body.split("\n").find((l) => /^#+\s/.test(l));
  return heading ? heading.replace(/^#+\s*/, "") : "";
}

function list(title: string, items: string[]): string[] {
  return items.length ? [title, ...items.map((i) => `- ${i}`)] : [];
}

export function clip(text: string, max: number): string {
  if (text.length <= max) return text;
  const note = "\n[Tempa: summary shortened; run 'tempa status' for the whole profile]";
  return text.slice(0, max - note.length) + note;
}

export function profileSummary({
  profile,
  rendered,
  offlineSince,
  layout = CLAUDE_CODE_LAYOUT,
}: SummaryInput): string {
  const p = profile;
  const entry = (a: Asset, prefix: string) => {
    const d = describe(a);
    return `${prefix}${a.name}${d ? `: ${d}` : ""}`;
  };
  const lines: string[] = [
    `Tempa profile for ${p.node.path} (${p.tenant.name}), config ${p.version}, signed, valid until ${p.expires_at}.`,
  ];
  const notice = planNotice(p.tenant.notice);
  if (notice) lines.push(notice);
  if (offlineSince) {
    lines.push(
      `Tempa is offline: using the cached profile from ${offlineSince}; guardrails follow its offline rules.`,
    );
  }

  if (p.settings?.decision_trail?.value === true) {
    lines.push(
      "Decision trail: on. This whole session (prompts, answers, tool calls with their output, subagents) is kept as evidence, with or without a pull request, and linked to the commits it makes; secrets are removed first, and only auditors and platform owners read it.",
    );
  }

  // Guardrails first: they matter most if the text is ever cut.
  const guard: string[] = [];
  if (p.policies.bundles.length) {
    guard.push(
      `Policy bundles: ${p.policies.bundles.map((b) => b.name).join(", ")}. Tool calls are checked by Tempa; when one is denied, follow the reason and any guidance instead of working around it.`,
    );
  }
  if (p.permissions.deny.length) guard.push(`Denied: ${p.permissions.deny.join(", ")}`);
  if (p.permissions.ask.length) guard.push(`Ask before: ${p.permissions.ask.join(", ")}`);
  lines.push("", ...list("Guardrails:", guard));

  if (p.standards.length) {
    lines.push(
      "",
      rendered
        ? layout.standards
        : (layout.unrendered ??
            "Standards (this directory is not a git repo, so they are not rendered as files):"),
      ...p.standards.map((a) => entry(a, "- ")),
    );
  }
  lines.push(
    ...prefixBlank(
      list(
        layout.skills,
        p.skills.map((a) => entry(a, "tempa-")),
      ),
    ),
    ...prefixBlank(
      list(
        layout.commands,
        p.commands.map((a) => entry(a, "/tempa-")),
      ),
    ),
    ...prefixBlank(
      list(
        layout.agents,
        p.agents.map((a) => entry(a, "tempa-")),
      ),
    ),
  );
  if (p.mcp.length) {
    lines.push(
      "",
      `Shared context through the 'tempa' MCP server (tools named ${layout.mcpTools}):`,
      ...p.mcp.map((m) => `- ${m.name}${m.description ? `: ${m.description}` : ""}`),
      p.policies.allow_external_mcp
        ? "MCP servers from other providers may be used next to these; the harness's own permissions decide."
        : "Other MCP servers are blocked by Tempa.",
    );
  }

  let text = lines.join("\n");
  if (!rendered && p.standards.length) {
    // Outside git there are no rule files, so add the standards themselves while there is room.
    for (const s of p.standards) {
      const block = `\n\n--- Standard ${s.name} ---\n${splitFrontmatter(s.content).body.trim()}`;
      if (text.length + block.length > TARGET) break;
      text += block;
    }
  }
  return clip(text, HARD_CAP);
}

/** The longest plan notice the summary carries. */
export const NOTICE_CAP = 300;

/**
 * The tenant's plan notice (TEMPA-075): at most one line, only when the tenant turned it on and is over a
 * limit. Its first line only, capped, so the server can never put more than one line in a developer's session.
 */
export function planNotice(notice: string | null | undefined): string | null {
  const first = (notice ?? "").split(/\r?\n/, 1)[0]?.trim() ?? "";
  return first ? first.slice(0, NOTICE_CAP) : null;
}

function prefixBlank(lines: string[]): string[] {
  return lines.length ? ["", ...lines] : [];
}

export function noProfileContext(reason: string): string {
  return `Tempa has no profile for this session (${reason}). Company standards are not loaded. Tool calls follow Tempa's offline rules: the first one asks the developer, later ones are allowed.`;
}
