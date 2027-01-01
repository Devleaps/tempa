// What the lines of a transcript say about commits: the shell calls that may have made one, and the files the agent
// edited. Knows Claude Code's records (tool_use and tool_result blocks) and the ones of Codex and Copilot, which name
// a call by its id. Pure. Keeps no transcript text: only times, folders and what looks like a commit id.
import { patchPaths } from "../patch.js";
import type { Fields } from "./redact.js";
import { PATCH_KEYS, PATH_KEYS, RESULT_KEYS, SHELL_TOOLS, blocks, callInput, callRecords } from "./redact.js";

/** A shell call whose result was not read yet. */
export interface OpenCall {
  from: number;
  dirs: string[];
  /** The command is one that makes commits. */
  commits: boolean;
}

/** A shell call that ended and may have made a commit. */
export interface EndedCall extends OpenCall {
  to: number;
  failed: boolean;
  /** What looks like a commit id in its output. */
  ids: string[];
}

/** A file the agent edited, relative to `dir` unless it is absolute. */
export interface Edit {
  path: string;
  dir?: string;
  at: number;
}

export interface Seen {
  open: Record<string, OpenCall>;
  ended: EndedCall[];
  edits: Edit[];
}

const MAKES_COMMITS =
  /\bgit\b[^|;&\n]*?\s(?:commit|merge|pull|revert|am|cherry-pick|rebase)\b|\bgh\s+pr\s+update-branch\b/;
const COMMIT_ID = /\b[0-9a-f]{7,64}\b/g;
const CHANGES_DIR = /(?:^|[;&|(\n]\s*)(?:cd|pushd)\s+("[^"]+"|'[^']+'|[^\s;&|)]+)/g;
const GIT_DIR = /\bgit\s+(?:-c\s+\S+\s+)*-C\s+("[^"]+"|'[^']+'|[^\s;&|)]+)/g;
const EDITORS =
  /^(?:edit|write|multiedit|notebookedit|create|str_replace|str_replace_editor|apply_patch|insert_edit_into_file|replace_string_in_file|create_file)$/;
const MAX_IDS = 50;
/** What of a command is looked at. */
const MAX_COMMAND = 20_000;
const MAX_OPEN = 500;
const MAX_DIRS = 6;

const unquote = (text: string) => text.replace(/^(["'])(.*)\1$/, "$2");

function commandOf(input: unknown): string {
  if (!input || typeof input !== "object") return "";
  const { command, cmd } = input as Fields;
  const text = command ?? cmd;
  const whole = Array.isArray(text) ? text.join(" ") : text;
  return typeof whole === "string" ? whole.slice(0, MAX_COMMAND) : "";
}

/** The folders a command may have worked in: the call's own, and every one it changes to or names with `-C`. */
function dirsOf(command: string, input: unknown, cwd: string | undefined): string[] {
  const { workdir, cwd: own } = (input ?? {}) as Fields;
  const named = [...command.matchAll(CHANGES_DIR), ...command.matchAll(GIT_DIR)].map((m) =>
    unquote(m[1] ?? ""),
  );
  const start = [workdir, own, cwd].find((dir) => typeof dir === "string") as string | undefined;
  return [...new Set([...(start ? [start] : []), ...named])].slice(0, MAX_DIRS);
}

/** The files a call edits: its path, or those its patch names (an edit tool's, or one in a shell command). */
function editedBy(name: string, input: unknown): string[] {
  if (typeof input === "string") return patchPaths(input);
  if (!input || typeof input !== "object") return [];
  const fields = input as Fields;
  const patched = PATCH_KEYS.flatMap((key) => {
    const value = fields[key];
    const text = Array.isArray(value) ? value.join("\n") : value;
    return typeof text === "string" ? patchPaths(text) : [];
  });
  const views = typeof fields.command === "string" && fields.command === "view";
  if (!EDITORS.test(name.toLowerCase()) || views) return patched;
  const path = PATH_KEYS.map((key) => fields[key]).find((value) => typeof value === "string");
  return typeof path === "string" ? [path, ...patched] : patched;
}

interface Call {
  id: string;
  name: string;
  input: unknown;
}

interface Result {
  id: string;
  output: unknown;
  failed: boolean;
}

function blockCalls(record: unknown): { calls: Call[]; results: Result[] } {
  const all = blocks(record);
  return {
    calls: all
      .filter((b) => b.type === "tool_use")
      .map((b) => ({ id: String(b.id), name: String(b.name ?? ""), input: b.input })),
    results: all
      .filter((b) => b.type === "tool_result")
      .map((b) => ({ id: String(b.tool_use_id), output: b.content, failed: b.is_error === true })),
  };
}

function namedCalls(record: unknown): { calls: Call[]; results: Result[] } {
  const calls: Call[] = [];
  const results: Result[] = [];
  for (const [id, call] of callRecords(record)) {
    const [key, input] = callInput(call);
    const outputs = RESULT_KEYS.filter((name) => call[name] != null).map((name) => call[name]);
    const name = call.name ?? call.toolName;
    if (key || "command" in call) calls.push({ id, name: typeof name === "string" ? name : "shell", input });
    if (outputs.length) {
      const failed = call.success === false || (typeof call.exit_code === "number" && call.exit_code !== 0);
      results.push({ id, output: outputs, failed });
    }
  }
  return { calls, results };
}

function timeOf(record: unknown): number | undefined {
  const value = (record as { timestamp?: unknown } | null)?.timestamp;
  const at = typeof value === "number" ? value : typeof value === "string" ? Date.parse(value) : NaN;
  return Number.isNaN(at) ? undefined : at;
}

function cwdOf(record: unknown): string | undefined {
  const cwd = (record as { cwd?: unknown } | null)?.cwd;
  return typeof cwd === "string" ? cwd : undefined;
}

const idsIn = (output: unknown): string[] => {
  const text = typeof output === "string" ? output : (JSON.stringify(output) ?? "");
  // JSON writes a line break as `\n`, whose n would stick to an id that starts the line.
  return [...new Set(text.replace(/\\[nrt]/g, " ").match(COMMIT_ID) ?? [])].slice(0, MAX_IDS);
};

function parse(line: string): unknown {
  try {
    return JSON.parse(line) as unknown;
  } catch {
    return undefined;
  }
}

/** Read more lines of a transcript; `open` are the calls that earlier lines started. */
export function readCalls(lines: string[], open: Record<string, OpenCall>): Seen {
  const seen: Seen = { open: { ...open }, ended: [], edits: [] };
  for (const line of lines) {
    const record = parse(line);
    const at = timeOf(record);
    if (at === undefined) continue;
    const cwd = cwdOf(record);
    const [inBlocks, named] = [blockCalls(record), namedCalls(record)];
    for (const { id, name, input } of [...inBlocks.calls, ...named.calls]) {
      for (const path of editedBy(name, input)) seen.edits.push({ path, ...(cwd ? { dir: cwd } : {}), at });
      const command = commandOf(input);
      if (!command || seen.open[id] || !(SHELL_TOOLS.has(name.toLowerCase()) || name === "shell")) continue;
      seen.open[id] = {
        from: at,
        dirs: dirsOf(command, input, cwd),
        commits: MAKES_COMMITS.test(command),
      };
    }
    for (const { id, output, failed } of [...inBlocks.results, ...named.results]) {
      const call = seen.open[id];
      if (!call) continue;
      delete seen.open[id];
      const ids = idsIn(output);
      if (call.commits || ids.length) seen.ended.push({ ...call, to: at, failed, ids });
    }
  }
  const left = Object.entries(seen.open);
  if (left.length > MAX_OPEN) seen.open = Object.fromEntries(left.slice(-MAX_OPEN));
  return seen;
}
