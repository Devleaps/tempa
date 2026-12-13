// How a hook or mcp process ends. Not with process.exit() while work is under way: on Windows that crashes Node
// with "Assertion failed: !(handle->flags & UV_HANDLE_CLOSING), file src\win\async.c". process.exit() tears the
// event loop and V8's platform down at once, without waiting for background work (a socket being closed, an aborted
// fetch, WebAssembly compiling for undici's HTTP parser or a policy module); when that work then wakes the loop
// through a handle that is already closing, libuv on Windows aborts. A hook that gave up on a request at its
// deadline (#592) exits with exactly that work in flight. Ending by letting the event loop drain waits for it.
import { writeSync } from "node:fs";

import { settleRefreshes } from "./auth.js";
import { abortRequests } from "./http.js";

/** The two ways to end the process: set the exit code and let the loop drain, or exit at once. */
export interface ProcessEnd {
  setExitCode(code: number): void;
  /** The last resort, only when something still holds the event loop at `hardExitMs`. */
  exit(code: number): void;
}

const nodeProcess: ProcessEnd = {
  setExitCode: (code) => {
    process.exitCode = code;
  },
  exit: (code) => {
    writeSync(2, "tempa: something still held the event loop at exit; exiting at once\n");
    process.exit(code);
  },
};

export interface EndTiming {
  /** How long a token refresh the hook gave up on may still take to store its tokens (settleRefreshes, #623). */
  refreshSettleMs: number;
  /** How long aborted requests and the HTTP connections get to close. */
  closeMs: number;
  /** From the start of leaving: exit at once if the loop still has not drained. */
  hardExitMs: number;
}

/**
 * The budget after the answer. The hook answers by 70% of its event's timeout (hook/deadline.ts), so with at most
 * 1.3 s here it still ends inside the shortest hook timeout of a harness (5 s: 3.5 s plus 1.3 s).
 */
export const END_TIMING: EndTiming = { refreshSettleMs: 1000, closeMs: 200, hardExitMs: 1300 };

/** The global HTTP dispatcher of Node's fetch (undici), when fetch has been used. */
interface Dispatcher {
  destroy(): Promise<void>;
}

function fetchDispatcher(): Dispatcher | undefined {
  const value = (globalThis as Record<symbol, unknown>)[Symbol.for("undici.globalDispatcher.1")];
  if (value && typeof (value as Dispatcher).destroy === "function") return value as Dispatcher;
  return undefined;
}

/** Close fetch's keep-alive connections, waiting up to `withinMs`. */
async function closeConnections(withinMs: number): Promise<void> {
  const dispatcher = fetchDispatcher();
  if (!dispatcher) return;
  let timer: NodeJS.Timeout | undefined;
  const gaveUp = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, withinMs);
  });
  await Promise.race([dispatcher.destroy().catch(() => undefined), gaveUp]);
  clearTimeout(timer);
}

/**
 * End a hook or mcp process with `code`. Its answer is already on stdout (written synchronously). Lets a token
 * refresh finish, aborts every other request, closes fetch's connections, sets the exit code and returns, so the
 * process ends when the event loop drains. Only if something still holds the loop at `hardExitMs` does it exit at
 * once, from an unref'd timer that never fires when the loop drains first.
 */
export async function endProcess(
  code: number,
  end: ProcessEnd = nodeProcess,
  timing: EndTiming = END_TIMING,
): Promise<void> {
  setTimeout(() => end.exit(code), timing.hardExitMs).unref();
  await settleRefreshes(timing.refreshSettleMs);
  await Promise.all([abortRequests(timing.closeMs), closeConnections(timing.closeMs)]);
  end.setExitCode(code);
}
