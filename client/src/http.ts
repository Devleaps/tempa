// Small fetch helpers with timeouts and readable errors.
import { CLI_VERSION_HEADER } from "./cli-version.js";
import type { FetchFn } from "./context.js";
import { VERSION } from "./version.js";

/** The control plane could not be reached at all (DNS, refused, timeout). */
export class NetworkError extends Error {
  constructor(
    message: string,
    readonly timedOut = false,
  ) {
    super(message);
  }
}

/** The control plane answered with a non-2xx status. */
export class HttpError extends Error {
  constructor(
    readonly status: number,
    readonly body: unknown,
    message: string,
    /** Retry-After in seconds, when the server sent one (a 429 or 503). */
    readonly retryAfterSeconds?: number,
  ) {
    super(message);
  }
}

/** Retry-After as seconds; the HTTP-date form and anything malformed give undefined. */
export function retryAfterSeconds(headers: Headers): number | undefined {
  const value = headers.get("retry-after")?.trim();
  if (!value || !/^\d+$/.test(value)) return undefined;
  return Number(value);
}

export interface RequestOptions {
  method?: string;
  headers?: Record<string, string>;
  /** Text, or bytes (a pack archive, TEMPA-117). */
  body?: string | Uint8Array;
  timeoutMs?: number;
}

/** The server's own message: FastAPI `detail`, OAuth `error_description`, or `error`. */
export function serverMessage(body: unknown): string | undefined {
  if (body && typeof body === "object") {
    const b = body as Record<string, unknown>;
    for (const key of ["detail", "error_description", "error"]) {
      if (typeof b[key] === "string" && b[key]) return b[key] as string;
    }
  }
  if (typeof body === "string" && body) return body.slice(0, 300);
  return undefined;
}

/**
 * The organisation (tenant) is suspended or being deleted (TEMPA-055): tempa-api answers every request with a
 * 403 that says so. The login stays valid; the CLI keeps working on its cached profile until reactivation.
 */
export function isSuspended(err: unknown): err is HttpError {
  return (
    err instanceof HttpError &&
    err.status === 403 &&
    /organisation is (suspended|being deleted)/i.test(serverMessage(err.body) ?? "")
  );
}

export interface JsonResponse<T> {
  status: number;
  headers: Headers;
  body: T;
}

/** Every request under way in this process, with what it settles to: the exit path aborts them (abortRequests). */
const inFlight = new Map<AbortController, Promise<unknown>>();
let exiting = false;

/**
 * Run one request (the fetch and reading its body) under its own AbortController: aborted at `timeoutMs`, or by
 * abortRequests when the process ends. Once the process is ending, no new request starts.
 */
async function tracked<T>(
  url: string,
  timeoutMs: number,
  work: (signal: AbortSignal) => Promise<T>,
): Promise<T> {
  if (exiting) throw new NetworkError(`Cannot reach ${new URL(url).origin}: tempa is exiting`);
  const controller = new AbortController();
  const timer = setTimeout(
    () => controller.abort(new DOMException(`timed out after ${timeoutMs} ms`, "TimeoutError")),
    timeoutMs,
  );
  timer.unref();
  const running = work(controller.signal);
  inFlight.set(
    controller,
    running.catch(() => undefined),
  );
  try {
    return await running;
  } finally {
    clearTimeout(timer);
    inFlight.delete(controller);
  }
}

/**
 * Before a hook or mcp process ends: abort every request still under way (a hook can give up on one at its
 * deadline), wait up to `withinMs` for them to settle, and refuse new ones. Ending the process with a socket still
 * open crashes Node on Windows (see exit.ts).
 */
export async function abortRequests(withinMs: number): Promise<void> {
  exiting = true;
  if (inFlight.size === 0) return;
  const settled = Promise.allSettled(inFlight.values());
  for (const controller of inFlight.keys())
    controller.abort(new DOMException("tempa is exiting", "AbortError"));
  let timer: NodeJS.Timeout | undefined;
  const gaveUp = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, withinMs);
  });
  await Promise.race([settled, gaveUp]);
  clearTimeout(timer);
}

/** Requests under way right now (tests). */
export function requestsInFlight(): number {
  return inFlight.size;
}

/** Let requests start again after abortRequests (tests only: a real process ends after it). */
export function resetExiting(): void {
  exiting = false;
}

async function send(
  fetchFn: FetchFn,
  url: string,
  options: RequestOptions,
  accept: string,
  signal: AbortSignal,
): Promise<Response> {
  const timeoutMs = options.timeoutMs ?? 10_000;
  try {
    return await fetchFn(url, {
      method: options.method ?? "GET",
      // Every request says which CLI sends it, so the control plane can tell an old one to update (TEMPA-114).
      headers: { accept, [CLI_VERSION_HEADER]: VERSION, ...options.headers },
      ...(options.body !== undefined ? { body: options.body } : {}),
      signal,
    });
  } catch (err) {
    const e = err as Error;
    const timedOut = e.name === "TimeoutError" || e.name === "AbortError";
    const reason = timedOut ? `timed out after ${timeoutMs} ms` : causeMessage(e);
    throw new NetworkError(`Cannot reach ${new URL(url).origin}: ${reason}`, timedOut);
  }
}

async function read<T>(response: Response, url: string, how: (r: Response) => Promise<T>): Promise<T> {
  try {
    return await how(response);
  } catch (err) {
    throw new NetworkError(`Lost the connection to ${new URL(url).origin}: ${causeMessage(err as Error)}`);
  }
}

function parseBody(text: string): unknown {
  if (!text) return text;
  try {
    return JSON.parse(text);
  } catch {
    return text; // keep the text
  }
}

function httpError(response: Response, url: string, body: unknown): HttpError {
  const message = serverMessage(body) ?? response.statusText;
  return new HttpError(
    response.status,
    body,
    `${response.status} from ${url}: ${message}`,
    retryAfterSeconds(response.headers),
  );
}

/** Fetch and parse JSON. Throws NetworkError when unreachable and HttpError on a non-2xx answer. */
export async function requestJson<T>(
  fetchFn: FetchFn,
  url: string,
  options: RequestOptions = {},
): Promise<JsonResponse<T>> {
  return tracked(url, options.timeoutMs ?? 10_000, async (signal) => {
    const response = await send(fetchFn, url, options, "application/json", signal);
    const body = parseBody(await read(response, url, (r) => r.text()));
    if (!response.ok) throw httpError(response, url, body);
    return { status: response.status, headers: response.headers, body: body as T };
  });
}

/** Fetch bytes (a policy module, TEMPA-123b). Throws like `requestJson`; an error body is read as JSON or text. */
export async function requestBytes(
  fetchFn: FetchFn,
  url: string,
  options: RequestOptions = {},
): Promise<JsonResponse<Uint8Array>> {
  return tracked(url, options.timeoutMs ?? 10_000, async (signal) => {
    const response = await send(fetchFn, url, options, "application/octet-stream", signal);
    if (!response.ok) throw httpError(response, url, parseBody(await read(response, url, (r) => r.text())));
    const bytes = await read(response, url, (r) => r.arrayBuffer());
    return { status: response.status, headers: response.headers, body: new Uint8Array(bytes) };
  });
}

function causeMessage(err: Error): string {
  const cause = (err as { cause?: { code?: string; message?: string } }).cause;
  return cause?.code ?? cause?.message ?? err.message;
}

export function formBody(fields: Record<string, string | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(fields)) if (value !== undefined) params.set(key, value);
  return params.toString();
}

export const FORM_HEADERS = { "content-type": "application/x-www-form-urlencoded" };
