// What a profile looks like on disk for Claude Code: the Claude Code implementation of the neutral renderer
// interface (plan.ts). Pure: no I/O, so it is easy to test. A golden test keeps its output byte for byte.
import type { Asset, Profile } from "../generated/index.js";
import type { ContentVariable } from "../telemetry/claude-settings.js";
import { CONTENT_VARIABLES } from "../telemetry/claude-settings.js";
import { NAME_PATTERN, renderMarkdown, safeRelativePath } from "./markdown.js";
import type {
  AssetKind,
  JsonSettingsMerge,
  PlannedFile,
  RenderEnvironment,
  RenderPlan,
  Renderer,
} from "./plan.js";
import { header } from "./plan.js";

export {
  NAME_PATTERN,
  renderMarkdown,
  safeRelativePath,
  setFrontmatterKey,
  splitFrontmatter,
} from "./markdown.js";
export type { AssetKind, PlannedFile, RenderPlan } from "./plan.js";
export { header, sha256 } from "./plan.js";

export const HEADER_MARKER = "<!-- tempa: managed by Tempa";
export const SETTINGS_PATH = ".claude/settings.local.json";

export interface PermissionRules {
  allow: string[];
  ask: string[];
  deny: string[];
}

const DIRS: Record<AssetKind, string> = {
  standard: ".claude/rules",
  skill: ".claude/skills",
  command: ".claude/commands",
  agent: ".claude/agents",
};

/**
 * The profile's ask and deny rules as Tempa's part of `.claude/settings.local.json`. Allow rules are not rendered
 * (TEMPA-213): an allow rule skips Claude Code's own prompt, so they stay the developer's choice, as for Codex and
 * the Gemini CLI. Allow rules an older CLI wrote are removed on the next render (Tempa owned them).
 */
export function permissionsMerge(rules: PermissionRules): JsonSettingsMerge {
  return {
    format: "json",
    path: SETTINGS_PATH,
    what: "permission rules",
    lists: (["ask", "deny"] as const).map((list) => ({
      key: ["permissions", list],
      entries: [...rules[list]],
    })),
  };
}

/**
 * Off values for the content capture variables the user settings switch on but this repo's profile does not opt in
 * to (#590). Claude Code honours only off values from a repo's settings, and they beat the user settings (not the
 * shell, `--settings` or managed settings; ingest drops that content anyway). Nothing when there is nothing to
 * switch off: Claude Code shows a notice at startup for every telemetry variable a repo's settings set.
 */
export function contentOffValues(
  profile: Profile,
  userContentOn: readonly string[] = [],
): Record<string, string> {
  const off: Record<string, string> = {};
  for (const name of userContentOn) {
    const covered = CONTENT_VARIABLES[name as ContentVariable];
    if (covered && !profile.telemetry[covered]) off[name] = "0";
  }
  return off;
}

/** The off values as Tempa's keys in the `env` block of settings.local.json; none: no `values` at all. */
function contentMerge(
  profile: Profile,
  userContentOn?: readonly string[],
): Pick<JsonSettingsMerge, "values"> {
  const off = contentOffValues(profile, userContentOn);
  return Object.keys(off).length ? { values: [{ key: ["env"], values: off }] } : {};
}

export const ALLOW_RULES_SKIPPED =
  "allow rules are left to Claude Code's own permission settings; Tempa's hook applies the policies";

export function planClaudeCode(profile: Profile, env?: RenderEnvironment): RenderPlan {
  const files: PlannedFile[] = [];
  const skipped: RenderPlan["skipped"] = [];
  const v = profile.version;
  const groups: [AssetKind, Asset[]][] = [
    ["standard", profile.standards ?? []],
    ["skill", profile.skills ?? []],
    ["command", profile.commands ?? []],
    ["agent", profile.agents ?? []],
  ];
  for (const [kind, assets] of groups) {
    for (const asset of assets) {
      if (!NAME_PATTERN.test(asset.name)) {
        skipped.push({ asset: asset.name, reason: "invalid name" });
        continue;
      }
      const content = renderMarkdown(asset, kind, v);
      if (kind !== "skill") {
        files.push({ path: `${DIRS[kind]}/tempa-${asset.name}.md`, content, kind, asset: asset.name });
        continue;
      }
      const dir = `${DIRS.skill}/tempa-${asset.name}`;
      files.push({ path: `${dir}/SKILL.md`, content, kind, asset: asset.name });
      for (const [rel, text] of Object.entries(asset.files ?? {})) {
        const safe = safeRelativePath(rel);
        if (!safe) {
          skipped.push({ asset: asset.name, reason: `unsafe file path ${rel}` });
          continue;
        }
        const extra = safe.toLowerCase().endsWith(".md")
          ? `${header(v, asset.content_hash)}\n\n${text}`
          : text;
        files.push({ path: `${dir}/${safe}`, content: extra, kind, asset: asset.name });
      }
    }
  }
  const permissions = profile.permissions ?? { allow: [], ask: [], deny: [] };
  if (permissions.allow.length) skipped.push({ asset: "permissions", reason: ALLOW_RULES_SKIPPED });
  return {
    harness: "claude-code",
    profileVersion: v,
    files,
    settings: [{ ...permissionsMerge(permissions), ...contentMerge(profile, env?.userContentOn) }],
    skipped,
  };
}

export const claudeCodeRenderer: Renderer = { id: "claude-code", plan: planClaudeCode };
