// What changed in a repo's profile since the developer last saw it (TEMPA-213): the parts that decide what the agent
// may do (permission rules, the policies the hook applies, skills, commands and agents, MCP endpoints). SessionStart
// and `tempa sync` tell the developer, so a profile change never reaches their agent unseen. The facts and the diff
// are pure; the last announced facts live next to the repo's cached profile.
import { join } from "node:path";

import { cacheDir } from "./cache.js";
import type { Context } from "./context.js";
import { readJsonLenient, writeJsonAtomic } from "./fsutil.js";
import type { Profile } from "./generated/index.js";

export interface ProfileFacts {
  permissions: { allow: string[]; ask: string[]; deny: string[] };
  default_decision: string;
  policies: string[];
  /** Skills, commands and agents by `<kind> <name>`, with their content hash. */
  assets: Record<string, string>;
  /** MCP endpoints by name: the URL, and the tool allowlist (`*` for every tool). */
  mcp: Record<string, string>;
}

const ANNOUNCED_FILE = "announced.json";
const MAX_ITEMS = 12;

export function profileFacts(profile: Profile): ProfileFacts {
  const assets: Record<string, string> = {};
  for (const [kind, list] of [
    ["skill", profile.skills],
    ["command", profile.commands],
    ["agent", profile.agents],
  ] as const) {
    for (const a of list ?? []) assets[`${kind} ${a.name}`] = a.content_hash;
  }
  const mcp: Record<string, string> = {};
  for (const m of profile.mcp ?? []) mcp[m.name] = `${m.url} ${m.tools ? m.tools.join(",") : "*"}`;
  const p = profile.permissions ?? { allow: [], ask: [], deny: [] };
  return {
    permissions: { allow: [...p.allow], ask: [...p.ask], deny: [...p.deny] },
    default_decision: profile.policies.default_decision,
    policies: profile.policies.bundles.map((b) => b.name),
    assets,
    mcp,
  };
}

function added(before: string[], after: string[]): string[] {
  return after.filter((x) => !before.includes(x));
}

function permissionChanges(before: ProfileFacts, after: ProfileFacts): string[] {
  const out: string[] = [];
  for (const list of ["allow", "ask", "deny"] as const) {
    for (const rule of added(before.permissions[list], after.permissions[list])) out.push(`+${list} ${rule}`);
    for (const rule of added(after.permissions[list], before.permissions[list])) out.push(`-${list} ${rule}`);
  }
  return out;
}

function policyChanges(before: ProfileFacts, after: ProfileFacts): string[] {
  const out: string[] = [];
  if (before.default_decision !== after.default_decision)
    out.push(`default ${before.default_decision} → ${after.default_decision}`);
  for (const name of added(before.policies, after.policies)) out.push(`+${name}`);
  for (const name of added(after.policies, before.policies)) out.push(`-${name}`);
  return out;
}

function keyedChanges(
  before: Record<string, string>,
  after: Record<string, string>,
  show: (key: string) => string,
  changed: (key: string) => string,
  addedText: (key: string) => string,
): string[] {
  const out: string[] = [];
  for (const key of Object.keys(after)) {
    if (!(key in before)) out.push(`+${addedText(key)}`);
    else if (before[key] !== after[key]) out.push(`~${changed(key)}`);
  }
  for (const key of Object.keys(before)) if (!(key in after)) out.push(`-${show(key)}`);
  return out;
}

function mcpUrl(facts: ProfileFacts, name: string): string {
  return (facts.mcp[name] ?? "").split(" ")[0] ?? "";
}

function clipItems(items: string[]): string {
  if (items.length <= MAX_ITEMS) return items.join(", ");
  return `${items.slice(0, MAX_ITEMS).join(", ")} and ${items.length - MAX_ITEMS} more`;
}

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The first profile seen for a repo, in one line. */
function firstProfile(facts: ProfileFacts): string {
  const p = facts.permissions;
  const assets = Object.keys(facts.assets);
  return [
    count(p.allow.length + p.ask.length + p.deny.length, "permission rule", "permission rules"),
    count(facts.policies.length, "policy bundle", "policy bundles"),
    count(assets.filter((a) => a.startsWith("skill ")).length, "skill", "skills"),
    count(assets.filter((a) => !a.startsWith("skill ")).length, "command or agent", "commands and agents"),
    count(Object.keys(facts.mcp).length, "MCP endpoint", "MCP endpoints"),
  ].join(", ");
}

/**
 * What changed between two profiles, one line per area; empty when nothing that decides what the agent may do
 * changed. Without `before` (the first profile for the repo), a one-line summary.
 */
export function describeProfileChanges(before: ProfileFacts | undefined, after: ProfileFacts): string[] {
  if (!before) return [`first profile for this repo: ${firstProfile(after)}`];
  const name = (key: string) => key.replace(/^(skill|command|agent) /, "");
  const areas: [string, string[]][] = [
    ["permissions", permissionChanges(before, after)],
    ["policies", policyChanges(before, after)],
    ["skills, commands and agents", keyedChanges(before.assets, after.assets, name, name, name)],
    [
      "MCP",
      keyedChanges(
        before.mcp,
        after.mcp,
        (n) => n,
        (n) =>
          mcpUrl(before, n) === mcpUrl(after, n) ? `${n} (tools changed)` : `${n} (now ${mcpUrl(after, n)})`,
        (n) => `${n} (${mcpUrl(after, n)})`,
      ),
    ],
  ];
  return areas.filter(([, items]) => items.length).map(([area, items]) => `${area}: ${clipItems(items)}`);
}

function announcedPath(ctx: Context, repoKey: string): string {
  return join(cacheDir(ctx, repoKey), ANNOUNCED_FILE);
}

/**
 * The changes since the profile the developer was last told about for this repo, one line per area, and
 * remember this profile as told; undefined for the first profile of the repo. A failure to remember only means
 * telling again.
 */
export function recordProfileChanges(ctx: Context, repoKey: string, profile: Profile): string[] | undefined {
  const facts = profileFacts(profile);
  const before = readJsonLenient<ProfileFacts>(announcedPath(ctx, repoKey));
  const known = before?.permissions ? before : undefined;
  try {
    writeJsonAtomic(announcedPath(ctx, repoKey), facts, { mode: 0o600, dirMode: 0o700 });
  } catch {
    // told again next time
  }
  return known ? describeProfileChanges(known, facts) : undefined;
}

/**
 * The changes since the profile the developer was last told about for this repo, as one message, and remember
 * this profile as told. Undefined when nothing changed.
 */
export function announceProfileChanges(
  ctx: Context,
  repoKey: string,
  repoName: string | null,
  profile: Profile,
): string | undefined {
  const lines = recordProfileChanges(ctx, repoKey, profile);
  const where = repoName ?? "this directory";
  if (!lines) return `Tempa: first profile for ${where}: ${firstProfile(profileFacts(profile))}.`;
  if (!lines.length) return undefined;
  return `Tempa profile changes for ${where} since the last sync: ${lines.join("; ")}.`;
}
