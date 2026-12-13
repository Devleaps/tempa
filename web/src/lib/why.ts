/**
 * Rendering the why of an effective profile: where each item comes from, its mode and config version, and
 * the grouping of a profile into sections. Pure, so it is tested without React.
 */
import type { Asset, McpEndpoint, Mode, PolicyBundle, Profile, Setting, Why } from "@/generated";
import type { ChainAction, ChainStep, EffectiveSources, ItemChain, RuleSources } from "./api-types";

export const MODES: readonly Mode[] = ["locked", "extendable", "open"];

export const MODE_INFO: Record<Mode, { label: string; description: string }> = {
  locked: { label: "Locked", description: "Lower levels may not change or remove it." },
  extendable: { label: "Extendable", description: "Lower levels may add to it, not remove from it." },
  open: { label: "Open", description: "Lower levels may add, remove or override." },
};

export function modeInfo(mode: string): { label: string; description: string } {
  return MODE_INFO[mode as Mode] ?? { label: mode, description: "Unknown mode." };
}

/** The node id at the end of a dotted path (`devleaps.opco-nl` → `opco-nl`). */
export function nodeIdOf(path: string): string {
  const parts = path.split(".");
  return parts[parts.length - 1] ?? path;
}

/** Ancestors from the tenant down, as `{id, path}` (`a.b.c` → a, a.b, a.b.c). */
export function pathChain(path: string): { id: string; path: string }[] {
  const parts = path.split(".").filter(Boolean);
  return parts.map((id, i) => ({ id, path: parts.slice(0, i + 1).join(".") }));
}

/** Git shas shown short; anything else (a fixture name) as is. */
export function shortSha(version: string | null | undefined): string {
  if (!version) return "—";
  // With a config overlay the version is "<config sha>+<overlay sha>" (docs/config.md): shorten both.
  return version
    .split("+")
    .map((part) => (/^[0-9a-f]{12,}$/i.test(part) ? part.slice(0, 7) : part))
    .join("+");
}

/** One line describing the why, for titles and screen readers. */
export function describeWhy(why: Why): string {
  return `Set at ${why.node} (${modeInfo(why.mode).label.toLowerCase()}) in config version ${shortSha(why.version)}`;
}

/** Was this item set on the node being viewed, or inherited from above? */
export function isInherited(why: Pick<Why, "node">, nodePath: string): boolean {
  return why.node !== nodePath;
}

export type SectionKey =
  "standards" | "skills" | "commands" | "agents" | "policies" | "mcp" | "permissions" | "settings";

export interface ProfileItem {
  key: string;
  name: string;
  description?: string | null;
  why: Why;
  /** Config repo path of the item's file, when known. */
  source?: string;
  asset?: Asset;
  mcp?: McpEndpoint;
  bundle?: PolicyBundle;
  setting?: Setting;
  /** Every level on the path that touched it (TEMPA-273), when the API sent the chains. */
  chain?: ItemChain;
}

export interface RemovedItem {
  name: string;
  chain: ItemChain;
}

export interface ProfileSection {
  key: SectionKey;
  title: string;
  /** Items with a why; permissions have none and come as `rules`. */
  items: ProfileItem[];
  /** Items a level on the path added and a lower one removed (or that a lock kept out). */
  removed: RemovedItem[];
  rules?: { allow: string[]; ask: string[]; deny: string[] };
  /** Per rule the dotted path of the level that set it. */
  ruleSources?: RuleSources;
  note?: string;
}

/** What the API traces besides the profile (TEMPA-273). */
export interface ProfileTrace {
  chains?: Record<string, Record<string, ItemChain>> | null;
  ruleSources?: RuleSources | null;
}

export const CHAIN_ACTIONS: Record<ChainAction, string> = {
  added: "Added",
  overridden: "Overrode",
  removed: "Removed",
  locked: "Locked the list",
  kept: "Added again, no change",
  set: "Set",
  refused: "Tried to change it, not allowed",
};

/** One step of an item's chain as a sentence, for titles and screen readers. */
export function describeStep(step: ChainStep): string {
  const action = CHAIN_ACTIONS[step.action] ?? step.action;
  return `${action} at ${step.node} (${modeInfo(step.mode).label.toLowerCase()})`;
}

/** The level that set a permission rule, or null when the API did not say. */
export function ruleSource(
  sources: RuleSources | undefined,
  kind: keyof RuleSources,
  rule: string,
): string | null {
  return sources?.[kind]?.[rule] ?? null;
}

function withChains(section: Omit<ProfileSection, "removed">, trace: ProfileTrace): ProfileSection {
  const chains = trace.chains?.[section.key] ?? {};
  const shown = new Set(section.items.map((i) => i.name));
  return {
    ...section,
    items: section.items.map((i) => (chains[i.name] ? { ...i, chain: chains[i.name] } : i)),
    removed: Object.entries(chains)
      .filter(([name, chain]) => !chain.present && !shown.has(name))
      .map(([name, chain]) => ({ name, chain }))
      .sort((a, b) => a.name.localeCompare(b.name)),
    ...(section.rules && trace.ruleSources ? { ruleSources: trace.ruleSources } : {}),
  };
}

export const SECTION_TITLES: Record<SectionKey, string> = {
  standards: "Standards",
  skills: "Skills",
  commands: "Commands",
  agents: "Subagents",
  policies: "Policies",
  mcp: "MCP endpoints",
  permissions: "Permissions",
  settings: "Settings",
};

function assetItems(assets: Asset[], sources: Record<string, string> | undefined): ProfileItem[] {
  return assets.map((a) => ({
    key: a.name,
    name: a.name,
    description: a.description,
    why: a.why,
    source: sources?.[a.name],
    asset: a,
  }));
}

/** The profile as the sections the page shows, in a fixed order, with each item's chain when traced. */
export function profileSections(
  profile: Profile,
  sources?: EffectiveSources,
  trace: ProfileTrace = {},
): ProfileSection[] {
  return baseSections(profile, sources).map((s) => withChains(s, trace));
}

function baseSections(profile: Profile, sources?: EffectiveSources): Omit<ProfileSection, "removed">[] {
  const settings = Object.entries(profile.settings)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([name, setting]) => ({ key: name, name, why: setting.why, setting }));
  return [
    {
      key: "standards",
      title: SECTION_TITLES.standards,
      items: assetItems(profile.standards, sources?.standards),
    },
    { key: "skills", title: SECTION_TITLES.skills, items: assetItems(profile.skills, sources?.skills) },
    {
      key: "commands",
      title: SECTION_TITLES.commands,
      items: assetItems(profile.commands, sources?.commands),
    },
    { key: "agents", title: SECTION_TITLES.agents, items: assetItems(profile.agents, sources?.agents) },
    {
      key: "policies",
      title: SECTION_TITLES.policies,
      items: profile.policies.bundles.map((b) => ({
        key: b.name,
        name: b.name,
        why: b.why,
        source: sources?.policies[b.name],
        bundle: b,
      })),
      note:
        `When no policy matches a shell command: ${profile.policies.default_decision}.` +
        (profile.policies.allow_external_mcp ? " MCP servers outside Tempa are allowed." : ""),
    },
    {
      key: "mcp",
      title: SECTION_TITLES.mcp,
      items: profile.mcp.map((m) => ({
        key: m.name,
        name: m.name,
        description: m.description,
        why: m.why,
        source: sources?.mcp[m.name],
        mcp: m,
      })),
    },
    {
      key: "permissions",
      title: SECTION_TITLES.permissions,
      items: [],
      rules: profile.permissions,
      note: "Harness permission rules combine strictest-wins across levels: below a locked level only ask and deny rules are added.",
    },
    { key: "settings", title: SECTION_TITLES.settings, items: settings },
  ];
}

/** How many items each mode accounts for, for the summary line. */
export function modeCounts(sections: ProfileSection[]): Record<Mode, number> {
  const counts: Record<Mode, number> = { locked: 0, extendable: 0, open: 0 };
  for (const section of sections) {
    for (const item of section.items) {
      if (item.why.mode in counts) counts[item.why.mode] += 1;
    }
  }
  return counts;
}

/** A setting's value for display. */
export function formatSettingValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "on" : "off";
  if (typeof value === "string" || typeof value === "number") return String(value);
  return JSON.stringify(value);
}
