// Which Tempa hooks fire in Antigravity (TEMPA-184), for `tempa doctor`. The plugin's hooks run in the plugin's
// folder and the user-level group's in `~/.gemini/config` (the TEMPA-176 spike; unverified for the App and the IDE,
// TEMPA-185), so the hook's working directory tells them apart. Each hook records its working directory, the
// conversation and the time at session start, in a file of its own: the plugin's hook and the user-level one run
// side by side and must not overwrite each other's record.
import { createHash } from "node:crypto";
import { readdirSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../context.js";
import { readJsonLenient, writeJsonAtomic } from "../fsutil.js";

const DIR = "antigravity-hooks";

export interface AntigravityHookRecord {
  /** The hook's working directory. */
  cwd: string;
  /** The conversation it last started in. */
  session: string;
  at: string;
}

const isRecord = (value: unknown): value is AntigravityHookRecord =>
  typeof value === "object" &&
  value !== null &&
  typeof (value as AntigravityHookRecord).cwd === "string" &&
  typeof (value as AntigravityHookRecord).session === "string" &&
  typeof (value as AntigravityHookRecord).at === "string";

/** At SessionStart: this hook fired, from its working directory. Never fails the hook. */
export function recordAntigravityHook(ctx: Context, session: string): void {
  const name = `${createHash("sha256").update(ctx.cwd).digest("hex").slice(0, 16)}.json`;
  const path = join(ctx.tempaHome, DIR, name);
  if (readJsonLenient<AntigravityHookRecord>(path)?.session === session) return;
  try {
    writeJsonAtomic(path, { cwd: ctx.cwd, session, at: new Date(ctx.now()).toISOString() }, { mode: 0o600 });
  } catch {
    // a hint for doctor only
  }
}

/** Every hook that has recorded a session start, newest first. */
export function antigravityHookRecords(ctx: Context): AntigravityHookRecord[] {
  let names: string[];
  try {
    names = readdirSync(join(ctx.tempaHome, DIR));
  } catch {
    return [];
  }
  return names
    .filter((n) => n.endsWith(".json"))
    .map((n) => readJsonLenient<unknown>(join(ctx.tempaHome, DIR, n)))
    .filter(isRecord)
    .sort((a, b) => b.at.localeCompare(a.at));
}
