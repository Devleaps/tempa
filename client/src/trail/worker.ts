// `tempa trail upload`: the one process that reads transcripts, keeps the queue and sends it. The hooks start it in
// the background after a turn, and at a session's start when something still waits.
import type { Context } from "../context.js";
import { SETTLE_MS, queuedJobs, uploadQueued } from "./capture.js";
import { linkCommits } from "./commits.js";
import { reportPulls } from "./pulls.js";
import { sendReports } from "./reports.js";
import { uploadParts } from "./send.js";
import { applyNotice, sweepSessions } from "./session.js";
import type { Notice, WorkerLock } from "./store.js";
import {
  LockLost,
  MAX_PART_AGE_MS,
  enforceLimits,
  loginId,
  notices,
  rememberDropped,
  remove,
  takeLock,
} from "./store.js";

/** Whether the next notice of the same session ends capture for this one's login. */
function stopsAfter(notice: Notice, later: Notice[]): boolean {
  const next = later.find((other) => other.session_id === notice.session_id);
  if (!next) return false;
  return next.kind === "off" || loginId(next.login, next.user) !== loginId(notice.login, notice.user);
}

/** Give the harness time to write what belongs to its last event. */
async function settle(ctx: Context, waiting: Notice[], settleMs: number): Promise<void> {
  const last = Math.max(0, ...waiting.map((notice) => notice.at));
  const wait = Math.min(settleMs, last + settleMs - ctx.now());
  if (wait > 0) await ctx.sleep(wait);
}

/**
 * Work every notice there is into the queue. One that fails stays, with the later ones of its session, for the next
 * worker (a full disk); too old, it is given up.
 */
async function workNotices(
  ctx: Context,
  lock: WorkerLock,
  settleMs: number,
  failed: Set<string>,
): Promise<void> {
  const read = () => notices(ctx).filter(({ path }) => !failed.has(path));
  let found = read();
  if (!found.length) return;
  await settle(
    ctx,
    found.flatMap(({ notice }) => (notice ? [notice] : [])),
    settleMs,
  );
  found = read();
  const stuck = new Set<string>();
  for (const [index, { path, notice }] of found.entries()) {
    if (!notice) {
      remove(path);
      continue;
    }
    const later = found.slice(index + 1).flatMap((other) => (other.notice ? [other.notice] : []));
    try {
      if (!stuck.has(notice.session_id)) {
        applyNotice(ctx, lock, notice, stopsAfter(notice, later));
        remove(path);
        continue;
      }
    } catch (err) {
      if (err instanceof LockLost) throw err;
      stuck.add(notice.session_id);
    }
    failed.add(path);
    if (ctx.now() - notice.at > MAX_PART_AGE_MS) {
      remove(path);
      rememberDropped(ctx, { at: ctx.now(), reason: "not_captured", bytes: 0 });
    }
  }
}

async function run(ctx: Context, lock: WorkerLock, settleMs: number, failed: Set<string>): Promise<void> {
  for (;;) {
    await workNotices(ctx, lock, settleMs, failed);
    sweepSessions(ctx, lock);
    linkCommits(ctx, lock);
    enforceLimits(ctx);
    if (queuedJobs(ctx).length) await uploadQueued(ctx, settleMs);
    reportPulls(ctx);
    await uploadParts(ctx, lock);
    await sendReports(ctx, lock); // after the trails they are about
    if (notices(ctx).every(({ path }) => failed.has(path))) return;
  }
}

/** Do everything there is to do, unless another process already is. */
export async function work(ctx: Context, settleMs = SETTLE_MS): Promise<void> {
  const failed = new Set<string>();
  do {
    const lock = takeLock(ctx);
    if (!lock) return;
    try {
      await run(ctx, lock, settleMs, failed);
    } catch (err) {
      if (err instanceof LockLost) return;
      throw err;
    } finally {
      lock.release();
    }
    // A hook that noticed something just before the release found the lock taken, and left it to this process.
  } while (notices(ctx).some(({ path }) => !failed.has(path)));
}
