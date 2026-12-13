/**
 * The tree editor on a draft (TEMPA-085): pure helpers for its views. The editor reads the draft's tree as
 * structured data (`GET /v1/config/drafts/{id}/tree`) and changes it with operations
 * (`POST …/tree`): tempa-api writes the YAML and runs the validator, so nothing here decides what is valid;
 * these helpers only shape forms and explain the rules (kind order, what a mode above allows).
 */
import type { Profile, Why } from "@/generated";
import type {
  DraftTree,
  DraftTreeNode,
  GroupBindingEntry,
  NodeKindName,
  RawSetting,
  SettingMode,
  SettingSpec,
  TreeOperation,
} from "./api-types";

export const KIND_RANK: Record<NodeKindName, number> = { tenant: 0, opco: 1, dept: 2, team: 3, project: 4 };
const CHILD_KINDS: Exclude<NodeKindName, "tenant">[] = ["opco", "dept", "team", "project"];

/** The kinds a node of `kind` may have as children: any kind below it (a level may be skipped). */
export function childKinds(kind: NodeKindName): Exclude<NodeKindName, "tenant">[] {
  return CHILD_KINDS.filter((k) => KIND_RANK[k] > KIND_RANK[kind]);
}

/** A node id as tempa-api accepts it: lowercase letters, digits and hyphens. */
export function validNodeId(id: string): boolean {
  return /^[a-z0-9][a-z0-9-]*$/.test(id) && id.length <= 64;
}

export interface TreeItem {
  node: DraftTreeNode;
  depth: number;
  children: TreeItem[];
}

/** The draft's nodes nested from the tenant down; children by kind, then name. */
export function nestTree(nodes: DraftTreeNode[]): TreeItem[] {
  const byParent = new Map<string | null, DraftTreeNode[]>();
  for (const node of nodes) {
    const list = byParent.get(node.parent) ?? [];
    list.push(node);
    byParent.set(node.parent, list);
  }
  const build = (parent: string | null, depth: number): TreeItem[] =>
    (byParent.get(parent) ?? [])
      .slice()
      .sort((a, b) => KIND_RANK[a.kind] - KIND_RANK[b.kind] || a.name.localeCompare(b.name))
      .map((node) => ({ node, depth, children: build(node.id, depth + 1) }));
  return build(null, 0);
}

/** The ids of a node and every node below it. */
export function subtree(nodes: DraftTreeNode[], id: string): Set<string> {
  return new Set(nodes.filter((n) => n.path.includes(id)).map((n) => n.id));
}

/** Where a node may move: not into its own subtree, not where it is, and only under a kind above its own. */
export function moveTargets(nodes: DraftTreeNode[], id: string): DraftTreeNode[] {
  const node = nodes.find((n) => n.id === id);
  if (!node || node.kind === "tenant") return [];
  const own = subtree(nodes, id);
  return nodes.filter(
    (n) => !own.has(n.id) && n.id !== node.parent && KIND_RANK[n.kind] < KIND_RANK[node.kind],
  );
}

/** Why deleting a node needs `force`, or null: its children (all of the subtree) and repos. */
export function deleteBlockers(nodes: DraftTreeNode[], id: string): { below: number; repos: number } | null {
  const node = nodes.find((n) => n.id === id);
  if (!node) return null;
  const below = subtree(nodes, id).size - 1;
  return below || node.repos.length ? { below, repos: node.repos.length } : null;
}

export interface Level {
  node: string;
  mode: SettingMode;
  setting: RawSetting;
}

/** The levels above a node that set a setting, from the tenant down (a level without a mode has the
 * setting's default mode, as the validator reads it). */
export function levelsAbove(tree: DraftTree, id: string, spec: SettingSpec): Level[] {
  const node = tree.nodes.find((n) => n.id === id);
  if (!node) return [];
  return node.path
    .slice(0, -1)
    .map((ancestor) => tree.nodes.find((n) => n.id === ancestor))
    .filter((n): n is DraftTreeNode => !!n && spec.key in n.settings)
    .map((n) => {
      const setting = n.settings[spec.key]!;
      return { node: n.id, mode: setting.mode ?? spec.default_mode, setting };
    });
}

/**
 * What the levels above let this node do with a setting: a lock anywhere above wins; otherwise the nearest
 * level's mode. Null when no level above sets it (anything the setting's modes allow).
 */
export function constraint(
  spec: SettingSpec,
  levels: Level[],
): { node: string; mode: SettingMode; help: string } | null {
  const locked = levels.find((l) => l.mode === "locked");
  const level = locked ?? levels[levels.length - 1];
  if (!level) return null;
  return { node: level.node, mode: level.mode, help: spec.inheritance[level.mode] ?? "" };
}

/** Items the levels above add to a list setting: what a lower level could remove. */
export function itemsAbove(levels: Level[]): string[] {
  const items: string[] = [];
  for (const level of levels) {
    for (const item of level.setting.add ?? []) if (!items.includes(item)) items.push(item);
  }
  return items;
}

/** A value for display. */
export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "on" : "off";
  if (typeof value === "string" || typeof value === "number") return String(value);
  return JSON.stringify(value);
}

/** A setting as a node's file sets it, in one line: "open · +python-fastapi −tdd-workflow". */
export function settingSummary(spec: SettingSpec, setting: RawSetting): string {
  const mode = setting.mode ?? spec.default_mode;
  const parts: string[] = [];
  if (spec.shape === "list") {
    parts.push(...(setting.add ?? []).map((i) => `+${i}`), ...(setting.remove ?? []).map((i) => `−${i}`));
  } else if (spec.shape === "entries") {
    const count = entriesOf(setting).length;
    if (count) parts.push(count === 1 ? "1 exception" : `${count} exceptions`);
  } else if (spec.shape === "object") {
    for (const field of ["allow", "ask", "deny"] as const) {
      const rules = setting[field] ?? [];
      if (rules.length) parts.push(`${field}: ${rules.join(", ")}`);
    }
  } else {
    parts.push(formatValue(setting.value));
  }
  return parts.length ? `${mode} · ${parts.join(" ")}` : mode;
}

/** Items typed one per line (or separated by commas), trimmed, without blanks or repeats. */
export function parseItems(text: string, separator: RegExp = /[\n,]/): string[] {
  const items = text
    .split(separator)
    .map((s) => s.trim())
    .filter(Boolean);
  return [...new Set(items)];
}

/** Permission rules contain commas (`Bash(git push:*)` does not, but patterns may): one rule per line. */
export function parseRules(text: string): string[] {
  return parseItems(text, /\n/);
}

/** The form of one setting's editor. */
export interface SettingForm {
  mode: SettingMode;
  add: string[];
  remove: string[];
  allow: string;
  ask: string;
  deny: string;
  /** value settings: the text typed (duration, select) or JSON (json widget). */
  text: string;
  /** toggle settings. */
  flag: boolean;
}

/** The entries of a setting of shape `entries` (policy_exceptions): objects in `add`, not names. */
export function entriesOf(setting: RawSetting | undefined): unknown[] {
  const add: unknown = setting?.add;
  return Array.isArray(add) ? add : [];
}

/** The form for a setting, from what the node sets (or the defaults when it sets nothing). */
export function settingForm(spec: SettingSpec, setting: RawSetting | undefined): SettingForm {
  const value =
    spec.shape === "entries"
      ? entriesOf(setting)
      : setting && "value" in setting
        ? setting.value
        : spec.default;
  return {
    mode: setting?.mode ?? spec.default_mode,
    add: spec.shape === "list" ? (setting?.add ?? []) : [],
    remove: setting?.remove ?? [],
    allow: (setting?.allow ?? []).join("\n"),
    ask: (setting?.ask ?? []).join("\n"),
    deny: (setting?.deny ?? []).join("\n"),
    text:
      spec.widget === "json" ? JSON.stringify(value ?? null, null, 2) : value == null ? "" : String(value),
    flag: value === true,
  };
}

/** The `set_setting` operation a form makes, or the reason it cannot (JSON that does not parse). */
export function settingOperation(
  node: string,
  spec: SettingSpec,
  form: SettingForm,
): { op: TreeOperation } | { error: string } {
  const base = { op: "set_setting" as const, node, key: spec.key, mode: form.mode };
  if (spec.shape === "list") return { op: { ...base, add: form.add, remove: form.remove } };
  if (spec.shape === "entries") {
    let entries: unknown;
    try {
      entries = JSON.parse(form.text || "[]");
    } catch {
      return { error: `${spec.label}: the list is not valid JSON.` };
    }
    if (!Array.isArray(entries) || !entries.every((e) => typeof e === "object" && e !== null)) {
      return { error: `${spec.label}: give a JSON list of objects.` };
    }
    return { op: { ...base, add: entries as Record<string, unknown>[] } };
  }
  if (spec.shape === "object") {
    return {
      op: { ...base, allow: parseRules(form.allow), ask: parseRules(form.ask), deny: parseRules(form.deny) },
    };
  }
  if (spec.widget === "toggle") return { op: { ...base, value: form.flag } };
  if (spec.widget === "json") {
    try {
      return { op: { ...base, value: JSON.parse(form.text) as unknown } };
    } catch {
      return { error: `${spec.label}: the value is not valid JSON.` };
    }
  }
  return { op: { ...base, value: form.text.trim() } };
}

/** The choices of a `select` setting, from its value schema's enum. */
export function enumChoices(spec: SettingSpec): string[] {
  const choices = spec.value_schema.enum;
  return Array.isArray(choices) ? choices.map(String) : [];
}

/** Group bindings as the API takes them: trimmed ids, blanks dropped, `default` only when true. */
export function cleanGroups(groups: GroupBindingEntry[]): GroupBindingEntry[] {
  return groups
    .map((g) => ({ id: g.id.trim(), role: g.role, ...(g.default ? { default: true } : {}) }))
    .filter((g) => g.id);
}

const PROFILE_LIST: Record<string, (p: Profile) => { name: string; why: Why }[]> = {
  standards: (p) => p.standards,
  skills: (p) => p.skills,
  commands: (p) => p.commands,
  agents: (p) => p.agents,
  mcp: (p) => p.mcp,
  policies: (p) => p.policies.bundles,
};

export interface Effective {
  /** What applies on the node with the draft, for display. */
  text: string;
  /** Where each part comes from: per item for lists, one for a value; none for permissions. */
  why: { label: string; why: Why }[];
}

/** A setting's effective value on a node, from the draft's preview (the resolver's why). */
export function effectiveSetting(spec: SettingSpec, profile: Profile): Effective {
  if (spec.shape === "list") {
    const items = PROFILE_LIST[spec.key]?.(profile) ?? [];
    return {
      text: items.length ? items.map((i) => i.name).join(", ") : "none",
      why: items.map((i) => ({ label: i.name, why: i.why })),
    };
  }
  if (spec.shape === "entries") {
    const exceptions = profile.policies.exceptions ?? [];
    return {
      text: exceptions.length
        ? exceptions.map((e) => `${e.command} (waives ${e.waives.join(", ")})`).join("; ")
        : "none",
      why: exceptions.map((e) => ({ label: e.command, why: e.why })),
    };
  }
  if (spec.shape === "object") {
    const rules = profile.permissions;
    const parts = (["allow", "ask", "deny"] as const)
      .filter((f) => rules[f].length)
      .map((f) => `${f}: ${rules[f].join(", ")}`);
    return { text: parts.length ? parts.join("; ") : "no rules", why: [] };
  }
  const setting = profile.settings[spec.key];
  if (!setting) return { text: formatValue(spec.default), why: [] };
  return { text: formatValue(setting.value), why: [{ label: spec.key, why: setting.why }] };
}

/** "set at devleaps.opco-nl (locked)": where an effective value comes from. */
export function whyText(why: Why): string {
  return `set at ${why.node} (${why.mode})`;
}

/** The node's issues in a line, for the tree row. */
export function issueCount(node: DraftTreeNode): { errors: number; warnings: number } {
  const errors = node.issues.filter((i) => (i.level ?? "error") === "error").length;
  return { errors, warnings: node.issues.length - errors };
}
