// Executes a render plan, the same way for every harness. In the repo it never touches tracked files or
// .gitignore: every rendered path goes into the harness's block in .git/info/exclude, and a manifest per
// harness in the git dir remembers what Tempa owns. User-level files get their own manifest.
import {
  chmodSync,
  existsSync,
  lstatSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  rmSync,
  rmdirSync,
  statSync,
} from "node:fs";
import { basename, dirname, join } from "node:path";

import type { Harness } from "../generated/index.js";
import { readJsonFile, readJsonLenient, writeFileAtomic, writeJsonAtomic } from "../fsutil.js";
import type { GitInfo } from "../git.js";
import { trackedPaths } from "../git.js";
import type { JsonOwned, Settings } from "./local-files.js";
import {
  blockMarkers,
  excludeEntry,
  isEmptyJsonSettings,
  mergeJsonSettings,
  updateBlock,
  updateExcludeBlock,
} from "./local-files.js";
import type {
  AssetKind,
  FileKind,
  BlockSettingsMerge,
  JsonSettingsMerge,
  RenderPlan,
  RenderTarget,
  SettingsMerge,
} from "./plan.js";
import { MANAGED_MARKER, sha256, targetOf } from "./plan.js";

export interface ManifestFile {
  /** sha256 of the content Tempa wrote. */
  sha256: string;
  kind: FileKind;
}

/** What Tempa owns in one settings file. */
export interface OwnedSettings {
  format: SettingsMerge["format"];
  /** Tempa created the file (so it may delete it when nothing is left in it). */
  created: boolean;
  /** JSON: the list entries Tempa added and the keys it set. */
  lists?: JsonOwned["lists"];
  values?: JsonOwned["values"];
  /** Block: Tempa's block is in the file, and the file's line comment. */
  block?: boolean;
  comment?: string;
}

export interface Manifest {
  version: 2;
  harness: Harness;
  profile_version: string;
  rendered_at: string;
  /** Rendered path → what Tempa wrote. */
  files: Record<string, ManifestFile>;
  /** Files from an older profile that the developer changed; left in place (and, in a repo, still excluded). */
  kept: string[];
  /** Settings file path → what Tempa owns in it. */
  settings: Record<string, OwnedSettings>;
  /** Repo paths in the harness's block in .git/info/exclude. */
  excluded: string[];
}

/** The manifest Claude Code renders wrote before TEMPA-126; read and migrated, never written. */
interface ManifestV1 {
  version: 1;
  profile_version: string;
  rendered_at: string;
  files: Record<string, string>;
  kept: string[];
  permissions: { allow: string[]; ask: string[]; deny: string[] };
  settings_created: boolean;
}

export interface Conflict {
  path: string;
  reason: string;
}

export interface RenderReport {
  root: string;
  /** Paths are relative to the repo; user-level paths start with `~/`. */
  written: string[];
  unchanged: string[];
  /** Files that had been edited since the last render and were overwritten. */
  restored: string[];
  removed: string[];
  kept: string[];
  conflicts: Conflict[];
  settingsChanged: boolean;
  /** A skill file was written or removed, so the harness should rescan skills. */
  skillsChanged: boolean;
}

const LEGACY_SETTINGS_PATH = ".claude/settings.local.json";
const LEGACY_KINDS: [string, AssetKind][] = [
  [".claude/skills/", "skill"],
  [".claude/commands/", "command"],
  [".claude/agents/", "agent"],
];

export function emptyManifest(harness: Harness = "claude-code"): Manifest {
  return {
    version: 2,
    harness,
    profile_version: "",
    rendered_at: "",
    files: {},
    kept: [],
    settings: {},
    excluded: [],
  };
}

function migrateV1(m: ManifestV1): Manifest {
  const files: Record<string, ManifestFile> = {};
  for (const [path, hash] of Object.entries(m.files)) {
    const kind = LEGACY_KINDS.find(([prefix]) => path.startsWith(prefix))?.[1] ?? "standard";
    files[path] = { sha256: hash, kind };
  }
  const p = {
    allow: m.permissions?.allow ?? [],
    ask: m.permissions?.ask ?? [],
    deny: m.permissions?.deny ?? [],
  };
  const owns = p.allow.length + p.ask.length + p.deny.length > 0;
  const settings: Record<string, OwnedSettings> =
    owns || m.settings_created
      ? {
          [LEGACY_SETTINGS_PATH]: {
            format: "json",
            created: !!m.settings_created,
            lists: (["allow", "ask", "deny"] as const).map((l) => ({
              key: ["permissions", l],
              entries: p[l],
            })),
            values: [],
          },
        }
      : {};
  const kept = Array.isArray(m.kept) ? m.kept : [];
  return {
    ...emptyManifest("claude-code"),
    profile_version: m.profile_version ?? "",
    rendered_at: m.rendered_at ?? "",
    files,
    kept,
    settings,
    excluded: [...Object.keys(files), ...kept, ...Object.keys(settings)].sort(),
  };
}

export function readManifestAt(path: string): Manifest | undefined {
  const m = readJsonLenient<Manifest | ManifestV1>(path);
  if (!m || typeof m.files !== "object" || m.files === null) return undefined;
  if (m.version === 1) return migrateV1(m);
  if (m.version !== 2) return undefined;
  return { ...emptyManifest(m.harness), ...m };
}

/** Where the manifest of a harness's repo render lives: `tempa-manifest.json` for Claude Code. */
export function repoManifestPath(git: GitInfo, harness: Harness = "claude-code"): string {
  if (harness === "claude-code") return git.manifestPath;
  return join(dirname(git.manifestPath), `${basename(git.manifestPath, ".json")}-${harness}.json`);
}

export function readManifest(git: GitInfo, harness: Harness = "claude-code"): Manifest | undefined {
  return readManifestAt(repoManifestPath(git, harness));
}

export function readText(path: string): string | undefined {
  try {
    return readFileSync(path, "utf8");
  } catch {
    return undefined;
  }
}

/** Refuse to follow a symlink anywhere between the root and the file (it could point into tracked files). */
function hasSymlink(root: string, rel: string): boolean {
  let current = root;
  for (const part of rel.split("/")) {
    current = join(current, part);
    try {
      if (lstatSync(current).isSymbolicLink()) return true;
    } catch {
      return false;
    }
  }
  return false;
}

/** A plan path is relative, POSIX and stays below its root: no `..`, `.`, empty or absolute parts. */
function isInside(path: string): boolean {
  if (!path || path.startsWith("/") || path.includes("\\") || /^[A-Za-z]:/.test(path)) return false;
  return path.split("/").every((part) => part !== "" && part !== "." && part !== "..");
}

/** Folders Tempa names `tempa-*` (and anything inside them) are removed once they are empty. */
function removeEmptyDirs(root: string, rel: string): void {
  let dir = dirname(rel);
  while (dir !== "." && dir.split("/").some((part) => part.startsWith("tempa-"))) {
    const abs = join(root, dir);
    try {
      if (readdirSync(abs).length) return;
      rmdirSync(abs);
    } catch {
      return;
    }
    dir = dirname(dir);
  }
}

function modeOf(path: string): number | undefined {
  try {
    return statSync(path).mode & 0o777;
  } catch {
    return undefined;
  }
}

export interface UserRoot {
  /** The developer's home directory; user-level paths are relative to it. */
  root: string;
  /** Where the manifest of the harness's user-level render lives (under ~/.tempa). */
  manifestPath: string;
}

export interface ApplyOptions {
  now?: () => number;
  /** Needed when the plan has user-level files or settings, or had them before. */
  user?: UserRoot;
}

interface Target {
  target: RenderTarget;
  root: string;
  manifestPath: string;
  /** Repo only: tracked files are never written, and paths go into .git/info/exclude. */
  git?: GitInfo;
  display: (path: string) => string;
}

/** A new file in a repo gets the usual mode (masked by the umask); one under the home directory stays private. */
const REPO_FILE_MODE = 0o644;
const newFileMode = (t: Target): number => (t.target === "repo" ? REPO_FILE_MODE : 0o600);

function emptyReport(root: string): RenderReport {
  return {
    root,
    written: [],
    unchanged: [],
    restored: [],
    removed: [],
    kept: [],
    conflicts: [],
    settingsChanged: false,
    skillsChanged: false,
  };
}

export function applyRender(git: GitInfo, plan: RenderPlan, options: ApplyOptions = {}): RenderReport {
  const report = emptyReport(git.root);
  const now = new Date((options.now ?? Date.now)()).toISOString();
  applyTarget(
    {
      target: "repo",
      root: git.root,
      manifestPath: repoManifestPath(git, plan.harness),
      git,
      display: (p) => p,
    },
    plan,
    report,
    now,
  );
  const wantsUser = [...plan.files, ...plan.settings].some((item) => targetOf(item) === "user");
  if (options.user) {
    applyTarget({ target: "user", ...options.user, display: (p) => `~/${p}` }, plan, report, now);
  } else if (wantsUser) {
    for (const item of [...plan.files, ...plan.settings].filter((i) => targetOf(i) === "user"))
      report.conflicts.push({ path: `~/${item.path}`, reason: "no home directory given; not written" });
  }
  return report;
}

function applyTarget(t: Target, plan: RenderPlan, report: RenderReport, renderedAt: string): void {
  const { root } = t;
  const previous = readManifestAt(t.manifestPath) ?? emptyManifest(plan.harness);
  const mine = plan.files.filter((f) => targetOf(f) === t.target);
  const merges = plan.settings.filter((s) => targetOf(s) === t.target);
  const planned = new Set(mine.map((f) => f.path));
  const tracked = t.git
    ? trackedPaths(root, [
        ...planned,
        ...merges.map((m) => m.path),
        ...Object.keys(previous.files),
        ...previous.kept,
        ...Object.keys(previous.settings),
      ])
    : new Set<string>();
  const files: Record<string, ManifestFile> = {};

  for (const file of mine) {
    const shown = t.display(file.path);
    const abs = join(root, file.path);
    if (!isInside(file.path)) {
      report.conflicts.push({ path: shown, reason: "path leaves the target folder" });
      continue;
    }
    if (tracked.has(file.path)) {
      report.conflicts.push({
        path: shown,
        reason: "tracked by git; Tempa never overwrites committed files",
      });
      continue;
    }
    if (hasSymlink(root, file.path)) {
      report.conflicts.push({ path: shown, reason: "a symlink is in the way" });
      continue;
    }
    const hash = sha256(file.content);
    const current = readText(abs);
    // Windows has no POSIX modes (TEMPA-115): a mode there would make every sync rewrite the file.
    const modeOk = file.mode === undefined || process.platform === "win32" || modeOf(abs) === file.mode;
    if (current === file.content && modeOk) {
      report.unchanged.push(shown);
      files[file.path] = { sha256: hash, kind: file.kind };
      continue;
    }
    if (current !== undefined && current !== file.content) {
      const owned = file.path in previous.files || previous.kept.includes(file.path);
      if (!owned && !current.includes(MANAGED_MARKER)) {
        report.conflicts.push({ path: shown, reason: "exists and was not written by Tempa" });
        continue;
      }
      const lastWritten = previous.files[file.path]?.sha256;
      if (lastWritten && sha256(current) !== lastWritten) report.restored.push(shown);
    }
    mkdirSync(dirname(abs), { recursive: true });
    if (current === file.content && file.mode !== undefined) chmodSync(abs, file.mode);
    else
      writeFileAtomic(
        abs,
        file.content,
        file.mode !== undefined ? { mode: file.mode } : { newMode: newFileMode(t) },
      );
    report.written.push(shown);
    files[file.path] = { sha256: hash, kind: file.kind };
    if (file.kind === "skill") report.skillsChanged = true;
  }

  // Files from an older profile; one another harness's render owns now stays where it is.
  const kept: string[] = [];
  const handedOver = new Set(t.git ? (plan.handedOver ?? []) : []);
  for (const path of [...Object.keys(previous.files), ...previous.kept]) {
    if (planned.has(path) || tracked.has(path) || kept.includes(path) || !isInside(path)) continue;
    if (handedOver.has(path)) continue;
    const abs = join(root, path);
    const current = readText(abs);
    if (current === undefined) continue;
    const last = previous.files[path];
    if (last !== undefined && sha256(current) === last.sha256) {
      rmSync(abs, { force: true });
      removeEmptyDirs(root, path);
      report.removed.push(t.display(path));
      if (last.kind === "skill") report.skillsChanged = true;
    } else {
      kept.push(path);
      report.kept.push(t.display(path));
    }
  }

  // Settings files; one the profile no longer edits is cleaned up with an empty edit.
  const settings: Record<string, OwnedSettings> = {};
  const edits: SettingsMerge[] = [...merges];
  for (const [path, owned] of Object.entries(previous.settings)) {
    if (edits.some((m) => m.path === path)) continue;
    edits.push(
      owned.format === "json"
        ? { format: "json", path }
        : { format: "block", path, comment: owned.comment ?? "#", text: "" },
    );
  }
  for (const merge of edits) {
    const prev = previous.settings[merge.path];
    const what = merge.what ?? "settings";
    const shown = t.display(merge.path);
    if (!isInside(merge.path)) {
      report.conflicts.push({ path: shown, reason: "path leaves the target folder" });
      continue;
    }
    if (tracked.has(merge.path)) {
      report.conflicts.push({ path: shown, reason: `tracked by git; ${what} not written` });
      if (prev) settings[merge.path] = prev;
      continue;
    }
    if (hasSymlink(root, merge.path)) {
      report.conflicts.push({ path: shown, reason: "a symlink is in the way" });
      if (prev) settings[merge.path] = prev;
      continue;
    }
    const newMode = newFileMode(t);
    const result =
      merge.format === "json"
        ? applyJson(root, merge, prev, newMode)
        : applyBlock(root, merge, prev, newMode);
    if ("conflict" in result) {
      report.conflicts.push({ path: shown, reason: `${result.conflict}; ${what} not written` });
      if (prev) settings[merge.path] = prev;
      continue;
    }
    if (result.changed) report.settingsChanged = true;
    if (ownsSomething(result.owned)) settings[merge.path] = result.owned;
  }

  // .git/info/exclude: the harness's own block.
  const excluded: string[] = [];
  if (t.git) {
    excluded.push(...Object.keys(files), ...kept);
    for (const path of Object.keys(settings))
      if (!tracked.has(path) && existsSync(join(root, path))) excluded.push(path);
    const entries = [...new Set(excluded)].sort();
    const before = readText(t.git.excludePath) ?? "";
    const after = updateExcludeBlock(before, entries.map(excludeEntry), plan.harness);
    if (after !== before) writeFileAtomic(t.git.excludePath, after, { newMode: REPO_FILE_MODE });
    excluded.splice(0, excluded.length, ...entries);
  }

  const manifest: Manifest = {
    version: 2,
    harness: plan.harness,
    profile_version: plan.profileVersion,
    rendered_at: renderedAt,
    files,
    kept,
    settings,
    excluded,
  };
  writeJsonAtomic(t.manifestPath, manifest);
}

function ownsSomething(owned: OwnedSettings): boolean {
  return (
    owned.created ||
    !!owned.block ||
    (owned.lists ?? []).some((l) => l.entries.length) ||
    (owned.values ?? []).some((v) => v.keys.length)
  );
}

type SettingsResult = { owned: OwnedSettings; changed: boolean } | { conflict: string };

function applyJson(
  root: string,
  merge: JsonSettingsMerge,
  prev: OwnedSettings | undefined,
  newMode: number,
): SettingsResult {
  const abs = join(root, merge.path);
  const existed = existsSync(abs);
  let current: Settings | undefined;
  try {
    current = readJsonFile<Settings>(abs);
  } catch {
    return { conflict: "not valid JSON" };
  }
  if (current !== undefined && (typeof current !== "object" || current === null || Array.isArray(current)))
    return { conflict: "not valid JSON" };
  const previous: JsonOwned = { lists: prev?.lists ?? [], values: prev?.values ?? [] };
  const result = mergeJsonSettings(current ?? {}, previous, {
    ...(merge.lists ? { lists: merge.lists } : {}),
    ...(merge.values ? { values: merge.values } : {}),
  });
  let created = prev?.created ?? false;
  let changed = false;
  const owned: OwnedSettings = {
    format: "json",
    created,
    lists: result.owned.lists,
    values: result.owned.values,
  };
  const anyOwned = ownsSomething({ ...owned, created: false });
  const managed = [...result.owned.lists.map((l) => l.key), ...result.owned.values.map((v) => v.key)];
  if (created && existed && !anyOwned && isEmptyJsonSettings(result.settings, managed)) {
    rmSync(abs, { force: true });
    created = false;
    changed = true;
  } else if (result.changed && (existed || anyOwned)) {
    mkdirSync(dirname(abs), { recursive: true });
    writeJsonAtomic(abs, result.settings, { newMode });
    if (!existed) created = true;
    changed = true;
  }
  return { owned: { ...owned, created }, changed };
}

function applyBlock(
  root: string,
  merge: BlockSettingsMerge,
  prev: OwnedSettings | undefined,
  newMode: number,
): SettingsResult {
  const abs = join(root, merge.path);
  const before = readText(abs);
  const lines = merge.text ? merge.text.replace(/\n+$/, "").split("\n") : [];
  const after = updateBlock(before ?? "", blockMarkers(merge.comment), lines);
  let created = prev?.created ?? false;
  let changed = false;
  if (before !== undefined && created && after === "") {
    rmSync(abs, { force: true });
    created = false;
    changed = true;
  } else if (after !== (before ?? "") && (before !== undefined || lines.length)) {
    mkdirSync(dirname(abs), { recursive: true });
    writeFileAtomic(abs, after, { newMode });
    if (before === undefined) created = true;
    changed = true;
  }
  return { owned: { format: "block", created, block: lines.length > 0, comment: merge.comment }, changed };
}

export interface DriftReport {
  manifest?: Manifest;
  missing: string[];
  modified: string[];
  ok: string[];
}

/** Compare the working tree with the harness's last render (for tempa doctor). */
export function checkDrift(git: GitInfo, harness: Harness = "claude-code"): DriftReport {
  return checkDriftAt(git.root, readManifest(git, harness));
}

/** Compare the files under `root` with a manifest (repo or user level). */
export function checkDriftAt(root: string, manifest: Manifest | undefined): DriftReport {
  const report: DriftReport = { missing: [], modified: [], ok: [], ...(manifest ? { manifest } : {}) };
  for (const [path, file] of Object.entries(manifest?.files ?? {})) {
    const current = readText(join(root, path));
    if (current === undefined) report.missing.push(path);
    else if (sha256(current) !== file.sha256) report.modified.push(path);
    else report.ok.push(path);
  }
  return report;
}
