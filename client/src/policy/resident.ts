// The resident evaluator (TEMPA-123c): a background `tempa policy serve` that keeps the policy modules and the bash
// grammar loaded, so a hook process asks it over a Unix socket (~1 ms) instead of loading them itself (~25-30 ms,
// TEMPA-122). It is started on demand by the first hook that decides locally, answers only on a socket in
// ~/.tempa/run (mode 0700), loads modules only from the verified cache, and exits after an idle period. A hook
// that gets no answer in time decides in its own process, so the evaluator is never needed for a decision.
import { spawn } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import type { Server, Socket } from "node:net";
import { createConnection, createServer } from "node:net";
import { join } from "node:path";

import type { Context } from "../context.js";
import { VERSION } from "../version.js";
import type { DecisionRequest, LocalResult } from "./engine.js";
import { decideWithModule } from "./engine.js";

/** How long a hook waits for the evaluator before deciding in its own process. */
export const RESIDENT_TIMEOUT_MS = 250;
/** The evaluator exits after this long without a request (TEMPA_EVALUATOR_IDLE_MS overrides). */
export const DEFAULT_IDLE_MS = 15 * 60_000;
const MAX_REQUEST_BYTES = 1_000_000;
/** Unix socket paths are limited to ~104 bytes (macOS); a longer TEMPA_HOME decides in-process. */
const MAX_SOCKET_PATH = 100;
const STARTING_GRACE_MS = 5000;

export function runDir(ctx: Context): string {
  return join(ctx.tempaHome, "run");
}

/** One evaluator per CLI version: a newer CLI never asks an older one (its parser may differ). */
export function socketPath(ctx: Context): string {
  return join(runDir(ctx), `evaluator-${VERSION}.sock`);
}

/** Off with TEMPA_RESIDENT_EVALUATOR=0, on Windows (no Unix sockets here), and for an over-long path. */
export function residentEnabled(ctx: Context): boolean {
  const env = ctx.env.TEMPA_RESIDENT_EVALUATOR?.trim().toLowerCase();
  if (env === "0" || env === "false" || env === "off") return false;
  return ctx.platform !== "win32" && Buffer.byteLength(socketPath(ctx)) <= MAX_SOCKET_PATH;
}

function isResult(value: unknown): value is LocalResult {
  return !!value && typeof value === "object" && typeof (value as { ok?: unknown }).ok === "boolean";
}

/** The evaluator's answer, or undefined when none is running or it does not answer within `timeoutMs`. */
export function askResident(ctx: Context, request: DecisionRequest, timeoutMs = RESIDENT_TIMEOUT_MS) {
  return new Promise<LocalResult | undefined>((resolve) => {
    let buffer = "";
    let done = false;
    const finish = (result: LocalResult | undefined): void => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      socket.destroy();
      resolve(result);
    };
    const socket = createConnection(socketPath(ctx));
    const timer = setTimeout(() => finish(undefined), timeoutMs);
    socket.setEncoding("utf8");
    socket.on("connect", () => socket.write(`${JSON.stringify(request)}\n`));
    socket.on("data", (chunk: string) => {
      buffer += chunk;
      const end = buffer.indexOf("\n");
      if (end === -1) return;
      try {
        const answer: unknown = JSON.parse(buffer.slice(0, end));
        finish(isResult(answer) ? answer : undefined);
      } catch {
        finish(undefined);
      }
    });
    socket.on("error", () => finish(undefined));
    socket.on("close", () => finish(undefined));
  });
}

export type Spawner = (command: string, args: string[], env: Record<string, string | undefined>) => void;

const detached: Spawner = (command, args, env) => {
  // Never the hook's stdio: Claude Code waits for the hook's pipes to close
  spawn(command, args, { detached: true, stdio: "ignore", env }).unref();
};

/**
 * Start the evaluator in the background for the next hooks, unless one is starting already. Only from the real
 * CLI (a context with a runtime): `process.argv[1]` is the CLI it runs, dist/tempa.js or a plugin's tempa.mjs.
 */
export function startResident(ctx: Context, spawner: Spawner = detached): boolean {
  const script = process.argv[1];
  // The standalone binary (TEMPA-112) runs itself: `<binary> policy serve`, no script.
  const standalone = ctx.runtime?.standalone === true;
  if (!ctx.runtime || (!script && !standalone) || !residentEnabled(ctx)) return false;
  const marker = `${socketPath(ctx)}.starting`;
  try {
    if (Date.now() - statSync(marker).mtimeMs < STARTING_GRACE_MS) return false;
  } catch {
    // no marker: nobody is starting one
  }
  try {
    ensureRunDir(ctx);
    writeFileSync(marker, String(process.pid), { mode: 0o600 });
    const args = standalone ? ["policy", "serve"] : [script as string, "policy", "serve"];
    spawner(process.execPath, args, { ...ctx.env, TEMPA_HOME: ctx.tempaHome });
    return true;
  } catch {
    return false;
  }
}

function ensureRunDir(ctx: Context): void {
  mkdirSync(runDir(ctx), { recursive: true, mode: 0o700 });
  chmodSync(runDir(ctx), 0o700);
}

function idleMs(ctx: Context): number {
  const fromEnv = Number(ctx.env.TEMPA_EVALUATOR_IDLE_MS);
  return Number.isFinite(fromEnv) && fromEnv > 0 ? fromEnv : DEFAULT_IDLE_MS;
}

function handle(ctx: Context, socket: Socket, touch: () => void): void {
  let buffer = "";
  socket.setEncoding("utf8");
  socket.on("error", () => socket.destroy());
  socket.on("data", (chunk: string) => {
    buffer += chunk;
    if (buffer.length > MAX_REQUEST_BYTES) {
      socket.destroy();
      return;
    }
    const end = buffer.indexOf("\n");
    if (end === -1) return;
    touch();
    let request: DecisionRequest;
    try {
      request = JSON.parse(buffer.slice(0, end)) as DecisionRequest;
    } catch {
      socket.end(`${JSON.stringify({ ok: false, fallback: "evaluation_error", detail: "bad request" })}\n`);
      return;
    }
    void decideWithModule(ctx, request)
      .catch((err: unknown): LocalResult => ({
        ok: false,
        fallback: "evaluation_error",
        detail: String(err),
      }))
      .then((result) => socket.end(`${JSON.stringify(result)}\n`));
  });
}

/** Whether another evaluator answers on the socket (else the file is a leftover of one that died). */
function alive(path: string): Promise<boolean> {
  return new Promise((resolve) => {
    const probe = createConnection(path);
    probe.on("connect", () => {
      probe.destroy();
      resolve(true);
    });
    probe.on("error", () => resolve(false));
  });
}

function listen(server: Server, path: string): Promise<void> {
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(path, () => {
      server.off("error", reject);
      resolve();
    });
  });
}

export interface ResidentServer {
  close(): Promise<void>;
}

/**
 * `tempa policy serve`: answer decisions on the socket until idle for TEMPA_EVALUATOR_IDLE_MS, then `onIdle`
 * (exit). Resolves undefined when another evaluator already answers there.
 */
export async function serve(
  ctx: Context,
  onIdle: () => void = () => process.exit(0),
): Promise<ResidentServer | undefined> {
  ensureRunDir(ctx);
  const path = socketPath(ctx);
  let last = Date.now();
  const server = createServer((socket) => handle(ctx, socket, () => (last = Date.now())));
  try {
    await listen(server, path);
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== "EADDRINUSE" || (await alive(path))) return undefined;
    rmSync(path, { force: true });
    await listen(server, path);
  }
  chmodSync(path, 0o600);
  rmSync(`${path}.starting`, { force: true });
  const idle = idleMs(ctx);
  const close = (): Promise<void> =>
    new Promise((resolve) => {
      clearInterval(timer);
      server.close(() => resolve());
      if (existsSync(path)) rmSync(path, { force: true });
    });
  const timer = setInterval(
    () => {
      if (Date.now() - last < idle) return;
      void close().then(onIdle);
    },
    Math.min(idle, 30_000),
  );
  return { close };
}
