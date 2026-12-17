// No double firing on a machine with Claude Code and GitHub Copilot (TEMPA-161). Copilot runs every hook it finds,
// its plugin's and those in the repo's `.claude/settings*.json`, and reads `.claude/skills`. Tempa answers each
// event once, as Copilot, and renders no skill twice.
import { existsSync, readFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { Decision } from "../src/generated/index.js";
import {
  DUPLICATE_WINDOW_MS,
  eventKey,
  isCopilotPayload,
  parseCopilotPayload,
  reshape,
} from "../src/harness/copilot.js";
import { claudeCodeAdapter, copilotAdapter } from "../src/harness/registry.js";
import { gitInfo } from "../src/git.js";
import { applyRender } from "../src/render/apply.js";
import { claudeCodeRenderer } from "../src/render/claude-code.js";
import { copilotRenderer } from "../src/render/copilot.js";
import { renderProfile, renderSession } from "../src/render/index.js";
import { repoContext } from "../src/sync.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

function fixture(dir: "claude-code" | "copilot", name: string): Record<string, unknown> {
  return JSON.parse(
    readFileSync(new URL(`./fixtures/${dir}/${name}.json`, import.meta.url), "utf8"),
  ) as Record<string, unknown>;
}

const deny: Decision = {
  decision: "deny",
  reason: "force pushes are blocked",
  guidance: null,
  policy_ids: ["universal/git"],
  bundle_version: "v1",
};

function setup(): { ctx: TestContext; repo: string; decisions: FakeRequest[] } {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_HARNESS_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const decisions: FakeRequest[] = [];
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/decide"] = (req) => {
    decisions.push(req);
    return { json: deny };
  };
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  return { ctx, repo, decisions };
}

/**
 * One shell call event as the plugin's hook gets it (camelCase, epoch milliseconds) and as a `.claude/settings.json`
 * hook does (snake_case, ISO time): the same time in both.
 */
function shellCall(repo: string, command: string, at = Date.parse("2026-11-01T12:00:00Z")) {
  const camel = { ...fixture("copilot", "pre-tool-use-bash"), cwd: repo, timestamp: at };
  return {
    camel: parseCopilotPayload(JSON.stringify({ ...camel, toolArgs: JSON.stringify({ command }) }), {
      event: "preToolUse",
    }),
    claudeShape: {
      ...fixture("copilot", "vscode-pre-tool-use-bash"),
      cwd: repo,
      timestamp: new Date(at).toISOString(),
      tool_input: { command },
    },
  };
}

async function viaClaudeHook(ctx: TestContext, payload: Record<string, unknown>): Promise<unknown> {
  return claudeCodeAdapter.handle(ctx, claudeCodeAdapter.parsePayload(JSON.stringify(payload)));
}

describe("telling Copilot's run of a Claude Code hook from Claude Code's", () => {
  it("reads Copilot's PascalCase payload (a timestamp, no transcript_path) as Copilot", () => {
    for (const name of ["vscode-pre-tool-use-bash", "vscode-session-start", "vscode-stop"])
      expect(isCopilotPayload(fixture("copilot", name))).toBe(true);
    for (const name of ["pre-tool-use-bash", "session-start", "stop"])
      expect(isCopilotPayload(fixture("claude-code", name))).toBe(false);
    // Should Claude Code ever add a timestamp, its transcript_path still says it is Claude Code.
    expect(isCopilotPayload({ ...fixture("claude-code", "stop"), timestamp: "2026-11-01T12:00:00Z" })).toBe(
      false,
    );
  });

  it("answers a Copilot run of `tempa hook --harness claude-code` as Copilot and renders Copilot's layout", async () => {
    const { ctx, repo } = setup();
    ctx.readStdin = async () => JSON.stringify({ ...fixture("copilot", "vscode-session-start"), cwd: repo });
    expect(await run(["hook", "--harness", "claude-code"], ctx)).toBe(0);
    const out = JSON.parse(ctx.out[0] ?? "{}") as Record<string, unknown>;
    expect(out.additionalContext).toEqual(expect.stringContaining(".github/instructions"));
    expect(out.hookSpecificOutput).toMatchObject({ hookEventName: "SessionStart" });
    expect(existsSync(join(repo, ".github/instructions/tempa-python-fastapi.instructions.md"))).toBe(true);
    expect(existsSync(join(repo, ".claude"))).toBe(false);
  });

  it("still answers Claude Code as Claude Code", async () => {
    const { ctx, repo } = setup();
    const out = (await viaClaudeHook(ctx, {
      ...fixture("claude-code", "session-start"),
      cwd: repo,
    })) as Record<string, unknown>;
    expect(out).toMatchObject({ hookSpecificOutput: { hookEventName: "SessionStart" } });
    expect(out).not.toHaveProperty("additionalContext");
    expect(existsSync(join(repo, ".claude/rules/tempa-python-fastapi.md"))).toBe(true);
  });
});

describe("one answer per event", () => {
  it("decides once when the plugin's hook and a .claude hook both run for the same tool call", async () => {
    const { ctx, repo, decisions } = setup();
    const call = shellCall(repo, "git push --force");
    const first = await copilotAdapter.handle(ctx, call.camel);
    const second = await viaClaudeHook(ctx, call.claudeShape);
    expect(decisions).toHaveLength(1);
    expect(first).toMatchObject({ permissionDecision: "deny" });
    expect(first).not.toHaveProperty("hookSpecificOutput");
    // The repeat is in the shape its run reads.
    expect(second).toMatchObject({
      permissionDecision: "deny",
      hookSpecificOutput: { hookEventName: "PreToolUse", permissionDecision: "deny" },
    });
  });

  it("works the other way round, and keys on the call, not the payload's tool name", async () => {
    const { ctx, repo, decisions } = setup();
    const call = shellCall(repo, "git push --force");
    expect(eventKey(call.camel)).toBe(eventKey(parseCopilotPayload(JSON.stringify(call.claudeShape))));
    await viaClaudeHook(ctx, call.claudeShape);
    const second = await copilotAdapter.handle(ctx, call.camel);
    expect(decisions).toHaveLength(1);
    expect(second).toEqual({
      permissionDecision: "deny",
      permissionDecisionReason:
        "Tempa (universal/git): force pushes are blocked\nQuestions? Ask your Tempa admins.",
    });
  });

  it("decides a tool call made twice twice: each has its own time", async () => {
    const { ctx, repo, decisions } = setup();
    const at = Date.parse("2026-11-01T12:00:00Z");
    await copilotAdapter.handle(ctx, shellCall(repo, "git push --force", at).camel);
    await copilotAdapter.handle(ctx, shellCall(repo, "git push --force", at + 1500).camel);
    expect(decisions).toHaveLength(2);
  });

  it("decides every run when the payload has no timestamp: nothing is skipped on a guess", async () => {
    const { ctx, repo, decisions } = setup();
    await viaClaudeHook(ctx, { ...shellCall(repo, "git push --force").claudeShape, timestamp: undefined });
    const camel = { ...fixture("copilot", "pre-tool-use-bash"), cwd: repo, timestamp: undefined };
    await copilotAdapter.handle(ctx, parseCopilotPayload(JSON.stringify(camel), { event: "preToolUse" }));
    expect(decisions).toHaveLength(2);
  });

  it("decides again for another call, or for the same call once the window has passed", async () => {
    const { ctx, repo, decisions } = setup();
    await copilotAdapter.handle(ctx, shellCall(repo, "git push --force").camel);
    await copilotAdapter.handle(ctx, shellCall(repo, "make deploy").camel);
    expect(decisions).toHaveLength(2);
    ctx.clock.now += DUPLICATE_WINDOW_MS + 1;
    await copilotAdapter.handle(ctx, shellCall(repo, "make deploy").camel);
    expect(decisions).toHaveLength(3);
  });

  it("starts a session once: the second run gets the first one's context", async () => {
    const { ctx, repo } = setup();
    const at = Date.parse("2026-11-01T11:59:50Z");
    const claudeShape = {
      ...fixture("copilot", "vscode-session-start"),
      cwd: repo,
      timestamp: new Date(at).toISOString(),
    };
    const camel = parseCopilotPayload(
      JSON.stringify({ ...fixture("copilot", "session-start"), cwd: repo, timestamp: at }),
      { event: "sessionStart" },
    );
    const first = (await viaClaudeHook(ctx, claudeShape)) as { additionalContext: string };
    // Rendering again would report the files as unchanged; the repeat does not render at all.
    rmSync(join(repo, ".github"), { recursive: true });
    const second = (await copilotAdapter.handle(ctx, camel)) as { additionalContext: string };
    expect(second).toEqual({ additionalContext: first.additionalContext });
    expect(existsSync(join(repo, ".github"))).toBe(false);
  });

  it("reshapes an answer between the two formats", () => {
    const camel = { permissionDecision: "allow", permissionDecisionReason: "ok" };
    expect(reshape(camel, "camel", "vscode", "PreToolUse")).toEqual({
      ...camel,
      hookSpecificOutput: { hookEventName: "PreToolUse", ...camel },
    });
    expect(
      reshape({ ...camel, hookSpecificOutput: {}, systemMessage: "x" }, "vscode", "camel", "PreToolUse"),
    ).toEqual(camel);
    expect(reshape(undefined, "camel", "vscode", "Stop")).toBeUndefined();
  });
});

describe("no asset twice in the repo", () => {
  it("leaves out a skill Claude Code rendered here, since the Copilot CLI reads .claude/skills", () => {
    const { ctx, repo } = setup();
    const git = gitInfo(repo);
    if (!git) throw new Error("not a repo");
    applyRender(git, claudeCodeRenderer.plan(SIGNED_EXAMPLE));
    const report = renderProfile(
      repoContext(repo),
      SIGNED_EXAMPLE,
      ctx.now,
      copilotRenderer,
      renderSession(ctx, "copilot"),
    );
    expect(report?.conflicts).toEqual([]);
    expect(existsSync(join(repo, ".claude/skills/tempa-tdd-workflow/SKILL.md"))).toBe(true);
    expect(existsSync(join(repo, ".github/skills/tempa-tdd-workflow"))).toBe(false);
    // Standards stay: the Copilot CLI does not read .claude/rules.
    expect(existsSync(join(repo, ".github/instructions/tempa-python-fastapi.instructions.md"))).toBe(true);
    const plan = copilotRenderer.plan(SIGNED_EXAMPLE, {
      claudeCodeFiles: [".claude/skills/tempa-tdd-workflow/SKILL.md"],
    });
    expect(plan.skipped).toContainEqual({
      asset: "tdd-workflow",
      reason: "Copilot reads Claude Code's .claude/skills/tempa-tdd-workflow/SKILL.md",
    });
  });

  it("renders the skill again once Claude Code's render is gone", () => {
    const { ctx, repo } = setup();
    renderProfile(repoContext(repo), SIGNED_EXAMPLE, ctx.now, copilotRenderer, renderSession(ctx, "copilot"));
    expect(existsSync(join(repo, ".github/skills/tempa-tdd-workflow/SKILL.md"))).toBe(true);
  });
});
