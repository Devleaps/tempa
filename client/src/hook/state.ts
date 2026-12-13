// Per-session flags (~/.tempa/sessions/<id>.json) and the local spool of events to report later
// (~/.tempa/spool/*.jsonl). Both are plain files so hook processes, which live for one event, share them.
import { createHash } from "node:crypto";
import { appendFileSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

import type { Context } from "../context.js";
import { ensurePrivateDir, readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import type { HookOutput } from "../harness/adapter.js";
import type { RepoContext } from "../sync.js";

export type OfflineMode = "offline_cached" | "offline_no_profile";

export interface SessionState {
  session_id: string;
  started_at: string;
  /** The first PreToolUse without a profile asked; later ones allow. */
  no_profile_asked?: boolean;
  /** Offline modes already recorded in the spool for this session. */
  recorded?: OfflineMode[];
  /** The issue or story this session works on (TEMPA-033). */
  work?: CurrentWork;
  /** The branch last seen, so a switch is noticed; null when HEAD was detached. */
  branch?: string | null;
  /** The SDLC step of the work (TEMPA-034). */
  step?: CurrentStep;
  /** /v1/decide answered 429: until this time (ISO) the hook skips it and uses the offline rules (TEMPA-056). */
  decide_retry_at?: string;
  /** The tenant's account policy wants tool calls asked about once, or denied, this session (TEMPA-132). */
  account?: AccountEnforcement;
  /**
   * Antigravity (TEMPA-178): what Tempa had to say after a tool, which its PostToolUse answer cannot carry; given
   * to the model as a system message at the next PreInvocation.
   */
  pending_context?: string[];
}

export interface AccountEnforcement {
  enforce: "ask" | "block";
  reason: string;
  /** `ask`: the one confirmation was asked. */
  asked?: boolean;
}

export interface CurrentStep {
  step: string;
  sub_step?: string;
  /** skill: reported with the work_step tool; inferred: from a tool call and the step rules. */
  source: "skill" | "inferred";
  at: string;
}

export type WorkSource = "explicit" | "prompt" | "branch";

export interface CurrentWork {
  key: string;
  url?: string;
  tracker: string;
  title?: string;
  source: WorkSource;
  at: string;
}

function sessionFile(ctx: Context, sessionId: string): string {
  const safe = /^[A-Za-z0-9_-]{1,128}$/.test(sessionId)
    ? sessionId
    : createHash("sha256").update(sessionId).digest("hex");
  return join(ctx.tempaHome, "sessions", `${safe}.json`);
}

export function readSession(ctx: Context, sessionId: string): SessionState {
  return (
    readJsonLenient<SessionState>(sessionFile(ctx, sessionId)) ?? {
      session_id: sessionId,
      started_at: new Date(ctx.now()).toISOString(),
    }
  );
}

export function writeSession(ctx: Context, state: SessionState): void {
  ensurePrivateDir(ctx.tempaHome);
  writeJsonAtomic(sessionFile(ctx, state.session_id), state, { dirMode: 0o700 });
}

export function endSession(ctx: Context, sessionId: string): void {
  rmSync(sessionFile(ctx, sessionId), { force: true });
  rmSync(reposFile(ctx, sessionId), { force: true });
}

/**
 * The repo around each directory the session's hooks ran in (TEMPA-123c): finding it takes two git processes,
 * ~20 ms of every tool call otherwise. Set at SessionStart and on a first tool call elsewhere; a new or resumed
 * session looks again. Its own file, so it never races the session flags.
 */
function reposFile(ctx: Context, sessionId: string): string {
  return sessionFile(ctx, sessionId).replace(/\.json$/, ".repos.json");
}

export function sessionRepos(ctx: Context, sessionId: string): Record<string, RepoContext> {
  return readJsonLenient<Record<string, RepoContext>>(reposFile(ctx, sessionId)) ?? {};
}

export function rememberSessionRepo(ctx: Context, sessionId: string, repo: RepoContext): void {
  try {
    ensurePrivateDir(ctx.tempaHome);
    const repos = { ...sessionRepos(ctx, sessionId), [repo.dir]: repo };
    writeJsonAtomic(reposFile(ctx, sessionId), repos, { mode: 0o600, dirMode: 0o700 });
  } catch {
    // best effort: the next call asks git again
  }
}

/**
 * The last hook event a session answered and the answer (TEMPA-161): when a harness runs Tempa twice for the same
 * event (GitHub Copilot runs its plugin's hooks and those in `.claude/settings*.json`), the second run repeats the
 * answer instead of deciding again. Its own file, so it never races the session flags.
 */
export interface LastEvent {
  key: string;
  at: string;
  /** The answer, in the format of the run that gave it. */
  shape: string;
  output: unknown;
}

function lastEventFile(ctx: Context, sessionId: string): string {
  return sessionFile(ctx, sessionId).replace(/\.json$/, ".last-event.json");
}

export function readLastEvent(ctx: Context, sessionId: string): LastEvent | undefined {
  return readJsonLenient<LastEvent>(lastEventFile(ctx, sessionId));
}

export function writeLastEvent(ctx: Context, sessionId: string, event: LastEvent): void {
  try {
    ensurePrivateDir(ctx.tempaHome);
    writeJsonAtomic(lastEventFile(ctx, sessionId), event, { mode: 0o600, dirMode: 0o700 });
  } catch {
    // best effort: without it a second run decides again
  }
}

/** How long a claim on a hook event holds (TEMPA-145); an event with the same key after that is a new one. */
export const CLAIM_WINDOW_MS = 10_000;

/**
 * Claim one hook event for this process (TEMPA-145): Codex runs the plugin's and the user-level hooks for the same
 * event in parallel, and only the first Tempa process to claim it answers. Exclusive file creation, so two processes
 * never both win. True when this process should answer, also when the claim cannot be made at all.
 */
export function claimEvent(ctx: Context, key: string): boolean {
  const dir = join(ctx.tempaHome, "sessions");
  const path = claimFile(ctx, key);
  const take = () =>
    writeFileSync(path, `${new Date(ctx.now()).toISOString()}\n`, { flag: "wx", mode: 0o600 });
  try {
    ensurePrivateDir(ctx.tempaHome);
    ensurePrivateDir(dir);
    take();
    return true;
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== "EEXIST") return true;
  }
  try {
    if (Date.now() - statSync(path).mtimeMs <= CLAIM_WINDOW_MS) return false;
    // The expired claim's answer was for another event with this key: never repeat it.
    rmSync(answerFile(ctx, key), { force: true });
    rmSync(path, { force: true });
    take();
    return true;
  } catch {
    return false;
  }
}

function claimFile(ctx: Context, key: string): string {
  return join(ctx.tempaHome, "sessions", `${createHash("sha256").update(key).digest("hex")}.claim`);
}

function answerFile(ctx: Context, key: string): string {
  return claimFile(ctx, key).replace(/\.claim$/, ".answer");
}

/** What the process that claimed an event answered, for the runs that lost the claim (#593). */
interface ClaimAnswer {
  output: HookOutput | null;
  /** The claiming process failed: its run fails closed, and so do the others. */
  failed?: string;
}

/** How often a run that lost the claim on a gate looks for the winner's answer. */
const ANSWER_POLL_MS = 20;

/** One hook event, answered once however many of Tempa's hooks the harness runs for it (TEMPA-145, #593). */
export interface Once {
  /** What identifies the event across runs; undefined when nothing does, and every run then answers. */
  key: string | undefined;
  /**
   * The event can stop something (a tool call, a prompt). A run that loses the claim then waits for the winner's
   * answer and repeats it: answering "no objection" first could let the harness act before the winner denies.
   */
  gate: boolean;
  /** A losing run's answer on an event that is not a gate: one that changes nothing. */
  lost: HookOutput;
}

/**
 * The answer to one event: `answer()` in the run that claims it, the same answer in the others on a gate. A loser
 * that gets no answer before the hook's deadline (or the claim window, outside a hook) fails closed: it throws.
 */
export async function answerOnce(
  ctx: Context,
  once: Once,
  answer: () => Promise<HookOutput>,
): Promise<HookOutput> {
  if (once.key === undefined) return answer();
  const key = once.key;
  if (!claimEvent(ctx, key)) return once.gate ? winnersAnswer(ctx, key) : once.lost;
  let output: HookOutput;
  try {
    output = await answer();
  } catch (err) {
    recordAnswer(ctx, key, { output: null, failed: (err as Error).message });
    throw err;
  }
  recordAnswer(ctx, key, { output: output ?? null });
  return output;
}

function recordAnswer(ctx: Context, key: string, answer: ClaimAnswer): void {
  try {
    writeJsonAtomic(answerFile(ctx, key), answer, { mode: 0o600, dirMode: 0o700 });
  } catch {
    // the losers fail closed at their deadline instead
  }
}

async function winnersAnswer(ctx: Context, key: string): Promise<HookOutput> {
  const giveUpAt = ctx.deadlineAt ?? Date.now() + CLAIM_WINDOW_MS;
  for (;;) {
    const answer = readJsonLenient<ClaimAnswer>(answerFile(ctx, key));
    if (answer?.failed !== undefined)
      throw new Error(`the Tempa hook that took this event failed: ${answer.failed}`);
    if (answer) return answer.output ?? undefined;
    if (Date.now() >= giveUpAt) throw new Error("the Tempa hook that took this event did not answer in time");
    await sleep(ANSWER_POLL_MS);
  }
}

/** Remove session files untouched for a week (sessions that never sent SessionEnd). */
export function pruneSessions(ctx: Context, maxAgeMs = 7 * 86_400_000): void {
  const dir = join(ctx.tempaHome, "sessions");
  let names: string[];
  try {
    names = readdirSync(dir);
  } catch {
    return;
  }
  for (const name of names) {
    const path = join(dir, name);
    try {
      if (Date.now() - statSync(path).mtimeMs > maxAgeMs) rmSync(path, { force: true });
    } catch {
      // gone already
    }
  }
}

// --- spool -------------------------------------------------------------------------------------------------

export interface SpoolRecord {
  /** Event name, for example session.offline_no_profile. */
  event: string;
  at: string;
  session_id?: string;
  [key: string]: unknown;
}

export function spoolDir(ctx: Context): string {
  return join(ctx.tempaHome, "spool");
}

/**
 * Append one record. One line per append, so concurrent hooks never interleave inside a line. Inside a hook the
 * record's attributes get the harness (`harness`), unless they already name one (TEMPA-136).
 */
export function spool(ctx: Context, record: Omit<SpoolRecord, "at"> & { at?: string }): void {
  ensurePrivateDir(ctx.tempaHome);
  ensurePrivateDir(spoolDir(ctx));
  const day = new Date(ctx.now()).toISOString().slice(0, 10);
  const attributes = (record.attributes ?? {}) as Record<string, unknown>;
  const tagged =
    ctx.harness && attributes.harness === undefined
      ? { ...record, attributes: { ...attributes, harness: ctx.harness } }
      : record;
  const line = `${JSON.stringify({ at: new Date(ctx.now()).toISOString(), ...tagged })}\n`;
  appendFileSync(join(spoolDir(ctx), `${day}.jsonl`), line, { mode: 0o600 });
}

export function readSpool(ctx: Context): { file: string; records: SpoolRecord[] }[] {
  let names: string[];
  try {
    names = readdirSync(spoolDir(ctx))
      .filter((n) => n.endsWith(".jsonl"))
      .sort();
  } catch {
    return [];
  }
  return names.map((name) => {
    const file = join(spoolDir(ctx), name);
    const records: SpoolRecord[] = [];
    for (const line of readFileSync(file, "utf8").split("\n")) {
      if (!line.trim()) continue;
      try {
        records.push(JSON.parse(line) as SpoolRecord);
      } catch {
        // a torn line from a crash: skip it
      }
    }
    return { file, records };
  });
}

/** Record that a session ran offline, once per session and mode (event session.offline_cached / _no_profile). */
export function recordOffline(
  ctx: Context,
  state: SessionState,
  mode: OfflineMode,
  repo: string | null,
  attributes: Record<string, string | number | boolean> = {},
): void {
  if (state.recorded?.includes(mode)) return;
  state.recorded = [...(state.recorded ?? []), mode];
  writeSession(ctx, state);
  spool(ctx, { event: `session.${mode}`, session_id: state.session_id, repo, attributes });
}
