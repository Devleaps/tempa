// Hook latency (TEMPA-123c): the built CLI (dist/tempa.js) answering real PreToolUse hook processes, as Claude
// Code runs them, for the read-only fast path, a shell call decided in the hook's own process, and one decided by
// the resident evaluator. Prints wall clock (spawn to exit) and the decision time the hook reports
// (`latency_ms`), and holds the decision time to the E12 target: p95 under 30 ms with the resident evaluator.
// Off by default; `pnpm --filter @devleaps/tempa build` first, then TEMPA_BENCH=1 (the policy-parity CI job runs
// it on Node 20). With TEMPA_PARITY_WASM (or client/test/.parity/policy.wasm) it uses the real bundles.
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import type { PolicyWasm } from "../src/generated/index.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import { sha256Hex } from "../src/policy/modules.js";
import { socketPath } from "../src/policy/resident.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const CLI = fileURLToPath(new URL("../dist/tempa.js", import.meta.url));
const PARITY =
  process.env.TEMPA_PARITY_WASM ?? fileURLToPath(new URL("./.parity/policy.wasm", import.meta.url));
const FIXTURE = fileURLToPath(new URL("./fixtures/policy/fixture.wasm", import.meta.url));
const RUNS = Number(process.env.TEMPA_BENCH_RUNS ?? 40);
const COMMAND = "cd src && ls -la | grep foo && cat README.md > out.txt";
const WHY = { node: "devleaps", mode: "locked" as const, version: "3f2c1a9" };

function payload(name: string, overrides: Partial<HookPayload>): HookPayload {
  const raw = JSON.parse(
    readFileSync(new URL(`./fixtures/claude-code/${name}.json`, import.meta.url), "utf8"),
  ) as HookPayload;
  return { ...raw, ...overrides };
}

function percentile(values: number[], p: number): number {
  const sorted = [...values].sort((a, b) => a - b);
  return Number((sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * p))] ?? NaN).toFixed(1));
}

const stats = (values: number[]) => ({ p50: percentile(values, 0.5), p95: percentile(values, 0.95) });

describe.skipIf(!process.env.TEMPA_BENCH)("hook latency (TEMPA_BENCH)", () => {
  it(
    "decides shell calls with the resident evaluator in under 30 ms at p95",
    { timeout: 300_000 },
    async () => {
      expect(existsSync(CLI), "build the CLI first: pnpm --filter @devleaps/tempa build").toBe(true);
      const real = existsSync(PARITY);
      const bytes = new Uint8Array(readFileSync(real ? PARITY : FIXTURE));
      const wasm: PolicyWasm = {
        sha256: sha256Hex(bytes),
        size: bytes.length,
        abi: "1.3",
        opa: "1.22.0",
        entrypoints: [],
      };
      const bundles = real ? ["universal", "python_uv"] : ["fixture"];

      const ctx = testContext();
      ctx.tempaHome = join(mkdtempSync("/tmp/tempa-bench-"), ".tempa");
      ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
      const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
      const policies = {
        ...SIGNED_EXAMPLE.policies,
        bundles: bundles.map((name) => ({ name, why: WHY })),
        wasm,
      };
      // Valid for a week from now: the spawned hooks run on the real clock
      ctx.clock.now = Date.now();
      cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, { policies }) });
      cp.extra[`GET /v1/policy/wasm/${wasm.sha256}`] = () => ({ bytes });
      ctx.fetch = cp.fetch;
      seedLogin(ctx, cp);
      const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
      await handleClaudeCodeHook(ctx, payload("session-start", { cwd: repo }));

      const env = {
        PATH: process.env.PATH,
        HOME: ctx.home,
        TEMPA_HOME: ctx.tempaHome,
        TEMPA_SKIP_CLAUDE_VERSION: "1",
        TEMPA_SKIP_CLAUDE_AUTH_STATUS: "1",
        GIT_CONFIG_GLOBAL: "/dev/null",
        GIT_CONFIG_NOSYSTEM: "1",
      };
      const hook = (input: HookPayload, extra: Record<string, string> = {}): number => {
        const t = performance.now();
        const out = spawnSync(process.execPath, [CLI, "hook", "--harness", "claude-code"], {
          input: JSON.stringify(input),
          env: { ...env, ...extra },
          encoding: "utf8",
        });
        const ms = performance.now() - t;
        expect(out.status, out.stderr).toBe(0);
        return ms;
      };
      const decisionLatencies = (): number[] =>
        readSpool(ctx)
          .flatMap((f) => f.records)
          .filter((r) => r.event === "policy.decision")
          .map((r) => Number((r.attributes as Record<string, unknown>).latency_ms));
      const shell = payload("pre-tool-use-bash", { cwd: repo, tool_input: { command: COMMAND } });
      const read = payload("pre-tool-use-bash", {
        cwd: repo,
        tool_name: "Read",
        tool_input: { file_path: "x" },
      });

      const fastPath = Array.from({ length: RUNS }, () => hook(read));
      const before = decisionLatencies().length;
      const inProcess = Array.from({ length: RUNS }, () => hook(shell, { TEMPA_RESIDENT_EVALUATOR: "0" }));
      const inProcessDecision = decisionLatencies().slice(before);

      const server = spawn(process.execPath, [CLI, "policy", "serve"], { env, stdio: "ignore" });
      try {
        for (let i = 0; i < 100 && !existsSync(socketPath(ctx)); i++)
          await new Promise((r) => setTimeout(r, 50));
        hook(shell); // the evaluator loads the module and the grammar once
        const mark = decisionLatencies().length;
        const resident = Array.from({ length: RUNS }, () => hook(shell));
        const residentDecision = decisionLatencies().slice(mark);

        const report = {
          node: process.versions.node,
          platform: `${process.platform}/${process.arch}`,
          module: real ? "api/policy/bundles (universal, python_uv)" : "test fixture",
          command: COMMAND,
          runs: RUNS,
          wall_clock_ms: {
            fast_path_read_only: stats(fastPath),
            shell_in_process: stats(inProcess),
            shell_resident: stats(resident),
          },
          decision_ms: {
            shell_in_process: stats(inProcessDecision),
            shell_resident: stats(residentDecision),
          },
        };
        console.log(JSON.stringify(report, null, 2));
        expect(residentDecision).toHaveLength(RUNS);
        expect(report.decision_ms.shell_resident.p95).toBeLessThan(30);
      } finally {
        server.kill();
      }
    },
  );
});
