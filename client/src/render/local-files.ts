// Pure edits of the files Tempa shares with the developer: a marked block in a text file (.git/info/exclude,
// TOML settings) and Tempa's entries in a JSON settings file (.claude/settings.local.json).
import type { Harness } from "../generated/index.js";
import type { PermissionRules } from "./claude-code.js";
import type { JsonList, JsonValues } from "./plan.js";

export interface BlockMarkers {
  /** The begin line as Tempa writes it. */
  begin: string;
  /** A line is the begin marker when it equals this or continues with a space. */
  beginPrefix: string;
  end: string;
}

/** Markers of a Tempa block in a file whose line comment is `comment`; `id` tells blocks apart. */
export function blockMarkers(comment: string, id = "tempa"): BlockMarkers {
  return {
    begin: `${comment} >>> ${id} (managed by tempa sync; do not edit this block)`,
    beginPrefix: `${comment} >>> ${id}`,
    end: `${comment} <<< ${id}`,
  };
}

/** Claude Code keeps the original `# >>> tempa` block; every other harness has its own. */
export function excludeMarkers(harness: Harness = "claude-code"): BlockMarkers {
  return blockMarkers("#", harness === "claude-code" ? "tempa" : `tempa:${harness}`);
}

const EXCLUDE = excludeMarkers();
export const EXCLUDE_BEGIN = EXCLUDE.begin;
export const EXCLUDE_END = EXCLUDE.end;

const isMarker = (line: string, marker: string) => line === marker || line.startsWith(`${marker} `);

function findBlock(lines: string[], markers: BlockMarkers): [number, number] {
  const begin = lines.findIndex((l) => isMarker(l, markers.beginPrefix));
  const end = begin === -1 ? -1 : lines.findIndex((l, i) => i > begin && isMarker(l, markers.end));
  return [begin, end];
}

/** Replace (or add, or drop when `entries` is empty) Tempa's block, leaving every other line alone. */
export function updateBlock(existing: string, markers: BlockMarkers, entries: string[]): string {
  // A file a Windows editor saved has CRLF; Tempa writes LF (TEMPA-115).
  const lines = existing.split(/\r?\n/);
  const [begin, end] = findBlock(lines, markers);
  let before = lines;
  let after: string[] = [];
  if (begin !== -1 && end !== -1) {
    before = lines.slice(0, begin);
    while (before.length && before[before.length - 1] === "") before.pop();
    after = lines.slice(end + 1);
  }
  const outside = [...before, ...after];
  while (outside.length && outside[outside.length - 1] === "") outside.pop();
  if (!entries.length) return outside.length ? `${outside.join("\n")}\n` : "";
  const block = [markers.begin, ...entries, markers.end];
  return `${[...outside, ...(outside.length ? [""] : []), ...block].join("\n")}\n`;
}

/** The lines inside Tempa's block (comments and empty lines left out). */
export function blockEntries(existing: string, markers: BlockMarkers): string[] {
  const lines = existing.split(/\r?\n/);
  const [begin, end] = findBlock(lines, markers);
  if (begin === -1) return [];
  return lines.slice(begin + 1, end === -1 ? undefined : end).filter((l) => l && !l.startsWith("#"));
}

export function updateExcludeBlock(existing: string, entries: string[], harness?: Harness): string {
  return updateBlock(existing, excludeMarkers(harness), entries);
}

export function excludeEntries(existing: string, harness?: Harness): string[] {
  return blockEntries(existing, excludeMarkers(harness));
}

/** A `.git/info/exclude` line for a repo path: git patterns use `/`, and `\` escapes, on Windows too. */
export function excludeEntry(path: string): string {
  return `/${path.replace(/\\/g, "/").replace(/^\/+/, "")}`;
}

export type Settings = Record<string, unknown> & { permissions?: Record<string, unknown> };

/** What Tempa owns in a JSON settings file: the list entries it added and the keys it set. */
export interface JsonOwned {
  lists: JsonList[];
  values: { key: string[]; keys: string[] }[];
}

export interface JsonWanted {
  lists?: JsonList[];
  values?: JsonValues[];
}

export interface JsonMerge {
  settings: Settings;
  owned: JsonOwned;
  changed: boolean;
}

const sameKey = (a: string[], b: string[]) => a.length === b.length && a.every((k, i) => k === b[i]);
const isObject = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

/** Copy the objects along `key`'s parents (so the input stays untouched) and return the innermost one. */
function parentOf(root: Record<string, unknown>, key: string[]): Record<string, unknown> {
  let node = root;
  for (const part of key.slice(0, -1)) {
    const next = node[part];
    node[part] = isObject(next) ? { ...next } : {};
    node = node[part] as Record<string, unknown>;
  }
  return node;
}

/** Remove the objects along `key` that are empty now and did not exist before. */
function pruneNew(root: Record<string, unknown>, before: Record<string, unknown>, key: string[]): void {
  for (let depth = key.length - 1; depth >= 1; depth--) {
    const path = key.slice(0, depth);
    const node = getPath(root, path);
    if (!isObject(node) || Object.keys(node).length || getPath(before, path) !== undefined) return;
    const parent = depth === 1 ? root : (getPath(root, path.slice(0, -1)) as Record<string, unknown>);
    delete parent[path[path.length - 1] as string];
  }
}

function getPath(root: unknown, key: string[]): unknown {
  let node = root;
  for (const part of key) {
    if (!isObject(node)) return undefined;
    node = node[part];
  }
  return node;
}

/**
 * Put Tempa's lists and values into a JSON settings object. List entries the developer already had stay
 * theirs; entries and keys Tempa added before and the profile dropped are removed; everything else is
 * untouched.
 */
export function mergeJsonSettings(current: Settings, previous: JsonOwned, wanted: JsonWanted): JsonMerge {
  const settings: Settings = { ...current };
  const owned: JsonOwned = { lists: [], values: [] };
  let changed = false;

  const lists = [...(wanted.lists ?? [])];
  for (const prev of previous.lists)
    if (!lists.some((l) => sameKey(l.key, prev.key))) lists.push({ key: prev.key, entries: [] });
  for (const { key, entries } of lists) {
    const parent = parentOf(settings, key);
    const name = key[key.length - 1] as string;
    const existing = Array.isArray(parent[name]) ? (parent[name] as unknown[]) : [];
    const prev = new Set(previous.lists.find((l) => sameKey(l.key, key))?.entries ?? []);
    const want = new Set(entries);
    const mine: string[] = [];
    const next = existing.filter((e) => !(typeof e === "string" && prev.has(e) && !want.has(e)));
    for (const entry of entries) {
      if (prev.has(entry)) {
        mine.push(entry);
        if (!next.includes(entry)) next.push(entry);
      } else if (!next.includes(entry)) {
        next.push(entry);
        mine.push(entry);
      }
    }
    if (next.length !== existing.length || next.some((e, i) => e !== existing[i])) changed = true;
    if (next.length || Array.isArray(parent[name])) parent[name] = next;
    pruneNew(settings, current, key);
    owned.lists.push({ key, entries: mine });
  }

  const values = [...(wanted.values ?? [])];
  for (const prev of previous.values)
    if (!values.some((v) => sameKey(v.key, prev.key))) values.push({ key: prev.key, values: {} });
  for (const { key, values: want } of values) {
    const parent = parentOf(settings, key);
    const name = key[key.length - 1] as string;
    const existing = isObject(parent[name]) ? (parent[name] as Record<string, unknown>) : {};
    const next: Record<string, unknown> = { ...existing };
    for (const k of previous.values.find((v) => sameKey(v.key, key))?.keys ?? [])
      if (!(k in want)) delete next[k];
    Object.assign(next, want);
    if (JSON.stringify(next) !== JSON.stringify(existing)) changed = true;
    if (Object.keys(next).length || isObject(parent[name])) parent[name] = next;
    pruneNew(settings, current, key);
    owned.values.push({ key, keys: Object.keys(want) });
  }
  return { settings, owned, changed };
}

/** True when the settings hold nothing but Tempa's (now empty) lists and objects. */
export function isEmptyJsonSettings(settings: Settings, managed: string[][]): boolean {
  const copy = JSON.parse(JSON.stringify(settings)) as Settings;
  for (const key of [...managed].sort((a, b) => b.length - a.length)) {
    for (let depth = key.length; depth >= 1; depth--) {
      const path = key.slice(0, depth);
      const node = getPath(copy, path);
      if (node === undefined) continue;
      const empty = (Array.isArray(node) && !node.length) || (isObject(node) && !Object.keys(node).length);
      if (!empty) break;
      const parent = depth === 1 ? copy : getPath(copy, path.slice(0, -1));
      if (isObject(parent)) delete parent[path[path.length - 1] as string];
    }
  }
  return !Object.keys(copy).length;
}

const LISTS = ["allow", "ask", "deny"] as const;
const permissionLists = (rules: PermissionRules): JsonList[] =>
  LISTS.map((list) => ({ key: ["permissions", list], entries: rules[list] }));

export interface PermissionMerge {
  settings: Settings;
  /** Entries Tempa added and may remove later. */
  owned: PermissionRules;
  changed: boolean;
}

/** Claude Code's permission rules in settings.local.json, through mergeJsonSettings. */
export function mergePermissions(
  current: Settings,
  previouslyOwned: PermissionRules,
  wanted: PermissionRules,
): PermissionMerge {
  const merge = mergeJsonSettings(
    current,
    { lists: permissionLists(previouslyOwned), values: [] },
    { lists: permissionLists(wanted) },
  );
  const owned: PermissionRules = { allow: [], ask: [], deny: [] };
  for (const list of merge.owned.lists) owned[list.key[1] as keyof PermissionRules] = list.entries;
  return { settings: merge.settings, owned, changed: merge.changed };
}

/** True when the settings hold nothing but empty permission lists. */
export function isEmptySettings(settings: Settings): boolean {
  return isEmptyJsonSettings(
    settings,
    LISTS.map((l) => ["permissions", l]),
  );
}
