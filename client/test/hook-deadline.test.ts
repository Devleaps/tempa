// One hook-wide deadline that fails closed (#592): every harness gets a deny before its own timeout would let the
// tool call run, and the decide budget, git and a duplicate run's wait all end inside it.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { PRE_TOOL_USE_TIMEOUT_SEC } from "../src/cloud-agent/bundle.js";
import type { HarnessId, HookOutput } from "../src/harness/adapter.js";
import {
  ANTIGRAVITY_EVENTS,
  antigravityEventKey,
  parseAntigravityPayload,
} from "../src/harness/antigravity.js";
import { codexEventKey, parseCodexPayload } from "../src/harness/codex.js";
import { COPILOT_EVENTS } from "../src/harness/copilot.js";
import { GEMINI_EVENTS, geminiEventKey, parseGeminiPayload } from "../src/harness/gemini.js";
import {
  DEADLINE_SHARE,
  HOOK_TIMEOUTS_MS,
  HookDeadlineError,
  byDeadline,
  hookDeadline,
} from "../src/hook/deadline.js";
import {
  AFTER_DECIDE_MS,
  DEFAULT_DECIDE_TIMEOUT_MS,
  PYPI_DECIDE_TIMEOUT_MS,
  decideTimeoutMs,
  pypiDecideTimeoutMs,
} from "../src/hook/handler.js";
import { claimEvent } from "../src/hook/state.js";
import { repoContext, syncProfile } from "../src/sync.js";
import type { TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

type Manifest = { hooks: Record<string, unknown> };

function manifest(path: string): Manifest {
  return JSON.parse(
    readFileSync(new URL(`../../plugins/overlays/${path}`, import.meta.url), "utf8"),
  ) as Manifest;
}

/** Every `timeout` (or Copilot's `timeoutSec`) under one event's hooks, the shortest, in ms. */
function shortest(entries: unknown, unit: number): number | undefined {
  const found: number[] = [];
  const walk = (value: unknown): void => {
    if (Array.isArray(value)) value.forEach(walk);
    else if (value && typeof value === "object")
      for (const [k, v] of Object.entries(value))
        if ((k === "timeout" || k === "timeoutSec") && typeof v === "number") found.push(v * unit);
        else walk(v);
  };
  walk(entries);
  return found.length ? Math.min(...found) : undefined;
}

/** A manifest's timeouts by Tempa's event names, through the harness's own event map. */
function timeouts(m: Manifest, unit: number, names: Record<string, string> = {}): Record<string, number> {
  const out: Record<string, number> = {};
  for (const [event, entries] of Object.entries(m.hooks)) {
    const ms = shortest(entries, unit);
    const name = names[event] ?? event;
    if (ms !== undefined) out[name] = Math.min(out[name] ?? Infinity, ms);
  }
  return out;
}

describe("the hook's deadline", () => {
  it("knows each harness's manifest timeouts, so it cannot drift from them", () => {
    expect(HOOK_TIMEOUTS_MS["claude-code"]).toEqual(timeouts(manifest("claude-code/hooks/hooks.json"), 1000));
    expect(HOOK_TIMEOUTS_MS.codex).toEqual(timeouts(manifest("codex/hooks/hooks.json"), 1000));
    expect(HOOK_TIMEOUTS_MS["gemini-cli"]).toEqual(
      timeouts(manifest("gemini-cli/hooks/hooks.json"), 1, GEMINI_EVENTS),
    );
    expect(HOOK_TIMEOUTS_MS.copilot).toEqual(
      timeouts(manifest("copilot/com.github.copilot/hooks/hooks.json"), 1000, COPILOT_EVENTS),
    );
    expect(HOOK_TIMEOUTS_MS.copilot.PreToolUse).toBe(PRE_TOOL_USE_TIMEOUT_SEC * 1000);
    // A later model call of a turn (invocation 1 and up) is its own event: the same hook line, not a gate.
    // Antigravity's hooks file holds named groups: the plugin's is `tempa`.
    const group = (manifest("antigravity/hooks.json") as unknown as { tempa: Manifest["hooks"] }).tempa;
    const antigravity = timeouts({ hooks: group }, 1000, ANTIGRAVITY_EVENTS);
    expect(HOOK_TIMEOUTS_MS.antigravity).toEqual({
      ...antigravity,
      "Antigravity:PreInvocation": antigravity.UserPromptSubmit,
    });
  });

  it("is 70% of the event's timeout, and only tool calls and prompts are gates", () => {
    expect(DEADLINE_SHARE).toBe(0.7);
    expect(hookDeadline("claude-code", "PreToolUse")).toEqual({ ms: 7000, gate: true });
    expect(hookDeadline("codex", "PreToolUse")).toEqual({ ms: 7000, gate: true });
    expect(hookDeadline("gemini-cli", "UserPromptSubmit")).toEqual({ ms: 3500, gate: true });
    expect(hookDeadline("codex", "SessionStart")).toEqual({ ms: 10_500, gate: false });
    expect(hookDeadline("antigravity", "Antigravity:PreInvocation")).toEqual({ ms: 3500, gate: false });
    expect(hookDeadline("claude-code", "SessionEnd")).toBeUndefined();
  });

  it("stops waiting for an answer that does not come", async () => {
    const t = Date.now();
    const never = () => new Promise<HookOutput>(() => undefined);
    const err = await byDeadline(never, t + 50, { ms: 50, gate: true }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(HookDeadlineError);
    expect((err as HookDeadlineError).gate).toBe(true);
    expect(Date.now() - t).toBeLessThan(1000);
  });

  it("refuses a gate whose deadline has passed without starting it", async () => {
    let started = false;
    const work = () => {
      started = true;
      return Promise.resolve(undefined);
    };
    await expect(byDeadline(work, Date.now() - 1, { ms: 3500, gate: true })).rejects.toThrow(
      HookDeadlineError,
    );
    expect(started).toBe(false);
  });

  it("gives a fast answer as it is", async () => {
    const answer = { decision: "deny" };
    expect(await byDeadline(() => Promise.resolve(answer), Date.now() + 1000, { ms: 1000, gate: true })).toBe(
      answer,
    );
  });
});

/**
 * A Claude Code shell call 900 ms before its deadline, with a synced profile and a /v1/decide that hangs until the
 * hook gives up on it. `decide.asked` says whether the call reached /v1/decide (not answered on the laptop).
 */
async function nearDeadline(
  offlineDefault: "ask" | "deny",
): Promise<{ ctx: TestContext; decide: { asked: boolean } }> {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({
    json: makeProfile(ctx.clock.now, {
      offline: { allow_tools: ["Read"], default_decision: offlineDefault },
    }),
  });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  await syncProfile(ctx, repoContext(repo));
  ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "60000";
  const online = ctx.fetch;
  const decide = { asked: false };
  ctx.fetch = (input, init) => {
    if (!input.includes("/v1/decide")) return online(input, init);
    decide.asked = true;
    return new Promise((_, reject) =>
      init?.signal?.addEventListener("abort", () => reject(init.signal?.reason)),
    );
  };
  const payload = JSON.parse(
    readFileSync(new URL("./fixtures/claude-code/pre-tool-use-bash.json", import.meta.url), "utf8"),
  ) as Record<string, unknown>;
  ctx.readStdin = async () => JSON.stringify({ ...payload, cwd: repo, tool_input: { command: "make test" } });
  // 900 ms left of Claude Code's 3.5 s.
  ctx.startedAt = Date.now() - 2600;
  return { ctx, decide };
}

describe("the decide budget inside the deadline", () => {
  it("is cut to end before the deadline, however long it is set", () => {
    const ctx = testContext();
    ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "60000";
    expect(decideTimeoutMs(ctx)).toBe(60_000);
    const budget = decideTimeoutMs({ ...ctx, deadlineAt: Date.now() + 1000 });
    expect(budget).toBeLessThanOrEqual(1000 - AFTER_DECIDE_MS);
    expect(budget).toBeGreaterThan(0);
    expect(decideTimeoutMs({ ...ctx, deadlineAt: Date.now() - 5000 })).toBe(1);
  });

  it("is at least 3 s for a decision the server checks on PyPI, and still ends before the deadline", () => {
    const ctx = testContext();
    expect(pypiDecideTimeoutMs(ctx)).toBe(PYPI_DECIDE_TIMEOUT_MS);
    expect(PYPI_DECIDE_TIMEOUT_MS).toBeGreaterThanOrEqual(DEFAULT_DECIDE_TIMEOUT_MS);
    // A longer configured budget wins; a shorter one does not shorten the PyPI wait
    ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "8000";
    expect(pypiDecideTimeoutMs(ctx)).toBe(8000);
    ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "500";
    expect(pypiDecideTimeoutMs(ctx)).toBe(PYPI_DECIDE_TIMEOUT_MS);
    const budget = pypiDecideTimeoutMs({ ...ctx, deadlineAt: Date.now() + 1000 });
    expect(budget).toBeLessThanOrEqual(1000 - AFTER_DECIDE_MS);
  });

  it("denies before the deadline when the tenant fails closed (TEMPA-294)", async () => {
    const { ctx, decide } = await nearDeadline("deny");
    // Exit 0 with the tenant's deny is the hook's own answer, not the deadline's (that one exits 2, "fail closed").
    // No wall-clock bound: a shared runner's jitter is not the hook's (#792).
    expect(await run(["hook", "--harness", "claude-code"], ctx)).toBe(0);
    expect(decide.asked).toBe(true);
    expect(ctx.err.join("\n")).not.toContain("fail closed");
    const out = JSON.parse(ctx.out[0] ?? "{}") as {
      hookSpecificOutput?: { permissionDecision?: string; permissionDecisionReason?: string };
    };
    expect(out.hookSpecificOutput?.permissionDecision).toBe("deny");
    expect(out.hookSpecificOutput?.permissionDecisionReason).toContain("fail mode closed");
  });

  it("leaves the offline rules time to answer when /v1/decide hangs", async () => {
    const { ctx, decide } = await nearDeadline("ask");
    // The offline "ask" only wins the race against the deadline when the decide budget was cut short in time;
    // without the cut the hanging /v1/decide runs into the deadline and the call is denied (exit 2).
    expect(await run(["hook", "--harness", "claude-code"], ctx)).toBe(0);
    expect(decide.asked).toBe(true);
    expect(ctx.err.join("\n")).not.toContain("fail closed");
    expect(JSON.parse(ctx.out[0] ?? "{}")).toMatchObject({
      hookSpecificOutput: { permissionDecision: "ask" },
    });
  });
});

function raw(dir: string, name: string, extra: Record<string, unknown> = {}): string {
  const json = JSON.parse(
    readFileSync(new URL(`./fixtures/${dir}/${name}.json`, import.meta.url), "utf8"),
  ) as Record<string, unknown>;
  return JSON.stringify({ ...json, ...extra });
}

interface Case {
  harness: HarnessId;
  args: string[];
  stdin: (cwd: string) => string;
}

const PRE_TOOL_USE: Case[] = [
  { harness: "claude-code", args: [], stdin: (cwd) => raw("claude-code", "pre-tool-use-bash", { cwd }) },
  { harness: "codex", args: [], stdin: (cwd) => raw("codex", "pre-tool-use-bash", { cwd }) },
  { harness: "gemini-cli", args: [], stdin: (cwd) => raw("gemini-cli", "before-tool-shell", { cwd }) },
  {
    harness: "copilot",
    args: ["--event", "preToolUse"],
    stdin: (cwd) => raw("copilot", "pre-tool-use-bash", { cwd }),
  },
  {
    harness: "antigravity",
    args: ["--event", "PreToolUse"],
    stdin: (cwd) => raw("antigravity", "pre-tool-use-run-command", { workspacePaths: [cwd] }),
  },
];

/** What the harness reads as a block: exit 2, or Antigravity's JSON deny with exit 0. */
function expectBlocked(harness: HarnessId, code: number, ctx: TestContext): void {
  if (harness === "antigravity") {
    expect(code).toBe(0);
    expect(JSON.parse(ctx.out[0] ?? "{}")).toMatchObject({ decision: "deny" });
  } else {
    expect(code).toBe(2);
    expect(ctx.out).toEqual([]);
  }
  expect(ctx.err.join("\n")).toContain("fail closed");
}

describe("a tool call still undecided at the deadline", () => {
  it.each(PRE_TOOL_USE)("is blocked on $harness", async ({ harness, args, stdin }) => {
    const ctx = testContext();
    const decided: string[] = [];
    ctx.fetch = (input) => {
      decided.push(input);
      return new Promise(() => undefined);
    };
    ctx.readStdin = async () => stdin(tempDir());
    ctx.startedAt = Date.now() - 60_000;
    expectBlocked(harness, await run(["hook", "--harness", harness, ...args], ctx), ctx);
    expect(decided).toEqual([]);
  });

  it("leaves an event that cannot stop anything without an answer, exit 0", async () => {
    const ctx = testContext();
    ctx.fetch = () => new Promise(() => undefined);
    ctx.readStdin = async () => raw("claude-code", "stop", { cwd: tempDir() });
    ctx.startedAt = Date.now() - 60_000;
    expect(await run(["hook", "--harness", "claude-code"], ctx)).toBe(0);
    expect(ctx.out).toEqual([]);
  });

  const waiting: (Case & { key: (stdin: string) => string | undefined })[] = [
    { ...(PRE_TOOL_USE[1] as Case), key: (s) => codexEventKey(parseCodexPayload(s)) },
    { ...(PRE_TOOL_USE[2] as Case), key: (s) => geminiEventKey(parseGeminiPayload(s)) },
    {
      ...(PRE_TOOL_USE[4] as Case),
      key: (s) => antigravityEventKey(parseAntigravityPayload(s, { event: "PreToolUse" })),
    },
  ];

  it.each(waiting)(
    "is blocked on $harness when the run that claimed it never answers",
    async ({ harness, args, stdin, key }) => {
      const ctx = testContext();
      const input = stdin(tempDir());
      ctx.readStdin = async () => input;
      // Another Tempa hook claimed this event and hangs.
      expect(claimEvent(ctx, key(input) as string)).toBe(true);
      const deadline = hookDeadline(harness, "PreToolUse")?.ms ?? 0;
      ctx.startedAt = Date.now() - deadline + 200;
      const t = Date.now();
      expectBlocked(harness, await run(["hook", "--harness", harness, ...args], ctx), ctx);
      expect(Date.now() - t).toBeLessThan(1500);
    },
  );
});
