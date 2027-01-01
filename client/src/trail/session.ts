// The worker's half of the session trails (docs/telemetry.md "Decision trail"): turns what the hooks noticed into
// numbered, redacted parts in the queue. One process at a time (store.ts `takeLock`), never on a tool call's path.
//
// A part is written before the session's state moves on, and only parts below `next_seq` are ever sent. So after a
// crash halfway the same transcript lines are read again and get the same number; none is lost or sent twice.
import { readdirSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../context.js";
import { loadVerifiedCache } from "../sync.js";
import { headSha, trailEnabled } from "./capture.js";
import { noteLines } from "./commits.js";
import { nextPiece, readable, replaced, streamAfter, streamSince, unread } from "./read.js";
import { redactJsonl } from "./redact.js";
import type { Notice, PartBody, SessionFile, Stream, Track, WorkerLock } from "./store.js";
import {
  LockLost,
  SESSION_MAX_AGE_MS,
  forgetSession,
  loginId,
  partFiles,
  partsDir,
  readSessionFile,
  rememberDropped,
  sessions,
  writePart,
  writeSessionFile,
} from "./store.js";

const SECRET_IDS_KEPT = 1000;
/** A session that went quiet this long without ending (the harness was killed) is read to where it stopped. */
export const ABANDONED_MS = 12 * 3_600_000;

/** One session being worked on: its state, and what every step needs. */
class Work {
  constructor(
    readonly ctx: Context,
    readonly lock: WorkerLock,
    readonly session: SessionFile,
  ) {}

  save(): void {
    if (!this.lock.held()) throw new LockLost();
    writeSessionFile(this.ctx, this.session);
  }

  /** Queue a part under the track's next number, then move the state on. */
  add(id: string, track: Track, part: PartBody, bytes: number, moveOn: () => void = () => undefined): void {
    if (!this.lock.held()) throw new LockLost();
    const dir = partsDir(this.ctx, this.session.session_id, id);
    writePart(this.ctx, dir, track.next_seq, this.ctx.now(), {
      bytes,
      body: { ...this.about(track), ...part },
    });
    track.next_seq += 1;
    track.ended = part.kind === "end";
    moveOn();
    this.save();
  }

  private about(track: Track): Record<string, unknown> {
    const { place } = track;
    const sha = headSha(place.root);
    return {
      session_id: this.session.session_id,
      harness: this.session.harness,
      captured_at: new Date(this.ctx.now()).toISOString(),
      ...(place.repo ? { repo: place.repo } : {}),
      ...(place.branch ? { branch: place.branch } : {}),
      ...(place.work_item ? { work_item: place.work_item } : {}),
      ...(place.profile_version ? { profile_version: place.profile_version } : {}),
      ...(sha ? { head_sha: sha } : {}),
    };
  }

  gap(
    id: string,
    track: Track,
    reason: string,
    lost: { bytes: number; entries?: number },
    then?: () => void,
  ) {
    const part: PartBody = {
      kind: "gap",
      reason,
      lost_bytes: lost.bytes,
      lost_entries: lost.entries ?? 0,
    };
    this.add(id, track, part, 0, then);
  }

  /** The gap that waited for something to follow it. */
  pendingGap(id: string, track: Track): void {
    const waiting = track.gap;
    if (waiting) this.gap(id, track, waiting.reason, waiting, () => delete track.gap);
  }
}

function skipTo(track: Track, path: string, stream: Stream | undefined, reason: string): void {
  if (!stream) return;
  const lost = stream.offset - (track.streams[path]?.offset ?? 0);
  if (lost > 0) track.gap = { reason: track.gap?.reason ?? reason, bytes: (track.gap?.bytes ?? 0) + lost };
  track.streams[path] = stream;
}

/** Capture goes on (or starts) at this notice: what the transcript holds already stays out. */
function startAt(track: Track, notice: Notice, reason: string): void {
  track.since = notice.at;
  track.skip = reason;
  if (notice.transcript === undefined || notice.size === undefined) return;
  skipTo(track, notice.transcript, streamAfter(notice.transcript, notice.size), reason);
  delete track.skip;
}

function newTrack(notice: Notice): Track {
  return {
    login: notice.login,
    ...(notice.user ? { user: notice.user } : {}),
    next_seq: 1,
    streams: {},
    secret_ids: [],
    agents: {},
    place: notice.place,
  };
}

function pause(session: SessionFile, reason: string): void {
  const track = session.active === undefined ? undefined : session.tracks[session.active];
  if (!track || track.paused) return;
  track.paused = reason;
  // The subagents' own files are not looked at again: what was not read of them is lost.
  for (const path of Object.keys(track.agents)) {
    const stream = track.streams[path];
    const lost = stream ? unread(path, stream) : 0;
    if (lost > 0) track.gap = { reason: track.gap?.reason ?? reason, bytes: (track.gap?.bytes ?? 0) + lost };
    delete track.streams[path];
  }
  track.agents = {};
}

/** The track a notice is for, active, and ready to read from where it may. */
function activate(session: SessionFile, notice: Notice): [string, Track] {
  const id = loginId(notice.login, notice.user);
  if (session.active !== undefined && session.active !== id) pause(session, "other_login");
  let track = session.tracks[id];
  if (!track) {
    track = session.tracks[id] = newTrack(notice);
    const whole =
      notice.kind === "start" && notice.fresh === true && Object.keys(session.tracks).length === 1;
    if (!whole) startAt(track, notice, "before_capture");
  } else if (track.paused) {
    startAt(track, notice, track.paused);
    delete track.paused;
  }
  track.login = notice.login;
  track.place = { ...track.place, ...notice.place };
  session.active = id;
  return [id, track];
}

/** Whether the profile that applies now has turned the trail off since the notice. */
function turnedOff(ctx: Context, track: Track): boolean {
  const { login, place } = track;
  const cached = loadVerifiedCache(
    ctx,
    login.endpoint,
    place.repo_key,
    login.tenant,
    login.rootOnly === true,
  );
  return cached !== undefined && !trailEnabled(cached.profile);
}

/** Claude Code keeps a subagent's transcript in `<session>/subagents/agent-<id>.jsonl`, next to the session's. */
function findSubagents(session: SessionFile, track: Track): void {
  if (session.harness !== "claude-code" || !session.transcript) return;
  const dir = join(session.transcript.replace(/\.jsonl$/i, ""), "subagents");
  let files: string[];
  try {
    files = readdirSync(dir);
  } catch {
    return;
  }
  for (const file of files) {
    const id = /^agent-(.+)\.jsonl$/.exec(file)?.[1];
    if (id) track.agents[join(dir, file)] ??= { id };
  }
}

/** Where to start in a transcript that was not read before. */
function open(track: Track, path: string): Stream | undefined {
  return track.since === undefined ? streamAfter(path, 0) : streamSince(path, track.since);
}

/** Queue what one transcript holds beyond what was read of it, up to byte `limit`. */
function readStream(work: Work, id: string, track: Track, path: string, limit: number, last: boolean): void {
  if (track.skip && path === work.session.transcript) {
    skipTo(track, path, open(track, path), track.skip);
    if (track.streams[path]) delete track.skip;
  }
  let stream = (track.streams[path] ??= open(track, path) as Stream);
  if (!stream) {
    delete track.streams[path];
    return;
  }
  if (replaced(path, stream)) {
    const again = open(track, path);
    if (!again) return;
    work.gap(id, track, "transcript_replaced", { bytes: 0 }, () => (track.streams[path] = again));
    stream = again;
  }
  const agent = track.agents[path];
  const from = agent ? { agent_id: agent.id, ...(agent.type ? { agent_type: agent.type } : {}) } : {};
  for (
    let piece = nextPiece(path, stream, limit, last);
    piece;
    piece = nextPiece(path, stream, limit, last)
  ) {
    stream = piece.stream;
    const next = stream;
    const moveOn = () => (track.streams[path] = next);
    if ("tooLong" in piece) {
      work.pendingGap(id, track);
      work.gap(id, track, "line_too_long", { bytes: piece.tooLong, entries: 1 }, moveOn);
      continue;
    }
    const { lines } = piece;
    const clean = redactJsonl(lines, new Set(track.secret_ids));
    if (!clean.entries) {
      moveOn();
      work.save();
      continue;
    }
    work.pendingGap(id, track);
    const part: PartBody = { kind: "content", transcript: clean.text, redactions: clean.redactions, ...from };
    work.add(id, track, part, piece.bytes, () => {
      moveOn();
      track.secret_ids = [...new Set([...track.secret_ids, ...clean.secretIds])].slice(-SECRET_IDS_KEPT);
      track.work = noteLines(track.work, lines, track.place.root, work.session.at);
    });
  }
}

/** The session's own transcript first, then its subagents' files. */
function capture(work: Work, id: string, track: Track, limit = Infinity, last = false): void {
  const { session } = work;
  if (session.transcript) readStream(work, id, track, session.transcript, limit, last);
  findSubagents(session, track);
  for (const path of Object.keys(track.agents)) readStream(work, id, track, path, Infinity, last);
  work.save();
}

/** Whether a transcript of the session is not there or cannot be read, so nobody knows what it held last. */
function missesTranscript(session: SessionFile, track: Track): boolean {
  const main = session.transcript;
  // Nothing was read and there is nothing to read: a session that was opened and closed again.
  if (track.next_seq === 1 && !(main && track.streams[main])) return false;
  return !main || [main, ...Object.keys(track.agents)].some((path) => !readable(path));
}

/** Mark the session's end, but only when everything there is was read. */
function finish(work: Work, id: string, track: Track): void {
  if (track.ended) return;
  const reason = work.session.ended;
  const left = Object.entries(track.streams).some(([path, stream]) => unread(path, stream) > 0);
  if (left) return;
  if (missesTranscript(work.session, track)) work.gap(id, track, "transcript_missing", { bytes: 0 });
  if (track.next_seq === 1) return;
  work.pendingGap(id, track);
  const why = reason && /^[a-z][a-z_]{1,31}$/.test(reason) ? reason : "other";
  work.add(id, track, { kind: "end", reason: why }, 0);
}

/**
 * Work one notice into the session's state and the queue. When capture `stopsAfter` it, the transcript is read up
 * to the size it had at the notice: nothing that was written later.
 */
export function applyNotice(ctx: Context, lock: WorkerLock, notice: Notice, stopsAfter = false): void {
  const session: SessionFile = readSessionFile(ctx, notice.session_id) ?? {
    session_id: notice.session_id,
    harness: notice.harness,
    tracks: {},
    at: notice.at,
  };
  const work = new Work(ctx, lock, session);
  session.at = Math.max(session.at, notice.at);
  if (notice.kind === "end") session.ended = notice.reason ?? "other";
  else delete session.ended;
  if (notice.kind === "off") {
    if (!Object.keys(session.tracks).length) return;
    pause(session, "turned_off");
    return work.save();
  }
  const [id, track] = activate(session, notice);
  if (notice.transcript) session.transcript = notice.transcript;
  if (notice.agent) {
    const { transcript, ...agent } = notice.agent;
    track.agents[transcript] = agent;
  }
  if (turnedOff(ctx, track)) pause(session, "turned_off");
  work.save();
  if (track.paused || notice.kind === "start" || notice.kind === "prompt") return;
  capture(work, id, track, stopsAfter ? (notice.size ?? 0) : Infinity, notice.kind === "end");
  if (notice.kind === "end") finish(work, id, track);
}

/** Whether a transcript holds anything that was not read, a new subagent's file included. */
function hasMore(session: SessionFile, track: Track): boolean {
  findSubagents(session, track);
  return [...(session.transcript ? [session.transcript] : []), ...Object.keys(track.agents)].some((path) => {
    const stream = track.streams[path];
    return stream ? unread(path, stream) > 0 : readable(path);
  });
}

/**
 * Read what sessions left that never ended, and what a harness still wrote after a session's end; and forget the
 * sessions nothing was heard of for a long time.
 */
export function sweepSessions(ctx: Context, lock: WorkerLock): void {
  for (const session of sessions(ctx)) {
    const quiet = ctx.now() - session.at;
    if (quiet > SESSION_MAX_AGE_MS) {
      if (!lock.held()) throw new LockLost();
      const left = Object.keys(session.tracks).flatMap((id) =>
        partFiles(partsDir(ctx, session.session_id, id)),
      );
      if (left.length) rememberDropped(ctx, { at: ctx.now(), reason: "session_age", bytes: 0 });
      forgetSession(ctx, session);
      continue;
    }
    const id = session.active;
    const track = id === undefined ? undefined : session.tracks[id];
    if (id === undefined || !track || track.paused) continue;
    const ended = session.ended !== undefined;
    if (ended ? !hasMore(session, track) : track.ended || quiet < ABANDONED_MS) continue;
    if (turnedOff(ctx, track)) continue;
    const work = new Work(ctx, lock, session);
    capture(work, id, track, Infinity, ended);
    if (ended) finish(work, id, track);
  }
}
