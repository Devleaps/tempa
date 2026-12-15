// The built CLI (dist/tempa.js) ending real hook processes while work is still under way (fix/windows-exit-crash):
// no cached profile and a control plane that does not answer or cannot be reached, so the hook gives up on a
// request at a deadline, or a token refresh is still in flight. On Windows, process.exit() with such work in flight
// crashed Node under 0.1.7 with "Assertion failed: !(handle->flags & UV_HANDLE_CLOSING), file src\win\async.c", and
// the launcher then blocked the event. Off by default (it spawns processes that wait for deadlines); the
// client-windows-exit CI job runs it with TEMPA_EXIT_SMOKE=1 after the build, on Node 20, 22 and 24.
import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import type { Server, Socket } from "node:net";
import { createServer } from "node:net";
import { fileURLToPath } from "node:url";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import type { HookPayload } from "../src/harness/claude-code.js";
import { HOOK_TIMEOUTS_MS } from "../src/hook/deadline.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { gitRepo } from "./profiles.js";

const CLI = fileURLToPath(new URL("../dist/tempa.js", import.meta.url));
const RUNS = Number(process.env.TEMPA_EXIT_SMOKE_RUNS ?? 3);
const LAUNCHER = fileURLToPath(new URL("../../plugins/core/bin/tempa-launch", import.meta.url));
/** Claude Code runs a hook's shell line through Git Bash on Windows. */
const SHELL = process.platform === "win32" ? "C:\\Program Files\\Git\\bin\\bash.exe" : "/bin/sh";

function payload(name: string, overrides: Partial<HookPayload>): HookPayload {
  const raw = JSON.parse(
    readFileSync(new URL(`./fixtures/claude-code/${name}.json`, import.meta.url), "utf8"),
  ) as HookPayload;
  return { ...raw, ...overrides };
}

/** A control plane that accepts connections and never answers. */
function hangingServer(): Promise<{ server: Server; sockets: Set<Socket>; port: number }> {
  const sockets = new Set<Socket>();
  const server = createServer((socket) => {
    sockets.add(socket);
    socket.on("error", () => undefined);
    socket.on("close", () => sockets.delete(socket));
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      resolve({ server, sockets, port: typeof address === "object" && address ? address.port : 0 });
    });
  });
}

/** The environment minus Tempa's own variables, plus the test's home. */
function hookEnv(ctx: ReturnType<typeof testContext>): Record<string, string> {
  const inherited = Object.fromEntries(
    Object.entries(process.env).flatMap(([k, v]) =>
      v === undefined || k.toUpperCase().startsWith("TEMPA_") ? [] : [[k, v]],
    ),
  );
  return {
    ...inherited,
    ...(ctx.env as Record<string, string>),
    HOME: ctx.home,
    USERPROFILE: ctx.home,
    TEMPA_HOME: ctx.tempaHome,
    TEMPA_MANAGED_CONFIG: ctx.managedConfigPath,
    TEMPA_SKIP_CLAUDE_VERSION: "1",
    TEMPA_RESIDENT_EVALUATOR: "0",
    TEMPA_NODE: process.execPath,
    TEMPA_CLI: CLI,
    TEMPA_LAUNCH_PATH_ONLY: "1",
  };
}

interface Ran {
  status: number | null;
  signal: NodeJS.Signals | null;
  stdout: string;
  stderr: string;
  ms: number;
}

/**
 * One hook process: through the plugin's launcher as Claude Code runs it (Git Bash on Windows), or the CLI itself.
 * Not spawnSync: a test worker blocked for a minute misses vitest's own messages.
 */
function hook(ctx: ReturnType<typeof testContext>, input: HookPayload, launcher = false): Promise<Ran> {
  const started = Date.now();
  const [command, args] = launcher
    ? [SHELL, [LAUNCHER, "hook", "--harness", "claude-code"]]
    : [process.execPath, [CLI, "hook", "--harness", "claude-code"]];
  const child = spawn(command, args, { env: hookEnv(ctx), windowsHide: true });
  let stdout = "";
  let stderr = "";
  child.stdout.setEncoding("utf8").on("data", (d: string) => (stdout += d));
  child.stderr.setEncoding("utf8").on("data", (d: string) => (stderr += d));
  const killer = setTimeout(() => child.kill(), 20_000);
  child.stdin.end(JSON.stringify(input));
  return new Promise((resolve) => {
    child.on("close", (status, signal) => {
      clearTimeout(killer);
      resolve({ status, signal, stdout, stderr, ms: Date.now() - started });
    });
  });
}

function expectClean(r: Ran, allowed: number[], event: "PreToolUse" | "Stop"): void {
  expect(r.stderr).not.toContain("Assertion failed");
  // The event loop drained: the process never needed exit.ts's last resort.
  expect(r.stderr).not.toContain("exiting at once");
  expect(r.signal, r.stderr).toBeNull();
  expect(allowed, `status ${r.status}: ${r.stderr}`).toContain(r.status);
  // Inside the event's hook timeout in Claude Code's manifest, with a second of room for a slow runner.
  expect(r.ms, r.stderr).toBeLessThan((HOOK_TIMEOUTS_MS["claude-code"][event] ?? 0) + 1000);
}

const smoke = !!process.env.TEMPA_EXIT_SMOKE && existsSync(CLI);
const SLOW = { timeout: 120_000 };

describe.skipIf(!smoke)("hook processes end cleanly with work in flight (TEMPA_EXIT_SMOKE)", () => {
  let hanging: Awaited<ReturnType<typeof hangingServer>>;

  beforeAll(async () => {
    hanging = await hangingServer();
  });

  afterAll(() => {
    for (const socket of hanging.sockets) socket.destroy();
    hanging.server.close();
  });

  /** A logged-in home with no cached profile whose control plane hangs; `expired`: the next request refreshes. */
  function home(expired: boolean) {
    const ctx = testContext();
    ctx.clock.now = Date.now(); // the spawned hooks run on the real clock
    const cp = new FakeControlPlane(ctx.clock, `http://127.0.0.1:${hanging.port}`);
    if (expired) cp.accessTtl = -60;
    seedLogin(ctx, cp);
    return { ctx, repo: gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" }) };
  }

  it("ends a Stop hook whose heartbeat is still waiting for the control plane", SLOW, async () => {
    for (let i = 0; i < RUNS; i++) {
      // A fresh home each run: a heartbeat goes out at most every 10 minutes.
      const { ctx, repo } = home(false);
      const r = await hook(ctx, payload("stop", { cwd: repo, session_id: `stop-${i}` }));
      expectClean(r, [0], "Stop");
      expect(r.stdout).toBe("");
    }
  });

  it("ends a Stop hook with a token refresh in flight", SLOW, async () => {
    for (let i = 0; i < RUNS; i++) {
      const { ctx, repo } = home(true);
      expectClean(await hook(ctx, payload("stop", { cwd: repo, session_id: `refresh-${i}` })), [0], "Stop");
    }
  });

  it("ends a PreToolUse hook that hits its deadline with a request in flight", SLOW, async () => {
    for (let i = 0; i < RUNS; i++) {
      const { ctx, repo } = home(false);
      const r = await hook(ctx, payload("pre-tool-use-bash", { cwd: repo, session_id: `pre-${i}` }));
      // The gate answers (a decision on stdout, exit 0) or fails closed (exit 2): never a crash.
      expectClean(r, [0, 2], "PreToolUse");
    }
  });

  it(
    "never blocks Stop through the launcher, with no cached profile and a silent control plane",
    SLOW,
    async () => {
      for (let i = 0; i < RUNS; i++) {
        const { ctx, repo } = home(false);
        const stop = await hook(ctx, payload("stop", { cwd: repo, session_id: `ls-${i}` }), true);
        expectClean(stop, [0], "Stop");
        expect(stop.stderr).not.toContain("blocking (fail closed)");
        const pre = await hook(ctx, payload("pre-tool-use-bash", { cwd: repo, session_id: `lp-${i}` }), true);
        expectClean(pre, [0, 2], "PreToolUse");
      }
    },
  );

  it("ends PreToolUse and Stop hooks when the control plane cannot be reached at all", SLOW, async () => {
    const ctx = testContext();
    ctx.clock.now = Date.now();
    // A port nothing listens on: the connection is refused at once.
    seedLogin(ctx, new FakeControlPlane(ctx.clock, "http://127.0.0.1:9"));
    const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    for (let i = 0; i < RUNS; i++) {
      expectClean(
        await hook(ctx, payload("pre-tool-use-bash", { cwd: repo, session_id: `off-${i}` })),
        [0, 2],
        "PreToolUse",
      );
      expectClean(await hook(ctx, payload("stop", { cwd: repo, session_id: `off-${i}` })), [0], "Stop");
    }
  });

  it("ends a SessionStart hook while the control plane does not answer", SLOW, async () => {
    for (let i = 0; i < RUNS; i++) {
      const { ctx, repo } = home(false);
      const r = await hook(ctx, payload("session-start", { cwd: repo, session_id: `start-${i}` }));
      expect(r.stderr).not.toContain("Assertion failed");
      expect([0], `status ${r.status}: ${r.stderr}`).toContain(r.status);
    }
  });
});
