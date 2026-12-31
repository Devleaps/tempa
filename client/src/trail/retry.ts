// When a failed upload is tried again. Every failure pauses its own session, longer each time. The login's other
// sessions wait too when the failure is about the login (no network, no valid login, 429), or when several
// sessions in a row fail: then it is the server.
import { AuthError } from "../auth.js";
import type { Context } from "../context.js";
import { HttpError, NetworkError } from "../http.js";
import type { Retry } from "./store.js";
import { retries, setRetry } from "./store.js";

const FIRST_RETRY_MS = 60_000;
const LAST_RETRY_MS = 15 * 60_000;
const SESSIONS_IN_A_ROW = 3;

/** One session's uploads under one login. */
export interface Upload {
  login: string;
  session: string;
}

const keyOf = ({ login, session }: Upload) => `${login}/${session}`;

/** Whether the failure says nothing about what was sent. */
function aboutLogin(err: unknown): boolean {
  if (err instanceof HttpError)
    return [401, 404, 405, 429].includes(err.status) || (err.status === 503 && !!err.retryAfterSeconds);
  return err instanceof NetworkError || err instanceof AuthError;
}

/** What went wrong, for `tempa doctor`: never a body or a path. */
function describe(err: unknown): string {
  if (err instanceof HttpError) {
    if (err.status === 404 || err.status === 405)
      return "the control plane does not support session trails yet";
    return `HTTP ${err.status}`;
  }
  if (err instanceof AuthError) return `login: ${err.kind}`;
  return err instanceof NetworkError ? "the control plane cannot be reached" : "an unexpected answer";
}

/** The pauses, for one round of uploads. */
export class Retries {
  /** Per login, how many sessions failed since one worked. */
  private readonly inARow = new Map<string, number>();

  constructor(private readonly ctx: Context) {}

  waits(upload: Upload): boolean {
    const all = retries(this.ctx);
    return this.pauses(all[upload.login]) || this.pauses(all[keyOf(upload)]);
  }

  /** What failed least goes first, so what always fails never keeps the rest waiting. */
  inOrder<T>(uploads: T[], of: (one: T) => Upload): T[] {
    const all = retries(this.ctx);
    const failures = (one: T) => all[keyOf(of(one))]?.failures ?? 0;
    return [...uploads].sort((a, b) => failures(a) - failures(b));
  }

  worked(upload: Upload): void {
    this.inARow.delete(upload.login);
    setRetry(this.ctx, upload.login, undefined);
    setRetry(this.ctx, keyOf(upload), undefined);
  }

  failed(upload: Upload, err: unknown): void {
    const inARow = (this.inARow.get(upload.login) ?? 0) + 1;
    this.inARow.set(upload.login, inARow);
    this.pause(keyOf(upload), err);
    if (aboutLogin(err) || inARow >= SESSIONS_IN_A_ROW) this.pause(upload.login, err);
  }

  /** The upload will not be tried again: its pause means nothing any more. */
  gaveUp(upload: Upload): void {
    setRetry(this.ctx, keyOf(upload), undefined);
  }

  private pauses(retry: Retry | undefined): boolean {
    const { ctx } = this;
    // A clock that was set back never blocks uploads for longer than the longest pause.
    return retry !== undefined && ctx.now() < retry.at && retry.at - ctx.now() <= LAST_RETRY_MS;
  }

  private pause(key: string, err: unknown): void {
    const failures = (retries(this.ctx)[key]?.failures ?? 0) + 1;
    const asked = err instanceof HttpError ? (err.retryAfterSeconds ?? 0) * 1000 : 0;
    const pause = Math.min(LAST_RETRY_MS, Math.max(asked, FIRST_RETRY_MS * 2 ** Math.min(failures - 1, 10)));
    setRetry(this.ctx, key, { failures, at: this.ctx.now() + pause, error: describe(err) });
  }
}
