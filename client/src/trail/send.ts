// Uploading the queued parts of the session trails: per session in order, and a part leaves the queue only when
// tempa-api confirmed that very part. What fails is tried again by a later worker (retry.ts).
import { authedRequest } from "../auth.js";
import type { Context } from "../context.js";
import { loadCredentials } from "../credentials.js";
import { readJsonLenient } from "../fsutil.js";
import { HttpError } from "../http.js";
import type { JsonResponse } from "../http.js";
import type { RepoLogin } from "../tenants.js";
import { rootOnlyHeaders } from "../tenants.js";
import { Retries } from "./retry.js";
import type { PartFile, QueuedPart, SessionFile, Track, WorkerLock } from "./store.js";
import {
  LockLost,
  dropPart,
  loginId,
  partFiles,
  partsDir,
  removePart,
  sessions,
  shiftParts,
  shiftReports,
  uploadOf,
  writeSessionFile,
} from "./store.js";

export const UPLOAD_TIMEOUT_MS = 30_000;
const MAX_RENUMBERINGS = 3;

type Outcome = "confirmed" | "off" | "refused" | { conflict: number };

function outcomeOf(err: unknown): Outcome | undefined {
  if (!(err instanceof HttpError)) return undefined;
  const body = (err.body ?? {}) as { code?: unknown; last_seq?: unknown };
  if (body.code === "trail_off") return "off";
  if (body.code === "seq_conflict" && typeof body.last_seq === "number") return { conflict: body.last_seq };
  return [400, 413, 422].includes(err.status) ? "refused" : undefined;
}

export interface Post {
  path: string;
  login: RepoLogin;
  body: Record<string, unknown>;
}

export function post(ctx: Context, { path, login, body }: Post): Promise<JsonResponse<unknown>> {
  return authedRequest<unknown>(ctx, path, {
    method: "POST",
    headers: { "content-type": "application/json", ...rootOnlyHeaders(login) },
    body: JSON.stringify(body),
    timeoutMs: UPLOAD_TIMEOUT_MS,
    tenant: login.tenant,
    endpoint: login.endpoint,
  });
}

/** Send one part. Throws when it may work later. */
async function sendPart(
  ctx: Context,
  sessionId: string,
  track: Track,
  seq: number,
  part: QueuedPart,
): Promise<Outcome> {
  try {
    const res = await post(ctx, { path: "/session-trails", login: track.login, body: { ...part.body, seq } });
    const answer = res.body as { session_id?: unknown; seq?: unknown } | null;
    if (answer?.session_id !== sessionId || answer.seq !== seq) throw new Error("not a confirmation");
    return "confirmed";
  } catch (err) {
    const outcome = outcomeOf(err);
    if (outcome) return outcome;
    throw err;
  }
}

/** The person who is logged in now, as the hook notes it down. */
export function userOf(ctx: Context, login: RepoLogin): string | undefined {
  return loadCredentials(ctx, login.tenant, login.endpoint)?.user.id;
}

interface Upload {
  ctx: Context;
  lock: WorkerLock;
  session: SessionFile;
  track: Track;
  dir: string;
}

/** The parts that may go: a part the state does not count yet is one a crash left behind. */
const ready = ({ dir, track }: Upload): PartFile[] => partFiles(dir).filter((p) => p.seq < track.next_seq);

/**
 * The server has other parts under these numbers: this machine lost its count (its files were removed, or the
 * session goes on here). The waiting parts go after the last one the server has.
 */
function renumber(up: Upload, first: number, lastSeq: number): void {
  const delta = lastSeq + 1 - first;
  up.track.next_seq += delta;
  writeSessionFile(up.ctx, up.session);
  shiftParts(up.dir, delta);
  shiftReports(up.ctx, up.session.session_id, loginId(up.track.login, up.track.user), delta);
}

async function uploadTrack(up: Upload): Promise<void> {
  const { ctx, lock, session, track, dir } = up;
  let renumberings = 0;
  for (let file = ready(up)[0]; file; file = ready(up)[0]) {
    if (!lock.held()) throw new LockLost();
    const part = readJsonLenient<QueuedPart>(file.path);
    if (!part?.body) {
      dropPart(ctx, dir, file, "unreadable");
      continue;
    }
    const outcome = await sendPart(ctx, session.session_id, track, file.seq, part);
    if (!lock.held()) throw new LockLost();
    if (typeof outcome === "object") {
      if (outcome.conflict < file.seq || renumberings++ >= MAX_RENUMBERINGS)
        throw new Error("numbers conflict");
      renumber(up, file.seq, outcome.conflict);
    } else if (outcome === "confirmed" || !file.content) {
      // A marker that is refused says nothing the server could use: it has no trail of this session.
      removePart(dir, file.seq);
    } else {
      dropPart(ctx, dir, file, outcome === "off" ? "turned_off" : "refused");
    }
  }
}

/** Upload what waits, session by session; one that fails is left for later. */
export async function uploadParts(ctx: Context, lock: WorkerLock): Promise<void> {
  const uploads = sessions(ctx)
    .flatMap((session) =>
      Object.entries(session.tracks).map(([login, track]) => ({
        key: uploadOf(login, session.session_id),
        up: { ctx, lock, session, track, dir: partsDir(ctx, session.session_id, login) } satisfies Upload,
      })),
    )
    .filter(({ up }) => ready(up).length > 0);
  const retries = new Retries(ctx);
  for (const { key, up } of retries.inOrder(uploads, (one) => one.key)) {
    // Another person logged in on this machine since: these parts are not theirs to send.
    if (retries.waits(key) || up.track.user !== userOf(ctx, up.track.login)) continue;
    try {
      await uploadTrack(up);
      retries.worked(key);
    } catch (err) {
      if (err instanceof LockLost) throw err;
      retries.failed(key, err);
    }
  }
}
