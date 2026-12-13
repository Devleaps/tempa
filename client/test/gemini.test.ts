import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { Decision, Profile } from "../src/generated/index.js";
import type { HookOutput } from "../src/harness/adapter.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import {
  geminiDialect,
  geminiEventKey,
  geminiHookCanAsk,
  geminiPreToolUse,
  geminiRespond,
  parseGeminiPayload,
} from "../src/harness/gemini.js";
import { geminiAdapter } from "../src/harness/registry.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import { repoContext, syncProfile } from "../src/sync.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

// Fixtures written from the Gemini CLI's hook input types (github.com/google-gemini/gemini-cli,
// packages/core/src/hooks/types.ts, read 2026-11-04), not recorded from a real Gemini CLI: TEMPA-158 records them.
// Not pinned down by the source:
const UNVERIFIED = {
  "session-start": "transcript_path's location",
  "after-tool-shell": "tool_response.llmContent's text for run_shell_command",
  "before-tool-mcp": "mcp_context for an extension's stdio server (command, args, cwd)",
};

const FIXTURES = [
  "session-start",
  "before-agent",
  "before-tool-shell",
  "before-tool-read-file",
  "before-tool-mcp",
  "after-tool-shell",
  "after-agent",
  "session-end",
] as const;

function fixture(name: string, overrides: Record<string, unknown> = {}): HookPayload {
  const text = readFileSync(new URL(`./fixtures/gemini-cli/${name}.json`, import.meta.url), "utf8");
  return parseGeminiPayload(JSON.stringify({ ...(JSON.parse(text) as object), ...overrides }));
}

const allow: Decision = {
  decision: "allow",
  reason: null,
  guidance: null,
  policy_ids: [],
  bundle_version: "v1",
};
const forcePush: Decision = {
  decision: "deny",
  reason: "force pushes are blocked",
  guidance: "Open a PR instead.",
  policy_ids: ["universal/git"],
  bundle_version: "v1",
};

interface Setup {
  ctx: TestContext;
  repo: string;
  decisions: FakeRequest[];
}

function setup(options: { decision?: Decision; profile?: Partial<Profile> } = {}): Setup {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_HARNESS_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const decisions: FakeRequest[] = [];
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, options.profile) });
  cp.extra["POST /v1/decide"] = (req) => {
    decisions.push(req);
    return { json: options.decision ?? allow };
  };
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  return { ctx, repo, decisions };
}

type Out = { decision?: string; reason?: string; systemMessage?: string; hookSpecificOutput?: Specific };
type Specific = { hookEventName?: string; additionalContext?: string };
const out = (o: HookOutput): Out => (o ?? {}) as Out;

describe("Gemini CLI payloads", () => {
  const ctx = { harnessVersion: "0.66.0", repo: "github.com/devleaps/shop", now: Date.now() };

  it.each(FIXTURES)("maps %s to a Tempa event for gemini-cli", (name) => {
    const event = geminiAdapter.toEvent(fixture(name), ctx);
    expect(event).toMatchObject({
      harness: "gemini-cli",
      harness_version: "0.66.0",
      cwd: "/home/dev/project",
    });
  });

  it("maps Gemini's event names onto Tempa's events", () => {
    const types = FIXTURES.map((name) => geminiAdapter.toEvent(fixture(name), ctx)?.type);
    expect(types).toEqual([
      "session.start",
      "prompt.submit",
      "tool.pre",
      "tool.pre",
      "tool.pre",
      "tool.post",
      "turn.stop",
      "session.end",
    ]);
  });

  it("reads run_shell_command as a shell command, read_file as a read and mcp_ names as MCP tools", () => {
    expect(geminiAdapter.toEvent(fixture("before-tool-shell"), ctx)?.tool).toMatchObject({
      name: "run_shell_command",
      kind: "shell",
      input: { command: "git push --force origin main" },
    });
    expect(geminiAdapter.toEvent(fixture("before-tool-read-file"), ctx)?.tool).toMatchObject({
      name: "read_file",
      kind: "read",
    });
    expect(geminiAdapter.toEvent(fixture("before-tool-mcp"), ctx)?.tool?.mcp).toEqual({
      server: "tempa",
      endpoint: "company-docs",
      tool: "search",
    });
  });

  it("ignores the events Tempa does not handle (Notification, BeforeModel, ...)", async () => {
    const payload = fixture("notification");
    expect(geminiAdapter.toEvent(payload, ctx)).toBeUndefined();
    expect(await geminiAdapter.handle(testContext(), payload)).toBeUndefined();
  });

  it.each([
    ["no session_id", { session_id: undefined }],
    ["no cwd", { cwd: undefined }],
    ["no hook_event_name", { hook_event_name: undefined }],
    ["tool_input that is not an object", { tool_input: "rm -rf /" }],
  ])("refuses a payload with %s", (_what, overrides) => {
    expect(() => fixture("before-tool-shell", overrides)).toThrow();
  });

  it("keys one event by its session, event, time and tool, so two hooks of one event share it", () => {
    const a = geminiEventKey(fixture("before-tool-shell"));
    expect(a).toBe(geminiEventKey(fixture("before-tool-shell")));
    expect(a).not.toBe(
      geminiEventKey(fixture("before-tool-shell", { timestamp: "2026-11-04T09:00:09.482Z" })),
    );
    expect(geminiEventKey(fixture("before-tool-shell", { timestamp: undefined }))).toBeUndefined();
  });

  it("documents which fixture fields are unverified", () => {
    for (const name of Object.keys(UNVERIFIED)) expect(FIXTURES).toContain(name);
  });
});

describe("Gemini CLI output", () => {
  it("denies with the policy's reason, and the guidance after it (BeforeTool reads no context)", () => {
    expect(geminiRespond(forcePush, "tool.pre")).toEqual({
      decision: "deny",
      reason: "Tempa (universal/git): force pushes are blocked\n\nOpen a PR instead.",
    });
  });

  it("allows, with the guidance as context Gemini may read later", () => {
    expect(geminiRespond(allow, "tool.pre")).toEqual({ decision: "allow" });
    expect(geminiRespond({ ...allow, decision: "guidance", guidance: "Use uv run." }, "tool.pre")).toEqual({
      decision: "allow",
      hookSpecificOutput: { hookEventName: "BeforeTool", additionalContext: "Use uv run." },
    });
  });

  it("has no opinion on defer", () => {
    expect(geminiRespond({ ...allow, decision: "defer" }, "tool.pre")).toBeUndefined();
  });

  it("asks, from v0.36.0 on: Gemini shows the systemMessage in its confirmation", () => {
    const asked = { ...forcePush, decision: "ask" as const, reason: "this rewrites history" };
    const reason = "Tempa (universal/git): this rewrites history\n\nOpen a PR instead.";
    expect(geminiRespond(asked, "tool.pre")).toEqual({ decision: "ask", reason, systemMessage: reason });
    expect(out(geminiPreToolUse("ask", "Tempa offline: confirm this")).decision).toBe("ask");
  });

  it.each([
    ["0.36.0", true],
    ["0.66.0", true],
    ["1.0.0-nightly.20261104", true],
    ["0.35.9", false],
    ["0.9.40", false],
    ["unknown", false],
  ])("knows whether Gemini CLI %s asks from a hook: %s", (version, asks) => {
    expect(geminiHookCanAsk(version)).toBe(asks);
  });

  it("turns ask into a deny that says how to go on for an older or unknown Gemini CLI", () => {
    const fromPolicy = out(
      geminiRespond({ ...forcePush, decision: "ask", reason: "this rewrites history" }, "tool.pre", false),
    );
    const local = out(geminiPreToolUse("ask", "Tempa offline: confirm this", undefined, false));
    for (const o of [fromPolicy, local]) {
      expect(o.decision).toBe("deny");
      expect(o.reason).toContain("Gemini CLI cannot ask you to confirm this from a hook");
      expect(o.reason).toContain("To go on");
    }
    expect(local.reason).toMatch(/^Tempa offline: confirm this\./);
  });

  it("never denies without a reason", () => {
    expect(out(geminiPreToolUse("deny", "  ")).reason).toBe("Tempa: blocked by policy");
  });

  it("flags a result after the tool: Gemini replaces the tool's output with the reason", () => {
    expect(geminiRespond(forcePush, "tool.post")).toEqual({
      decision: "deny",
      reason: "Tempa (universal/git): force pushes are blocked",
      hookSpecificOutput: { hookEventName: "AfterTool", additionalContext: "Open a PR instead." },
    });
    expect(geminiRespond({ ...allow, guidance: "Run the linter." }, "tool.post")).toEqual({
      hookSpecificOutput: { hookEventName: "AfterTool", additionalContext: "Run the linter." },
    });
    expect(geminiRespond(allow, "tool.post")).toBeUndefined();
  });

  it("blocks a prompt with deny, which discards it", () => {
    expect(geminiDialect("0.66.0").blockPrompt("Tempa blocked this prompt")).toEqual({
      decision: "deny",
      reason: "Tempa blocked this prompt",
    });
  });

  it("starts a session with additionalContext and a systemMessage", () => {
    expect(geminiDialect("0.66.0").sessionStart("summary", "warning")).toEqual({
      hookSpecificOutput: { hookEventName: "SessionStart", additionalContext: "summary" },
      systemMessage: "warning",
    });
  });
});

describe("Gemini CLI end to end", () => {
  /** What `gemini --version` reported, as the hook reads it. */
  const knowVersion = (ctx: TestContext, version: string) => {
    mkdirSync(ctx.tempaHome, { recursive: true });
    writeFileSync(join(ctx.tempaHome, "state.json"), JSON.stringify({ gemini_version: version }));
  };
  const ask: Decision = { ...forcePush, decision: "ask", reason: "this rewrites history" };

  it("asks through Gemini's confirmation when the Gemini CLI can (v0.36.0 and newer)", async () => {
    const s = setup({ decision: ask });
    knowVersion(s.ctx, "0.66.0");
    const o = out(await geminiAdapter.handle(s.ctx, fixture("before-tool-shell", { cwd: s.repo })));
    expect(o.decision).toBe("ask");
    expect(o.systemMessage).toContain("this rewrites history");
  });

  it.each(["0.35.0", undefined])(
    "denies with the way on when the Gemini CLI is older or its version unknown (%s)",
    async (version) => {
      const s = setup({ decision: ask });
      if (version) knowVersion(s.ctx, version);
      const o = out(await geminiAdapter.handle(s.ctx, fixture("before-tool-shell", { cwd: s.repo })));
      expect(o.decision).toBe("deny");
      expect(o.reason).toContain("Gemini CLI cannot ask you to confirm this from a hook");
    },
  );

  it("gives the same deny as Claude Code for the same shell call", async () => {
    const s = setup({ decision: forcePush });
    const command = "git push --force origin main";
    const claude = (await handleClaudeCodeHook(s.ctx, {
      hook_event_name: "PreToolUse",
      session_id: "claude-session",
      cwd: s.repo,
      tool_name: "Bash",
      tool_input: { command },
    })) as { hookSpecificOutput: { permissionDecisionReason: string } };
    const gemini = out(await geminiAdapter.handle(s.ctx, fixture("before-tool-shell", { cwd: s.repo })));
    expect(gemini.decision).toBe("deny");
    expect(gemini.reason).toContain(claude.hookSpecificOutput.permissionDecisionReason);
    const sent = s.decisions.map((r) => JSON.parse(r.body ?? "{}") as { harness: string; tool: unknown });
    expect(sent.map((b) => b.harness)).toEqual(["claude-code", "gemini-cli"]);
    expect(sent[1]?.tool).toMatchObject({ kind: "shell", input: { command } });
  });

  it("gives the same deny offline, from the cached profile's rules", async () => {
    const s = setup({ profile: { offline: { allow_tools: [], default_decision: "deny" } } });
    await syncProfile(s.ctx, repoContext(s.repo));
    s.ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "50";
    s.ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    const o = out(await geminiAdapter.handle(s.ctx, fixture("before-tool-shell", { cwd: s.repo })));
    expect(o.decision).toBe("deny");
  });

  it("allows read_file locally, without the control plane", async () => {
    const s = setup({ decision: forcePush });
    const inRepo = { cwd: s.repo, tool_input: { file_path: join(s.repo, "README.md") } };
    const o = out(await geminiAdapter.handle(s.ctx, fixture("before-tool-read-file", inRepo)));
    expect(o.decision).toBe("allow");
    // The recorded path is outside this repo: no decision, Gemini's own policy applies (TEMPA-223).
    const elsewhere = await geminiAdapter.handle(s.ctx, fixture("before-tool-read-file", { cwd: s.repo }));
    expect(out(elsewhere).decision).toBeUndefined();
    expect(s.decisions).toHaveLength(0);
  });

  it("starts a session with the profile summary, and renders Gemini's layout out of git (TEMPA-154)", async () => {
    const s = setup();
    const o = out(await geminiAdapter.handle(s.ctx, fixture("session-start", { cwd: s.repo })));
    expect(o.hookSpecificOutput?.additionalContext).toContain("Tempa profile for");
    expect(o.hookSpecificOutput?.additionalContext).toContain("Standards (in the repo-root GEMINI.md");
    expect(readFileSync(join(s.repo, "GEMINI.md"), "utf8")).toContain("# Company standards (Tempa)");
    expect(readFileSync(join(s.repo, ".git/info/exclude"), "utf8")).toContain("# >>> tempa:gemini-cli");
    expect(existsSync(join(s.repo, ".claude"))).toBe(false);
  });

  it("blocks a prompt with a secret", async () => {
    const s = setup();
    const o = await geminiAdapter.handle(
      s.ctx,
      fixture("before-agent", { cwd: s.repo, prompt: "deploy with AKIAIOSFODNN7EXAMPLE please" }),
    );
    expect(o).toMatchObject({ decision: "deny" });
  });

  it("answers one event once when two Tempa hooks run for it", async () => {
    const s = setup({ decision: forcePush });
    const payload = fixture("before-tool-shell", { cwd: s.repo });
    const [first, second] = await Promise.all([
      geminiAdapter.handle(s.ctx, payload),
      geminiAdapter.handle(s.ctx, payload),
    ]);
    // The run that lost the claim gave the winner's deny, never "no objection" first (#593).
    expect([out(first).decision, out(second).decision]).toEqual(["deny", "deny"]);
    expect(s.decisions).toHaveLength(1);
  });

  it("reports its decisions as gemini-cli", async () => {
    const s = setup({ decision: forcePush });
    await geminiAdapter.handle(s.ctx, fixture("before-tool-shell", { cwd: s.repo }));
    const records = readSpool(s.ctx).flatMap((f) => f.records);
    expect(records.find((r) => r.event === "policy.decision")?.attributes).toMatchObject({
      harness: "gemini-cli",
    });
  });

  it("speaks of Gemini CLI when the account policy blocks", async () => {
    const value = { allowed_kinds: ["team_or_enterprise" as const], on_violation: "block" as const };
    const settings = makeProfile(Date.now()).settings;
    const why = { node: "devleaps", mode: "locked" as const, version: "v" };
    const s = setup({ profile: { settings: { ...settings, account_policy: { value, why } } } });
    const o = out(await geminiAdapter.handle(s.ctx, fixture("session-start", { cwd: s.repo })));
    expect(o.hookSpecificOutput?.additionalContext).toContain(
      "Gemini CLI, whose account Tempa cannot identify",
    );
  });
});

describe("tempa hook --harness gemini-cli", () => {
  it("prints Gemini's deny and exits 0", async () => {
    const s = setup({ decision: forcePush });
    s.ctx.readStdin = async () =>
      readFileSync(new URL("./fixtures/gemini-cli/before-tool-shell.json", import.meta.url), "utf8").replace(
        "/home/dev/project",
        JSON.stringify(s.repo).slice(1, -1), // escaped: a Windows path has backslashes
      );
    expect(await run(["hook", "--harness", "gemini-cli"], s.ctx)).toBe(0);
    expect(out(JSON.parse(s.ctx.out.join("")) as HookOutput).decision).toBe("deny");
  });

  it("fails closed with exit 2 and the reason on stderr, which Gemini reads as a deny", async () => {
    const ctx = testContext();
    ctx.readStdin = async () => "not json";
    expect(await run(["hook", "--harness", "gemini-cli"], ctx)).toBe(2);
    expect(ctx.out).toEqual([]);
    expect(ctx.err.join("\n")).toContain("blocking (fail closed)");
  });
});
