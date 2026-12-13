// The resident evaluator (TEMPA-123c): `tempa policy serve` keeps the modules and the grammar warm on a Unix
// socket, the hook asks it first and decides in its own process when it gets no answer.
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { createConnection } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, describe, expect, it } from "vitest";

import type { PolicyWasm } from "../src/generated/index.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool, sessionRepos } from "../src/hook/state.js";
import type { DecisionRequest } from "../src/policy/engine.js";
import { modulePath, sha256Hex } from "../src/policy/modules.js";
import type { ResidentServer, Spawner } from "../src/policy/resident.js";
import {
  askResident,
  residentEnabled,
  runDir,
  serve,
  socketPath,
  startResident,
} from "../src/policy/resident.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import type { TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const FIXTURE = new Uint8Array(readFileSync(new URL("./fixtures/policy/fixture.wasm", import.meta.url)));
const WASM: PolicyWasm = {
  sha256: sha256Hex(FIXTURE),
  size: FIXTURE.length,
  abi: "1.3",
  opa: "1.22.0",
  entrypoints: ["fixture/decisions", "fixture/guidances"],
};
const WHY = { node: "devleaps", mode: "locked" as const, version: "3f2c1a9" };

const servers: ResidentServer[] = [];
afterEach(async () => {
  await Promise.all(servers.splice(0).map((s) => s.close()));
});

/** A context whose ~/.tempa is short enough for a Unix socket path, with the fixture module cached. */
function context(): TestContext {
  const ctx = testContext();
  // A short path: a Unix socket path has a length limit. Windows has no /tmp (TEMPA-115).
  const base = process.platform === "win32" ? join(tmpdir(), "tempa-rs-") : "/tmp/tempa-rs-";
  ctx.tempaHome = join(mkdtempSync(base), ".tempa");
  mkdirSync(join(ctx.tempaHome, "cache", "policies"), { recursive: true });
  writeFileSync(modulePath(ctx, WASM.sha256), FIXTURE);
  return ctx;
}

async function started(ctx: TestContext, onIdle: () => void = () => undefined): Promise<ResidentServer> {
  const server = await serve(ctx, onIdle);
  if (!server) throw new Error("no server");
  servers.push(server);
  return server;
}

function request(command: string): DecisionRequest {
  return {
    wasm: WASM,
    event: {
      session_id: "s",
      source_client: "claude-code",
      tool_name: "Bash",
      command,
      parameters: {},
      enabled_bundles: ["fixture"],
      workspace_root: "/workspace",
      cwd: "/workspace",
      home: null,
    },
    default_decision: "ask",
    bundle_version: "3f2c1a9",
  };
}

describe("the resident evaluator", () => {
  // The resident evaluator is off on Windows (residentEnabled), TEMPA-115.
  it.skipIf(process.platform === "win32")("answers decisions on a private socket", async () => {
    const ctx = context();
    expect(residentEnabled(ctx)).toBe(true);
    await started(ctx);
    expect(statSync(runDir(ctx)).mode & 0o777).toBe(0o700);
    expect(statSync(socketPath(ctx)).mode & 0o777).toBe(0o600);
    expect(await askResident(ctx, request("rm -rf build"))).toEqual({
      ok: true,
      decision: {
        decision: "deny",
        reason: "rm is not allowed; use trash",
        guidance: null,
        policy_ids: ["fixture"],
        bundle_version: "3f2c1a9",
      },
      needsServer: false,
      module: WASM.sha256,
    });
    expect(await askResident(ctx, request("make"))).toMatchObject({
      ok: true,
      decision: { decision: "ask", policy_ids: ["tempa/default-decision"] },
    });
  });

  // The resident evaluator is off on Windows (residentEnabled), TEMPA-115.
  it.skipIf(process.platform === "win32")("decides warm calls well inside 30 ms at p95", async () => {
    const ctx = context();
    await started(ctx);
    await askResident(ctx, request("ls")); // loads the module and the grammar
    const times: number[] = [];
    for (let i = 0; i < 50; i++) {
      const t = performance.now();
      expect((await askResident(ctx, request(`cd src && ls -la | grep x${i} && cat README.md`)))?.ok).toBe(
        true,
      );
      times.push(performance.now() - t);
    }
    times.sort((a, b) => a - b);
    expect(times[Math.floor(times.length * 0.95)]).toBeLessThan(30);
  });

  // The resident evaluator is off on Windows (residentEnabled), TEMPA-115.
  it.skipIf(process.platform === "win32")(
    "says why it cannot decide, and keeps serving after a bad request",
    async () => {
      const ctx = context();
      await started(ctx);
      const missing = { ...request("ls"), wasm: { ...WASM, sha256: "b".repeat(64) } };
      expect(await askResident(ctx, missing)).toEqual({ ok: false, fallback: "not_downloaded" });
      const reply = await new Promise<string>((resolve) => {
        const socket = createConnection(socketPath(ctx));
        let text = "";
        socket.setEncoding("utf8");
        socket.on("connect", () => socket.write("not json\n"));
        socket.on("data", (chunk: string) => (text += chunk));
        socket.on("close", () => resolve(text));
      });
      expect(JSON.parse(reply)).toMatchObject({ ok: false, fallback: "evaluation_error" });
      expect((await askResident(ctx, request("ls")))?.ok).toBe(true);
    },
  );

  // The resident evaluator is off on Windows (residentEnabled), TEMPA-115.
  it.skipIf(process.platform === "win32")(
    "is not there to ask when none runs, and the answer comes at once",
    async () => {
      const ctx = context();
      const t = performance.now();
      expect(await askResident(ctx, request("ls"))).toBeUndefined();
      expect(performance.now() - t).toBeLessThan(100);
    },
  );

  // The resident evaluator is off on Windows (residentEnabled), TEMPA-115.
  it.skipIf(process.platform === "win32")(
    "takes over a socket left by one that died, but never from one that runs",
    async () => {
      const ctx = context();
      mkdirSync(runDir(ctx), { recursive: true });
      writeFileSync(socketPath(ctx), "left over");
      await started(ctx);
      expect((await askResident(ctx, request("ls")))?.ok).toBe(true);
      expect(await serve(ctx)).toBeUndefined();
    },
  );

  // The resident evaluator is off on Windows (residentEnabled), TEMPA-115.
  it.skipIf(process.platform === "win32")("exits after its idle time and removes its socket", async () => {
    const ctx = context();
    ctx.env.TEMPA_EVALUATOR_IDLE_MS = "40";
    let idle = false;
    await serve(ctx, () => (idle = true));
    await new Promise((resolve) => setTimeout(resolve, 200));
    expect(idle).toBe(true);
    expect(await askResident(ctx, request("ls"))).toBeUndefined();
  });

  it("is started in the background by the real CLI only, once while it starts", () => {
    const ctx = context();
    const calls: { command: string; args: string[]; env: Record<string, string | undefined> }[] = [];
    const spawner: Spawner = (command, args, env) => calls.push({ command, args, env });
    expect(startResident(ctx, spawner)).toBe(false); // tests have no runtime: never a real process
    ctx.runtime = { node: process.execPath };
    expect(startResident(ctx, spawner)).toBe(true);
    expect(calls[0]?.command).toBe(process.execPath);
    expect(calls[0]?.args.slice(1)).toEqual(["policy", "serve"]);
    expect(calls[0]?.env.TEMPA_HOME).toBe(ctx.tempaHome);
    expect(startResident(ctx, spawner)).toBe(false);
    expect(calls).toHaveLength(1);
  });

  it("is started by the standalone binary as itself, without a script (TEMPA-112)", () => {
    const ctx = context();
    const calls: { command: string; args: string[] }[] = [];
    const spawner: Spawner = (command, args) => calls.push({ command, args });
    ctx.runtime = { node: "/opt/tempa/tempa-linux-x64", standalone: true };
    expect(startResident(ctx, spawner)).toBe(true);
    expect(calls).toEqual([{ command: process.execPath, args: ["policy", "serve"] }]);
  });

  it("is off with TEMPA_RESIDENT_EVALUATOR=0, on Windows, and for a socket path too long", () => {
    const ctx = context();
    ctx.env.TEMPA_RESIDENT_EVALUATOR = "0";
    expect(residentEnabled(ctx)).toBe(false);
    const windows = context();
    windows.platform = "win32";
    expect(residentEnabled(windows)).toBe(false);
    const deep = context();
    deep.tempaHome = join("/tmp", "x".repeat(120), ".tempa");
    expect(residentEnabled(deep)).toBe(false);
  });
});

describe("the hook with a resident evaluator", () => {
  function payload(name: string, overrides: Partial<HookPayload>): HookPayload {
    const raw = JSON.parse(
      readFileSync(new URL(`./fixtures/claude-code/${name}.json`, import.meta.url), "utf8"),
    ) as HookPayload;
    return { ...raw, ...overrides };
  }

  // The resident evaluator is off on Windows (residentEnabled), TEMPA-115.
  it.skipIf(process.platform === "win32")(
    "asks it first, and decides in its own process when none runs",
    async () => {
      const ctx = context();
      ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
      const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
      const policies = { ...SIGNED_EXAMPLE.policies, bundles: [{ name: "fixture", why: WHY }], wasm: WASM };
      cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, { policies }) });
      ctx.fetch = cp.fetch;
      seedLogin(ctx, cp);
      const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
      await handleClaudeCodeHook(ctx, payload("session-start", { cwd: repo }));
      const bash = () =>
        handleClaudeCodeHook(
          ctx,
          payload("pre-tool-use-bash", { cwd: repo, tool_input: { command: "rm x" } }),
        );
      const evaluators = () =>
        readSpool(ctx)
          .flatMap((f) => f.records)
          .filter((r) => r.event === "policy.decision")
          .map((r) => (r.attributes as Record<string, unknown>).evaluator);

      await bash();
      await started(ctx);
      expect(
        ((await bash()) as { hookSpecificOutput: { permissionDecision: string } }).hookSpecificOutput
          .permissionDecision,
      ).toBe("deny");
      expect(evaluators()).toEqual(["in-process", "resident"]);
    },
  );

  // The resident evaluator is off on Windows (residentEnabled), TEMPA-115.
  it.skipIf(process.platform === "win32")(
    "keeps the session's repo, so a tool call runs no git, and follows a remote a tool changed",
    async () => {
      const ctx = context();
      ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
      const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
      const sessionId = payload("session-start", {}).session_id;
      await handleClaudeCodeHook(ctx, payload("session-start", { cwd: repo }));
      const cached = () => Object.values(sessionRepos(ctx, sessionId)).map((r) => r.repo);
      expect(cached()).toEqual(["github.com/devleaps/shop"]);

      execFileSync("git", ["-C", repo, "remote", "set-url", "origin", "git@github.com:Devleaps/tempa.git"]);
      await handleClaudeCodeHook(
        ctx,
        payload("pre-tool-use-bash", { cwd: repo, tool_input: { command: "ls" } }),
      );
      expect(cached()).toEqual(["github.com/devleaps/shop"]); // PreToolUse trusts the cache
      await handleClaudeCodeHook(ctx, payload("post-tool-use-bash", { cwd: repo }));
      expect(cached()).toEqual(["github.com/devleaps/tempa"]);

      await handleClaudeCodeHook(ctx, payload("session-end", { cwd: repo }));
      expect(sessionRepos(ctx, sessionId)).toEqual({});
    },
  );
});
