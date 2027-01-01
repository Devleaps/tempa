// The files of the session trails under ~/.tempa/trails (docs/telemetry.md "Decision trail"), all 0600 in 0700
// directories. Only parts/ holds transcript text, and that is redacted before it is written.
//
// - notices/: what the hooks saw, a file per event. Hooks only add files here, so any number can run at once.
// - sessions/<session>.json: how far each session was read. Written by the worker (`tempa trail upload`) alone.
// - parts/<session>/<login>/<seq>-<time>-<c|m>.json: the numbered parts the server has not confirmed yet; `c`
//   holds content, `m` a marker (a gap or the end).
// - reports/: links to commits and pull requests' commits that still have to be sent (reports.ts).
// - worker.<n>: the worker's lock. upload.json: when to try again. dropped.json: what was given up.
import { createHash, randomUUID } from "node:crypto";
import { readdirSync, renameSync, rmSync, statSync, utimesSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../context.js";
import { ensurePrivateDir, readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import type { RepoLogin } from "../tenants.js";
import type { SessionWork } from "./commits.js";

/** The queue's limits: beyond either, the oldest content goes first and a gap takes its number. */
export const MAX_QUEUE_BYTES = 100 * 1024 * 1024;
export const MAX_PART_AGE_MS = 30 * 86_400_000;
/**
 * A session nothing was heard of for this long is forgotten, with the gaps it could not deliver. Longer than
 * MAX_PART_AGE_MS, so its content always becomes a gap first.
 */
export const SESSION_MAX_AGE_MS = 90 * 86_400_000;
const LOCK_STALE_MS = 10 * 60_000;
/** How long `tempa doctor` shows what was dropped, from the day it was dropped. */
const DROPPED_KEPT_MS = 30 * 86_400_000;
const DROPPED_KEPT = 200;

export type NoticeKind = "start" | "prompt" | "turn" | "agent" | "end" | "off";

/** Where a session's work happens, as a part names it. */
export interface Place {
  /** The repo's remote as the profile was asked for it; null outside a repo with one. */
  repo: string | null;
  /** The key of the profile's cache. */
  repo_key: string;
  root: string;
  branch?: string;
  work_item?: string;
  profile_version?: string;
}

/** What one hook event says. Never transcript text. */
export interface Notice {
  kind: NoticeKind;
  at: number;
  session_id: string;
  harness: string;
  login: RepoLogin;
  /** The person logged in (their id), so nobody else's login ever sends it. */
  user?: string;
  /** The session's transcript and its size at that moment, where the harness names it. */
  transcript?: string;
  size?: number;
  /** `start`: a new session, so all of its transcript belongs to it. */
  fresh?: boolean;
  /** `end`: the harness's reason. */
  reason?: string;
  /** `agent`: a subagent that keeps a transcript of its own (Claude Code). */
  agent?: { id: string; type?: string; transcript: string };
  place: Place;
}

/** How far one transcript file was read. */
export interface Stream {
  offset: number;
  /** sha256 of the `tail_bytes` bytes before `offset`: another file under the same path does not match. */
  tail: string;
  tail_bytes: number;
}

/** One session under one login. */
export interface Track {
  login: RepoLogin;
  user?: string;
  next_seq: number;
  streams: Record<string, Stream>;
  /** Set when the transcript may hold lines from before capture was on: older records stay out. */
  since?: number;
  /** The gap to record once something follows it: why what was before it is not there. */
  gap?: { reason: string; bytes: number };
  /** `since` still has to be looked up in the transcript, whose path was not known; and the gap's reason then. */
  skip?: string;
  /** Why nothing is captured now (the setting is off, or another login's repo is worked on). */
  paused?: string;
  /** The end marker was queued and nothing came after it. */
  ended?: boolean;
  /** Tool calls that touched a secrets file: their results may come in a later part. */
  secret_ids: string[];
  /** The subagents by their transcript, for the parts that hold it. */
  agents: Record<string, { id: string; type?: string }>;
  /** What it did that commits can be linked to. */
  work?: SessionWork;
  place: Place;
}

export interface SessionFile {
  session_id: string;
  harness: string;
  transcript?: string;
  /** The login key of the track that captures now. */
  active?: string;
  tracks: Record<string, Track>;
  /** The harness's reason, when the last notice was the session's end. */
  ended?: string;
  /** The last notice. */
  at: number;
}

export type PartBody = Record<string, unknown> & { kind: "content" | "gap" | "end" };

/** A part as it waits: the request's body without its number, which is in the file's name. */
export interface QueuedPart {
  /** How much transcript it stands for, before redaction. */
  bytes: number;
  body: PartBody;
}

export interface PartFile {
  path: string;
  seq: number;
  at: number;
  content: boolean;
  size: number;
}

const digest = (text: string) => createHash("sha256").update(text).digest("hex").slice(0, 32);

export const trailsDir = (ctx: Context) => join(ctx.tempaHome, "trails");
/** One person's login to one tenant. */
export const loginId = (login: RepoLogin, user = "") =>
  digest([login.endpoint, login.tenant, user].join("\n"));
const noticesDir = (ctx: Context) => join(trailsDir(ctx), "notices");
const sessionsDir = (ctx: Context) => join(trailsDir(ctx), "sessions");
const partsRoot = (ctx: Context) => join(trailsDir(ctx), "parts");
const sessionPath = (ctx: Context, id: string) => join(sessionsDir(ctx), `${digest(id)}.json`);
export const partsDir = (ctx: Context, sessionId: string, login: string) =>
  join(partsRoot(ctx), digest(sessionId), login);

function names(dir: string): string[] {
  try {
    return readdirSync(dir).sort();
  } catch {
    return [];
  }
}

function writePrivate(ctx: Context, path: string, value: unknown): void {
  ensurePrivateDir(trailsDir(ctx));
  writeJsonAtomic(path, value, { mode: 0o600, dirMode: 0o700 });
}

export const remove = (path: string) => rmSync(path, { force: true });

// --- notices ------------------------------------------------------------------------------------------------

export function addNotice(ctx: Context, notice: Notice): void {
  const name = `${String(notice.at).padStart(15, "0")}-${randomUUID()}.json`;
  writePrivate(ctx, join(noticesDir(ctx), name), notice);
}

export function notices(ctx: Context): { path: string; notice: Notice | undefined }[] {
  return names(noticesDir(ctx))
    .filter((name) => name.endsWith(".json"))
    .map((name) => join(noticesDir(ctx), name))
    .map((path) => ({ path, notice: readJsonLenient<Notice>(path) }));
}

// --- sessions -----------------------------------------------------------------------------------------------

export function readSessionFile(ctx: Context, sessionId: string): SessionFile | undefined {
  const file = readJsonLenient<SessionFile>(sessionPath(ctx, sessionId));
  return file?.session_id === sessionId && file.tracks ? file : undefined;
}

export function writeSessionFile(ctx: Context, session: SessionFile): void {
  writePrivate(ctx, sessionPath(ctx, session.session_id), session);
}

export function sessions(ctx: Context): SessionFile[] {
  return names(sessionsDir(ctx)).flatMap((name) => {
    const file = name.endsWith(".json")
      ? readJsonLenient<SessionFile>(join(sessionsDir(ctx), name))
      : undefined;
    return file?.session_id && file.tracks ? [file] : [];
  });
}

export function forgetSession(ctx: Context, session: SessionFile): void {
  rmSync(join(partsRoot(ctx), digest(session.session_id)), { recursive: true, force: true });
  for (const id of Object.keys(session.tracks)) {
    const { login, session: name } = uploadOf(id, session.session_id);
    setRetry(ctx, `${login}/${name}`, undefined);
  }
  remove(sessionPath(ctx, session.session_id));
}

// --- parts --------------------------------------------------------------------------------------------------

function partPath(dir: string, seq: number, at: number, content: boolean): string {
  return join(dir, `${String(seq).padStart(9, "0")}-${at}-${content ? "c" : "m"}.json`);
}

/** Write a part, then remove what a crash left under the same number. */
export function writePart(ctx: Context, dir: string, seq: number, at: number, part: QueuedPart): void {
  const path = partPath(dir, seq, at, part.body.kind === "content");
  writePrivate(ctx, path, part);
  for (const other of listed(dir)) if (other.seq === seq && other.path !== path) remove(other.path);
}

function listed(dir: string): PartFile[] {
  return names(dir).flatMap((name) => {
    const match = /^(\d+)-(\d+)-([cm])\.json$/.exec(name);
    if (!match) return [];
    const path = join(dir, name);
    try {
      const { size } = statSync(path);
      return [{ path, seq: Number(match[1]), at: Number(match[2]), content: match[3] === "c", size }];
    } catch {
      return [];
    }
  });
}

/** The parts of one track, by number. Of two under one number (a crash halfway) a marker wins, then the newest. */
export function partFiles(dir: string): PartFile[] {
  const best = new Map<number, PartFile>();
  for (const part of listed(dir)) {
    const other = best.get(part.seq);
    if (!other || (other.content && !part.content) || (other.content === part.content && part.at > other.at))
      best.set(part.seq, part);
  }
  return [...best.values()].sort((a, b) => a.seq - b.seq);
}

/** Forget a part, with anything a crash left under its number. */
export function removePart(dir: string, seq: number): void {
  for (const part of listed(dir)) if (part.seq === seq) remove(part.path);
}

/** Give every waiting part a number that is `delta` higher, the last one first so none is overwritten. */
export function shiftParts(dir: string, delta: number): void {
  for (const part of partFiles(dir).reverse())
    renameSync(part.path, partPath(dir, part.seq + delta, part.at, part.content));
}

/** Every part of every session, by directory, for the limits and for `tempa doctor`. Reads no part. */
function allParts(ctx: Context): { dir: string; part: PartFile }[] {
  const root = partsRoot(ctx);
  return names(root).flatMap((session) =>
    names(join(root, session)).flatMap((login) => {
      const dir = join(root, session, login);
      return partFiles(dir).map((part) => ({ dir, part }));
    }),
  );
}

export interface Waiting {
  parts: number;
  bytes: number;
  oldest?: number;
}

export function waiting(ctx: Context): Waiting {
  const parts = allParts(ctx).map(({ part }) => part);
  return {
    parts: parts.length,
    bytes: parts.reduce((sum, part) => sum + part.size, 0),
    ...(parts.length ? { oldest: Math.min(...parts.map((part) => part.at)) } : {}),
  };
}

/** Put a gap in the place of a part whose content is given up, under the same number, and remember it. */
export function dropPart(ctx: Context, dir: string, file: PartFile, reason: string): void {
  const part = readJsonLenient<QueuedPart>(file.path);
  const { transcript, ...rest }: Record<string, unknown> = part?.body ?? {};
  delete rest.redactions;
  const lines = typeof transcript === "string" ? transcript.split("\n").length - 1 : 0;
  const bytes = part?.bytes ?? 0;
  const body: PartBody = {
    ...rest,
    kind: "gap",
    reason,
    replaces: true,
    lost_entries: lines,
    lost_bytes: bytes,
  };
  writePart(ctx, dir, file.seq, file.at, { bytes: 0, body });
  rememberDropped(ctx, { at: ctx.now(), reason, bytes });
}

/** Keep the queue inside its limits: what is too old goes, then the oldest content until the rest fits. */
export function enforceLimits(ctx: Context, maxBytes = MAX_QUEUE_BYTES, maxAgeMs = MAX_PART_AGE_MS): void {
  const all = allParts(ctx);
  let total = all.reduce((sum, { part }) => sum + part.size, 0);
  const cutoff = ctx.now() - maxAgeMs;
  const content = all
    .filter(({ part }) => part.content)
    .sort((a, b) => a.part.at - b.part.at || a.part.seq - b.part.seq);
  for (const { dir, part } of content) {
    if (part.at >= cutoff && total <= maxBytes) return;
    dropPart(ctx, dir, part, part.at < cutoff ? "queue_age" : "queue_size");
    total -= part.size;
  }
}

// --- reports ------------------------------------------------------------------------------------------------

export interface Report {
  path: string;
  session: string;
  login: RepoLogin;
  /** The person whose work it is, so nobody else's login ever sends it. */
  user?: string;
  body: Record<string, unknown>;
}

const reportsDir = (ctx: Context) => join(trailsDir(ctx), "reports");

export function queueReport(ctx: Context, report: Report): void {
  const name = `${String(ctx.now()).padStart(15, "0")}-${randomUUID()}.json`;
  writePrivate(ctx, join(reportsDir(ctx), name), report);
}

export const queuedReports = (ctx: Context): string[] =>
  names(reportsDir(ctx))
    .filter((name) => name.endsWith(".json"))
    .map((name) => join(reportsDir(ctx), name));

/** The waiting parts of a session got numbers that are `delta` higher: its links that wait follow them. */
export function shiftReports(ctx: Context, session: string, login: string, delta: number): void {
  for (const file of queuedReports(ctx)) {
    const report = readJsonLenient<Report>(file);
    if (report?.session !== session || loginId(report.login, report.user) !== login) continue;
    const commits = report.body.commits as { part_seq?: number }[] | undefined;
    for (const commit of commits ?? []) if (commit.part_seq) commit.part_seq += delta;
    writePrivate(ctx, file, report);
  }
}

// --- what was dropped, and when to try again ----------------------------------------------------------------

export interface Dropped {
  at: number;
  reason: string;
  bytes: number;
}

const droppedPath = (ctx: Context) => join(trailsDir(ctx), "dropped.json");

/** What was given up in the last 30 days. */
export function dropped(ctx: Context): Dropped[] {
  const all = readJsonLenient<{ dropped?: Dropped[] }>(droppedPath(ctx))?.dropped ?? [];
  return all.filter((one) => ctx.now() - one.at < DROPPED_KEPT_MS);
}

export function rememberDropped(ctx: Context, one: Dropped): void {
  writePrivate(ctx, droppedPath(ctx), { dropped: [...dropped(ctx), one].slice(-DROPPED_KEPT) });
}

export interface Retry {
  failures: number;
  /** Not before this time. */
  at: number;
  error: string;
}

const uploadPath = (ctx: Context) => join(trailsDir(ctx), "upload.json");
export const retries = (ctx: Context) => readJsonLenient<Record<string, Retry>>(uploadPath(ctx)) ?? {};

/** One session's uploads under one login, as the pauses know it. */
export const uploadOf = (login: string, sessionId: string) => ({ login, session: digest(sessionId) });

export function setRetry(ctx: Context, key: string, retry: Retry | undefined): void {
  const { [key]: before, ...others } = retries(ctx);
  if (!retry && !before) return;
  writePrivate(ctx, uploadPath(ctx), retry ? { ...others, [key]: retry } : others);
}

// --- the worker's lock --------------------------------------------------------------------------------------

/** Another worker took over: stop without writing anything more. */
export class LockLost extends Error {}

export interface WorkerLock {
  /** Whether it is still ours; asked before anything is written, it also says the worker is alive. */
  held(): boolean;
  release(): void;
}

interface LockFile {
  pid?: number;
  released?: boolean;
}

function locks(dir: string): number[] {
  return names(dir)
    .flatMap((name) => {
      const match = /^worker\.(\d+)$/.exec(name);
      return match ? [Number(match[1])] : [];
    })
    .sort((a, b) => a - b);
}

function running(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return (err as NodeJS.ErrnoException).code === "EPERM";
  }
}

/** Whether the worker of this lock file is done or gone. One that cannot be read yet was only just made. */
function free(path: string): boolean {
  let age: number;
  try {
    age = Date.now() - statSync(path).mtimeMs;
  } catch {
    return true;
  }
  const file = readJsonLenient<LockFile>(path);
  return file?.released === true || age > LOCK_STALE_MS || (file?.pid !== undefined && !running(file.pid));
}

/**
 * One worker at a time. Every lock has a number of its own and the highest one counts, so taking over from a
 * worker that died never removes a lock another one just took: whoever makes the next number first has it. The
 * last file stays behind, marked as released.
 */
export function takeLock(ctx: Context): WorkerLock | undefined {
  const dir = trailsDir(ctx);
  ensurePrivateDir(dir);
  const last = locks(dir).at(-1);
  if (last !== undefined && !free(join(dir, `worker.${last}`))) return undefined;
  const mine = (last ?? 0) + 1;
  const path = join(dir, `worker.${mine}`);
  try {
    writeFileSync(path, JSON.stringify({ pid: process.pid } satisfies LockFile), { flag: "wx", mode: 0o600 });
  } catch {
    return undefined;
  }
  const isMine = () => locks(dir).at(-1) === mine;
  if (!isMine()) {
    remove(path);
    return undefined;
  }
  for (const old of locks(dir)) if (old < mine) remove(join(dir, `worker.${old}`));
  return {
    held: () => {
      if (!isMine()) return false;
      utimesSync(path, new Date(), new Date());
      return true;
    },
    release: () => {
      try {
        if (isMine()) writeFileSync(path, JSON.stringify({ released: true } satisfies LockFile));
      } catch {
        // the next worker sees that this process is gone
      }
    },
  };
}
