// How a hook or mcp process ends (fix/windows-exit-crash): never process.exit() with a request in flight, which
// crashed Node on Windows in 0.1.7. The requests are aborted and settled, fetch's connections closed, the exit code
// set, and the process left to end when its event loop drains; exiting at once is only the last resort.
import { readFileSync } from "node:fs";
import type { Server, Socket } from "node:net";
import { createServer } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ProcessEnd } from "../src/exit.js";
import { endProcess } from "../src/exit.js";
import { NetworkError, abortRequests, requestJson, requestsInFlight, resetExiting } from "../src/http.js";

const DISPATCHER = Symbol.for("undici.globalDispatcher.1");
const FAST = { refreshSettleMs: 50, closeMs: 200, hardExitMs: 10_000 };

/** A server that accepts connections and never answers; `closed` counts the sockets the client closed. */
async function silentServer(): Promise<{
  url: string;
  server: Server;
  closed: () => number;
  sockets: Set<Socket>;
}> {
  const sockets = new Set<Socket>();
  let closed = 0;
  const server = createServer((socket) => {
    sockets.add(socket);
    socket.resume(); // read the request, so the client's close is seen
    socket.on("error", () => undefined);
    socket.on("close", () => {
      closed += 1;
      sockets.delete(socket);
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : 0;
  return { url: `http://127.0.0.1:${port}/v1/decide`, server, closed: () => closed, sockets };
}

function fakeEnd(): ProcessEnd & { code?: number; exited: number[] } {
  const end: ProcessEnd & { code?: number; exited: number[] } = {
    exited: [],
    setExitCode: (code) => {
      end.code = code;
    },
    exit: (code) => {
      end.exited.push(code);
    },
  };
  return end;
}

afterEach(() => {
  resetExiting();
  vi.useRealTimers();
});

describe("ending a hook process", () => {
  // First: the next test destroys fetch's global dispatcher, as a real hook process does at its end.
  it("still times a request out on its own", async () => {
    const silent = await silentServer();
    try {
      const err = await requestJson(fetch, silent.url, { timeoutMs: 100 }).catch((e: unknown) => e);
      expect(err).toBeInstanceOf(NetworkError);
      expect((err as NetworkError).timedOut).toBe(true);
      expect((err as NetworkError).message).toContain("timed out after 100 ms");
    } finally {
      for (const socket of silent.sockets) socket.destroy();
      silent.server.close();
    }
  });

  it("aborts a request still in flight and sets the exit code instead of exiting", async () => {
    const silent = await silentServer();
    try {
      const request = requestJson(fetch, silent.url, { method: "POST", body: "{}", timeoutMs: 30_000 });
      const outcome = request.then(
        () => "answered",
        (err: unknown) => err,
      );
      await vi.waitFor(() => expect(silent.sockets.size).toBe(1));
      expect(requestsInFlight()).toBe(1);

      const end = fakeEnd();
      await endProcess(2, end, FAST);

      expect(end.code).toBe(2);
      expect(end.exited).toEqual([]);
      expect(requestsInFlight()).toBe(0);
      const err = await outcome;
      expect(err).toBeInstanceOf(NetworkError);
      expect((err as NetworkError).message).toContain("Cannot reach http://127.0.0.1");
      await vi.waitFor(() => expect(silent.closed()).toBe(1));
    } finally {
      for (const socket of silent.sockets) socket.destroy();
      silent.server.close();
    }
  });

  it("starts no new request once the process is ending", async () => {
    await abortRequests(10);
    const fetchFn = vi.fn(fetch);
    await expect(requestJson(fetchFn, "http://127.0.0.1:9/v1/heartbeat")).rejects.toThrow("tempa is exiting");
    expect(fetchFn).not.toHaveBeenCalled();
  });

  it("closes fetch's connections (undici's global dispatcher)", async () => {
    const original = (globalThis as Record<symbol, unknown>)[DISPATCHER];
    const destroy = vi.fn(async () => undefined);
    (globalThis as Record<symbol, unknown>)[DISPATCHER] = { destroy };
    try {
      await endProcess(0, fakeEnd(), FAST);
      expect(destroy).toHaveBeenCalledOnce();
    } finally {
      (globalThis as Record<symbol, unknown>)[DISPATCHER] = original;
    }
  });

  it("does not wait longer than its budget for a dispatcher that never closes", async () => {
    const original = (globalThis as Record<symbol, unknown>)[DISPATCHER];
    (globalThis as Record<symbol, unknown>)[DISPATCHER] = { destroy: () => new Promise(() => undefined) };
    try {
      const started = Date.now();
      const end = fakeEnd();
      await endProcess(0, end, FAST);
      expect(Date.now() - started).toBeLessThan(1000);
      expect(end.code).toBe(0);
    } finally {
      (globalThis as Record<symbol, unknown>)[DISPATCHER] = original;
    }
  });

  it("exits at once only from an unref'd last-resort timer", async () => {
    const timers: NodeJS.Timeout[] = [];
    const real = globalThis.setTimeout;
    const spy = vi.spyOn(globalThis, "setTimeout").mockImplementation(((fn: () => void, ms?: number) => {
      const timer = real(fn, ms);
      timers.push(timer);
      return timer;
    }) as typeof setTimeout);
    const end = fakeEnd();
    try {
      await endProcess(3, end, { ...FAST, hardExitMs: 30 });
    } finally {
      spy.mockRestore();
    }
    const lastResort = timers[0] as NodeJS.Timeout;
    expect(lastResort.hasRef()).toBe(false);
    expect(end.exited).toEqual([]);
    // In a real hook the drained loop ends the process first; here vitest keeps the loop alive, so it fires.
    await new Promise((resolve) => real(resolve, 80));
    expect(end.exited).toEqual([3]);
  });

  it("is how main.ts ends a hook: never process.exit() itself", () => {
    const main = readFileSync(new URL("../src/main.ts", import.meta.url), "utf8");
    expect(main).toContain("await endProcess(code)");
    expect(main).not.toMatch(/process\.exit\([^)]/);
  });
});
