// Where a file tool call reaches (TEMPA-223): the read-only fast path only lets a read through inside the repo or
// the session's directory, and no file tool may touch Tempa's own folder (`~/.tempa`: login tokens, settings).
// Pure apart from resolving symlinks, so a link inside the repo to `~/.ssh` counts as outside.
import { realpathSync } from "node:fs";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";

import type { ToolKind } from "../generated/index.js";

/** `inside` the roots, `outside` them (or not to be told), or into Tempa's own folder. */
export type PathReach = "inside" | "outside" | "tempa";

/** File tool kinds whose input names paths. */
export const FILE_KINDS: ReadonlySet<ToolKind> = new Set(["read", "search", "write", "edit"]);

/**
 * Input keys that hold a path, compared lowercase without `_`: Claude Code (`file_path`, `notebook_path`, `path`),
 * Gemini CLI (`absolute_path`, `dir_path`, `paths`), Copilot (`path`), Antigravity (`Path`, `AbsolutePath`,
 * `DirectoryPath`, `SearchDirectory`, `SearchPath`), Codex (`path`).
 */
const PATH_KEYS = new Set([
  "path",
  "paths",
  "filepath",
  "notebookpath",
  "absolutepath",
  "dirpath",
  "dir",
  "directory",
  "directorypath",
  "searchdirectory",
  "searchpath",
  "targetfile",
  "file",
  "files",
]);

/** Tools whose `pattern` is a path glob rather than a regular expression (Glob, glob). */
const GLOB_TOOLS = /^glob$/i;

/** The files an `apply_patch` text adds, updates, moves to or deletes. Its content lines start with +, - or a space. */
const PATCH_FILE = /^[ \t]*\*\*\* (?:(?:Add|Update|Delete) File|Move to):(.*)$/gm;

function patchPaths(input: Record<string, unknown>): string[] {
  return Object.values(input)
    .flatMap((value) => (typeof value === "string" ? [...value.matchAll(PATCH_FILE)] : []))
    .map((match) => (match[1] ?? "").trim())
    .filter(Boolean);
}

/** The path-like strings in a tool call's input. */
export function toolPaths(name: string, input: Record<string, unknown>): string[] {
  const out: string[] = name === "apply_patch" ? patchPaths(input) : [];
  for (const [key, value] of Object.entries(input)) {
    const k = key.toLowerCase().replace(/_/g, "");
    if (!PATH_KEYS.has(k) && !(k === "pattern" && GLOB_TOOLS.test(name))) continue;
    for (const v of Array.isArray(value) ? value : [value]) if (typeof v === "string" && v) out.push(v);
  }
  return out;
}

/** A path with every symlink resolved, also when it (or its tail) does not exist yet. */
function real(path: string): string {
  let head = path;
  const tail: string[] = [];
  for (;;) {
    try {
      return join(realpathSync(head), ...tail);
    } catch {
      const parent = dirname(head);
      if (parent === head) return path;
      tail.unshift(basename(head));
      head = parent;
    }
  }
}

function within(root: string, path: string): boolean {
  const rel = relative(root, path);
  return rel === "" || (rel !== ".." && !rel.startsWith(`..${sep}`) && !isAbsolute(rel));
}

/** The part of a glob before its first wildcard; undefined for one Tempa cannot reason about (braces, `$`). */
function staticPart(value: string): string | undefined {
  if (/[{}$]/.test(value)) return undefined;
  const wild = value.search(/[*?[]/);
  return wild < 0 ? value : value.slice(0, wild);
}

export interface Reach {
  cwd: string;
  /** Directories a read may reach without asking: the session's directory and the repo root. */
  roots: string[];
  home: string;
  tempaHome: string;
}

/** Where the paths reach; no paths (a search in the session's directory) is `inside`. */
export function pathReach(paths: string[], where: Reach): PathReach {
  const tempa = real(resolve(where.tempaHome));
  const roots = where.roots.map((r) => real(resolve(r)));
  let reach: PathReach = "inside";
  for (const raw of paths) {
    const value = staticPart(raw);
    if (value === undefined) {
      reach = "outside";
      continue;
    }
    const expanded = value === "~" || /^~[\\/]/.test(value) ? join(where.home, value.slice(1)) : value;
    if (expanded.startsWith("~")) {
      reach = "outside";
      continue;
    }
    const path = real(resolve(where.cwd, expanded));
    if (within(tempa, path)) return "tempa";
    if (!roots.some((root) => within(root, path))) reach = "outside";
  }
  return reach;
}
