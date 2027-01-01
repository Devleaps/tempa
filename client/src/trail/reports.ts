// The queue of what is reported next to the transcripts: a session's links to commits, and a pull request's commits.
// A file per report under ~/.tempa/trails/reports, 0600. Reports hold commit ids and names of repos and branches,
// never transcript text. The server stores the same report once, so sending one twice does no harm.
import { randomUUID } from "node:crypto";
import { readdirSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../context.js";
import { ensurePrivateDir, readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import { HttpError } from "../http.js";
import type { RepoLogin } from "../tenants.js";
import { Retries } from "./retry.js";
import { post, userOf } from "./send.js";
import type { WorkerLock } from "./store.js";
import { LockLost, MAX_PART_AGE_MS, loginId, remove, trailsDir, uploadOf } from "./store.js";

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
  ensurePrivateDir(trailsDir(ctx));
  const name = `${String(ctx.now()).padStart(15, "0")}-${randomUUID()}.json`;
  writeJsonAtomic(join(reportsDir(ctx), name), report, { mode: 0o600, dirMode: 0o700 });
}

export function queuedReports(ctx: Context): string[] {
  try {
    return readdirSync(reportsDir(ctx))
      .filter((name) => name.endsWith(".json"))
      .sort()
      .map((name) => join(reportsDir(ctx), name));
  } catch {
    return [];
  }
}

/** Whether the server will never take this report: it is not valid, or the trail is off for the repo. */
function refused(err: unknown): boolean {
  if (!(err instanceof HttpError)) return false;
  const code = (err.body as { code?: unknown } | null)?.code;
  return code === "trail_off" || [400, 413, 422].includes(err.status);
}

/** When it was queued, from the file's name. */
const queuedAt = (file: string) => Number(/(\d{15})-[^\\/]*$/.exec(file)?.[1] ?? 0);

/**
 * Send what waits. What fails stays for a later worker, up to MAX_PART_AGE_MS: also when the server does not have
 * the trail it is about yet, or is too old to know these reports.
 */
export async function sendReports(ctx: Context, lock: WorkerLock): Promise<void> {
  const retries = new Retries(ctx);
  const waiting = queuedReports(ctx).flatMap((file) => {
    const report = readJsonLenient<Report>(file);
    if (report?.body && ctx.now() - queuedAt(file) < MAX_PART_AGE_MS) {
      // Paused apart from the transcripts: a server that does not know these reports does take those.
      const upload = uploadOf(`${loginId(report.login, report.user)}-commits`, report.session);
      return [{ file, report, upload }];
    }
    remove(file);
    return [];
  });
  for (const { file, report, upload } of retries.inOrder(waiting, (one) => one.upload)) {
    if (!lock.held()) throw new LockLost();
    if (retries.waits(upload) || report.user !== userOf(ctx, report.login)) continue;
    try {
      await post(ctx, report);
      retries.worked(upload);
    } catch (err) {
      if (!refused(err)) {
        retries.failed(upload, err);
        continue;
      }
      retries.gaveUp(upload);
    }
    remove(file);
  }
}
