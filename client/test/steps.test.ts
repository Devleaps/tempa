import { execFileSync } from "node:child_process";
import { join } from "node:path";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { describe, expect, it } from "vitest";

import type { Profile } from "../src/generated/index.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { run } from "../src/cli.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import { McpProxy } from "../src/mcp/proxy.js";
import { repoContext, syncProfile } from "../src/sync.js";
import { inferStep, knownStep, parseStep } from "../src/work/steps.js";
import { nextStep } from "../src/work/track.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

// The same rules as the server's default step model (tempa_config.model.DEFAULT_STEPS), shortened.
const STEPS: NonNullable<Profile["steps"]> = {
  steps: [
    { id: "refine", label: "Refine", sub_steps: [{ id: "plan", label: "Plan" }] },
    {
      id: "develop",
      label: "Develop",
      sub_steps: ["build", "test", "security", "docs"].map((id) => ({ id, label: id })),
    },
    { id: "review", label: "Review", sub_steps: [{ id: "pr-open", label: "PR open" }] },
    { id: "deliver", label: "Deliver", sub_steps: [{ id: "merged", label: "Merged" }] },
  ],
  rules: [
    { step: "deliver.merged", tool: "Bash", command: "\\bgh pr merge\\b" },
    { step: "review.pr-open", tool: "Bash", command: "\\bgh pr create\\b" },
    { step: "develop.security", tool: "Bash", command: "\\b(semgrep|gitleaks|pnpm audit)\\b" },
    { step: "develop.test", tool: "Bash", command: "\\b(pytest|vitest|(npm|pnpm) (run )?test)\\b" },
    { step: "develop.docs", tool: "Edit|Write|MultiEdit", path: "(^|/)docs/|\\.mdx?$" },
    { step: "develop.test", tool: "Edit|Write|MultiEdit", path: "(^|/)tests?/|\\.test\\.[jt]sx?$" },
    { step: "develop.build", tool: "Edit|Write|MultiEdit|NotebookEdit" },
  ],
};
const PROFILE = { steps: STEPS } as Profile;

describe("step inference", () => {
  it("maps commands and edits to sub-steps, first rule wins", () => {
    expect(inferStep(PROFILE, "Bash", { command: "cd api && uv run pytest -q" })).toEqual({
      step: "develop",
      sub_step: "test",
    });
    expect(inferStep(PROFILE, "Bash", { command: "gh pr create --fill" })).toEqual({
      step: "review",
      sub_step: "pr-open",
    });
    expect(inferStep(PROFILE, "Bash", { command: "gh pr merge 82 --squash" })?.step).toBe("deliver");
    expect(inferStep(PROFILE, "Bash", { command: "pnpm audit" })?.sub_step).toBe("security");
    expect(inferStep(PROFILE, "Bash", { command: "ls -la" })).toBeUndefined();
  });

  it("matches edited paths relative to the repo", () => {
    const root = "/work/bridge";
    expect(inferStep(PROFILE, "Edit", { file_path: "/work/bridge/docs/ops.md" }, root)?.sub_step).toBe(
      "docs",
    );
    expect(inferStep(PROFILE, "Write", { file_path: "/work/bridge/web/a.test.ts" }, root)?.sub_step).toBe(
      "test",
    );
    expect(inferStep(PROFILE, "Edit", { file_path: "/work/bridge/web/a.ts" }, root)?.sub_step).toBe("build");
    expect(inferStep(PROFILE, "Read", { file_path: "/work/bridge/web/a.ts" }, root)).toBeUndefined();
  });

  it("does nothing without a step model", () => {
    expect(inferStep(undefined, "Bash", { command: "pytest" })).toBeUndefined();
    expect(inferStep({} as Profile, "Edit", { file_path: "a.ts" })).toBeUndefined();
  });

  it("knows the profile's steps", () => {
    expect(knownStep(PROFILE, parseStep("develop.test"))).toBe(true);
    expect(knownStep(PROFILE, parseStep("develop"))).toBe(true);
    expect(knownStep(PROFILE, parseStep("develop.lint"))).toBe(false);
    expect(knownStep(PROFILE, parseStep("ship"))).toBe(false);
  });

  it("a reported step wins when it is newer; an inferred one only when it differs", () => {
    const now = "2026-10-18T10:00:00.000Z";
    const current = {
      step: "develop",
      sub_step: "build",
      source: "inferred" as const,
      at: "2026-10-18T09:00:00.000Z",
    };
    expect(nextStep(current, { inferred: { step: "develop", sub_step: "build" }, now })).toBeUndefined();
    expect(nextStep(current, { inferred: { step: "develop", sub_step: "test" }, now })).toMatchObject({
      sub_step: "test",
      source: "inferred",
    });
    const reported = { step: "refine", sub_step: "plan", at: "2026-10-18T09:30:00.000Z" };
    expect(
      nextStep(current, { reported, inferred: { step: "develop", sub_step: "test" }, now }),
    ).toMatchObject({
      step: "refine",
      source: "skill",
    });
    expect(nextStep({ ...current, at: now }, { reported, now })).toBeUndefined();
  });
});

// --- through the hook and the MCP tool ---------------------------------------------------------------------

const SESSION = "0b4f8c3e-2a17-4d51-8e2c-7d1a9f0c3b22";

async function setup() {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, { steps: STEPS }) });
  cp.extra["POST /v1/decide"] = () => ({
    json: { decision: "allow", reason: null, guidance: null, policy_ids: [], bundle_version: "v1" },
  });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  execFileSync("git", ["-C", repo, "commit", "-q", "--allow-empty", "-m", "init"], { stdio: "pipe" });
  await syncProfile(ctx, repoContext(repo));
  return { ctx, repo };
}

function post(repo: string, tool_name: string, tool_input: Record<string, unknown>): HookPayload {
  return {
    session_id: SESSION,
    transcript_path: "/tmp/t.jsonl",
    cwd: repo,
    hook_event_name: "PostToolUse",
    tool_name,
    tool_input,
  } as HookPayload;
}

/** The step events' attributes, without the harness every hook adds (TEMPA-136, checked once below). */
function stepEvents(ctx: ReturnType<typeof testContext>) {
  return readSpool(ctx)
    .flatMap((f) => f.records)
    .filter((r) => r.event === "work.step")
    .map((r) =>
      Object.fromEntries(
        Object.entries(r.attributes as Record<string, unknown>).filter(([k]) => k !== "harness"),
      ),
    );
}

function stepHarnesses(ctx: ReturnType<typeof testContext>) {
  return readSpool(ctx)
    .flatMap((f) => f.records)
    .filter((r) => r.event === "work.step")
    .map((r) => (r.attributes as Record<string, unknown>).harness);
}

describe("step tracking", () => {
  it("infers steps from tool calls and reports each change once", async () => {
    const { ctx, repo } = await setup();
    await handleClaudeCodeHook(ctx, post(repo, "Edit", { file_path: join(repo, "src/app.ts") }));
    await handleClaudeCodeHook(ctx, post(repo, "Edit", { file_path: join(repo, "src/other.ts") }));
    await handleClaudeCodeHook(ctx, post(repo, "Bash", { command: "pnpm test" }));
    await handleClaudeCodeHook(ctx, post(repo, "Bash", { command: "gh pr create --fill" }));
    expect(stepEvents(ctx)).toEqual([
      { step: "develop", sub_step: "build", source: "inferred" },
      { step: "develop", sub_step: "test", source: "inferred", previous_step: "develop.build" },
      { step: "review", sub_step: "pr-open", source: "inferred", previous_step: "develop.test" },
    ]);
    expect(stepHarnesses(ctx)).toEqual(["claude-code", "claude-code", "claude-code"]);
  });

  it("tempa work step reports a step like the tool; sessions take it at their next hook", async () => {
    const { ctx, repo } = await setup();
    expect(await run(["work", "step", "develop.lint", "--repo", repo], ctx)).toBe(2);
    expect(ctx.err.join("\n")).toContain("'develop.lint' is not a step. Steps: refine.plan, develop.build");
    ctx.clock.now += 1000;
    expect(await run(["work", "step", "review.pr-open", "--repo", repo], ctx)).toBe(0);
    expect(ctx.out.join("\n")).toContain("Step review.pr-open");
    await handleClaudeCodeHook(ctx, post(repo, "Bash", { command: "git status" }));
    expect(stepEvents(ctx)).toEqual([{ step: "review", sub_step: "pr-open", source: "skill" }]);
  });

  it("the work_step tool reports a step; the session takes it at the tool's own PostToolUse", async () => {
    const { ctx, repo } = await setup();
    const profile = makeProfile(ctx.clock.now, { steps: STEPS });
    const proxy = new McpProxy(ctx, {
      profile,
      repo: null,
      workRepo: repoContext(repo),
      log: () => undefined,
    });
    const [a, b] = InMemoryTransport.createLinkedPair();
    await proxy.server.connect(b);
    const client = new Client({ name: "t", version: "1" });
    await client.connect(a);
    try {
      const tool = (await client.listTools()).tools.find((t) => t.name === "work_step");
      expect(tool?.description).toContain("refine.plan, develop.build, develop.test");
      const bad = await client.callTool({ name: "work_step", arguments: { step: "develop.lint" } });
      expect(bad.isError).toBe(true);
      ctx.clock.now += 1000;
      const ok = await client.callTool({ name: "work_step", arguments: { step: "refine.plan" } });
      expect(ok.content).toEqual([{ type: "text", text: "Tempa: step refine.plan" }]);
    } finally {
      await client.close();
      await proxy.close();
    }
    await handleClaudeCodeHook(ctx, post(repo, "mcp__tempa__work_step", { step: "refine.plan" }));
    expect(stepEvents(ctx)).toEqual([{ step: "refine", sub_step: "plan", source: "skill" }]);
  });
});
