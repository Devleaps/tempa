import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { lastAccount } from "../src/account/detect.js";
import type { OnViolation } from "../src/account/policy.js";
import { run } from "../src/cli.js";
import type { Decision, Profile } from "../src/generated/index.js";
import type { HookOutput } from "../src/harness/adapter.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import type { CopilotPayload } from "../src/harness/copilot.js";
import {
  COPILOT_DECIDE_TIMEOUT_MS,
  copilotRespond,
  copilotSessionStart,
  parseCopilotPayload,
} from "../src/harness/copilot.js";
import { copilotAdapter } from "../src/harness/registry.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import { repoContext, syncProfile } from "../src/sync.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

// The camelCase fixtures are recorded from the Copilot CLI 1.0.105 on macOS (TEMPA-167), with the session id,
// working directory, prompt and trace id replaced by fictional values. `post-tool-use-bash` has the shape recorded
// for `view` (the recorded bash calls were denied, so they had no postToolUse). The VS Code-compatible ones are
// still written from the docs:
const UNVERIFIED = {
  "vscode-*": "that VS Code sends this shape with Claude Code's tool names; tool_result vs tool_response",
};

const SESSION = "5c0b7f0e-2a51-4d1c-9a57-0f3d4be2c1a8";

function raw(name: string): Record<string, unknown> {
  return JSON.parse(
    readFileSync(new URL(`./fixtures/copilot/${name}.json`, import.meta.url), "utf8"),
  ) as Record<string, unknown>;
}

/** Every event its own time, as in a real session; two runs of one event share it (TEMPA-161). */
let clock = Date.parse("2026-11-01T12:00:00Z");

function payload(name: string, event?: string, overrides: Record<string, unknown> = {}): CopilotPayload {
  const fixture = raw(name);
  clock += 1;
  const timestamp = typeof fixture.timestamp === "number" ? clock : new Date(clock).toISOString();
  return parseCopilotPayload(JSON.stringify({ ...fixture, timestamp, ...overrides }), event ? { event } : {});
}

interface Setup {
  ctx: TestContext;
  cp: FakeControlPlane;
  repo: string;
  decisions: FakeRequest[];
}

function setup(options: { decision?: Decision; profile?: Partial<Profile> } = {}): Setup {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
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
  return { ctx, cp, repo, decisions };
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

/** The same shell call in all three forms: Claude Code, Copilot's camelCase and the VS Code-compatible one. */
function shellCall(repo: string, command: string) {
  return {
    claude: {
      hook_event_name: "PreToolUse",
      session_id: SESSION,
      cwd: repo,
      tool_name: "Bash",
      tool_input: { command },
    } satisfies HookPayload,
    camel: payload("pre-tool-use-bash", "preToolUse", { cwd: repo, toolArgs: JSON.stringify({ command }) }),
    vscode: payload("vscode-pre-tool-use-bash", undefined, { cwd: repo, tool_input: { command } }),
  };
}

const hang = (ctx: TestContext) => {
  const online = ctx.fetch;
  ctx.fetch = (input, init) =>
    input.includes("/v1/decide")
      ? new Promise((_, reject) => init?.signal?.addEventListener("abort", () => reject(init.signal?.reason)))
      : online(input, init);
};

const permission = (out: HookOutput) => (out as { permissionDecision?: string }).permissionDecision;

describe("Copilot payloads", () => {
  const ctx = {
    harnessVersion: "unknown",
    repo: "github.com/devleaps/shop",
    now: Date.parse("2026-11-01T12:00:00Z"),
  };

  it("maps every camelCase fixture, named by --event, to a Tempa event", () => {
    const types = {
      "session-start": ["sessionStart", "session.start"],
      "user-prompt-submitted": ["userPromptSubmitted", "prompt.submit"],
      "pre-tool-use-bash": ["preToolUse", "tool.pre"],
      "post-tool-use-bash": ["postToolUse", "tool.post"],
      "agent-stop": ["agentStop", "turn.stop"],
      "session-end": ["sessionEnd", "session.end"],
    };
    for (const [name, [event, type]] of Object.entries(types)) {
      const p = payload(name, event);
      expect(p.shape).toBe("camel");
      expect(copilotAdapter.toEvent(p, ctx)).toMatchObject({
        type,
        harness: "copilot",
        session_id: SESSION,
        cwd: "/home/dev/project",
      });
    }
    expect(copilotAdapter.toEvent(payload("pre-tool-use-bash", "preToolUse"), ctx)?.tool).toEqual({
      name: "bash",
      kind: "shell",
      input: { command: "echo hi", description: "Print hi" },
    });
    expect(copilotAdapter.toEvent(payload("session-end", "sessionEnd"), ctx)?.reason).toBe("complete");
  });

  it("maps every VS Code-compatible fixture, whose tools have Claude Code's names", () => {
    const types = {
      "vscode-session-start": "session.start",
      "vscode-user-prompt-submit": "prompt.submit",
      "vscode-pre-tool-use-bash": "tool.pre",
      "vscode-post-tool-use-bash": "tool.post",
      "vscode-stop": "turn.stop",
      "vscode-session-end": "session.end",
    };
    for (const [name, type] of Object.entries(types)) {
      // The hook passes --event as well; the payload's own event name wins.
      const p = payload(name, "preToolUse");
      expect(p.shape).toBe("vscode");
      expect(copilotAdapter.toEvent(p, ctx)).toMatchObject({ type, harness: "copilot", session_id: SESSION });
    }
    expect(copilotAdapter.toEvent(payload("vscode-pre-tool-use-bash"), ctx)?.tool).toEqual({
      name: "Bash",
      kind: "shell",
      input: { command: "echo hi", description: "Print hi" },
    });
    const response = copilotAdapter.toEvent(payload("vscode-post-tool-use-bash"), {
      ...ctx,
      captureToolResponse: true,
    })?.tool?.response;
    expect(response).toEqual({ result_type: "success", text_result_for_llm: "hi\n" });
  });

  it("tells the events apart without --event, and fails closed when it cannot", () => {
    expect(payload("pre-tool-use-bash").hook.hook_event_name).toBe("PreToolUse");
    expect(payload("post-tool-use-bash").hook.hook_event_name).toBe("PostToolUse");
    expect(payload("user-prompt-submitted").hook.hook_event_name).toBe("UserPromptSubmit");
    expect(payload("agent-stop").hook.hook_event_name).toBe("Stop");
    expect(payload("session-end").hook.hook_event_name).toBe("SessionEnd");
    expect(payload("session-start").hook.hook_event_name).toBe("SessionStart");
    expect(() => parseCopilotPayload('{"sessionId":"s","cwd":"/"}')).toThrow(/pass --event/);
    expect(() => parseCopilotPayload('{"cwd":"/"}', { event: "errorOccurred" })).toThrow(
      /unsupported Copilot hook event errorOccurred/,
    );
  });

  it("maps the recorded MCP call to the tempa proxy's endpoint and tool (TEMPA-167)", () => {
    const call = copilotAdapter.toEvent(payload("pre-tool-use-mcp", "preToolUse"), ctx);
    expect(call?.tool).toMatchObject({
      name: "tempa-company-docs__list_collections",
      kind: "mcp",
      mcp: { server: "tempa", endpoint: "company-docs", tool: "list_collections" },
    });
    // The proxy's own tools, as Copilot offers them to the model.
    const own = payload("pre-tool-use-mcp", "preToolUse", { toolName: "tempa-work_item" });
    expect(copilotAdapter.toEvent(own, ctx)?.tool?.mcp).toEqual({
      server: "tempa",
      endpoint: null,
      tool: "work_item",
    });
    const view = copilotAdapter.toEvent(payload("post-tool-use-view", "postToolUse"), ctx);
    expect(view?.tool).toMatchObject({ name: "view", kind: "read", input: { path: "README.md" } });
  });

  it("takes toolArgs as a JSON string or an object, and refuses anything else", () => {
    const asObject = payload("pre-tool-use-bash", "preToolUse", { toolArgs: { command: "ls" } });
    expect(asObject.hook.tool_input).toEqual({ command: "ls" });
    expect(() => payload("pre-tool-use-bash", "preToolUse", { toolArgs: "rm -rf /" })).toThrow(/not JSON/);
    expect(() => payload("pre-tool-use-bash", "preToolUse", { toolArgs: "[1]" })).toThrow(
      /not a JSON object/,
    );
    expect(() => parseCopilotPayload("not json")).toThrow(/not JSON/);
    expect(() => parseCopilotPayload('{"toolName":"bash"}', { event: "preToolUse" })).toThrow(/no cwd/);
  });

  it("gives a payload without a session id one session per working directory", () => {
    const a = payload("pre-tool-use-bash", "preToolUse", { sessionId: undefined });
    const b = payload("post-tool-use-bash", "postToolUse", { sessionId: undefined });
    const c = payload("pre-tool-use-bash", "preToolUse", { sessionId: undefined, cwd: "/elsewhere" });
    expect(a.hook.session_id).toMatch(/^copilot-[0-9a-f]{32}$/);
    expect(b.hook.session_id).toBe(a.hook.session_id);
    expect(c.hook.session_id).not.toBe(a.hook.session_id);
  });

  it("documents which fixture fields are unverified", () => {
    expect(Object.keys(UNVERIFIED).length).toBeGreaterThan(0);
  });
});

describe("Copilot output", () => {
  it("maps each decision to permissionDecision with the reason, guidance after it", () => {
    const cases: [Decision, HookOutput][] = [
      [
        forcePush,
        {
          permissionDecision: "deny",
          permissionDecisionReason: "Tempa (universal/git): force pushes are blocked\n\nOpen a PR instead.",
        },
      ],
      [
        { ...allow, decision: "ask", reason: "unknown command" },
        { permissionDecision: "ask", permissionDecisionReason: "Tempa: unknown command" },
      ],
      [
        { ...allow, decision: "guidance", guidance: "Use uv run pytest.", policy_ids: ["python_uv/pytest"] },
        {
          permissionDecision: "allow",
          permissionDecisionReason: "Tempa (python_uv/pytest): allowed with guidance\n\nUse uv run pytest.",
        },
      ],
      [allow, { permissionDecision: "allow", permissionDecisionReason: "Tempa: allowed by policy" }],
      [{ ...allow, decision: "defer", guidance: "Run the formatter." }, undefined],
    ];
    for (const [decision, expected] of cases) {
      expect(copilotRespond("camel", decision, "tool.pre")).toEqual(expected);
      expect(copilotAdapter.respond(decision, "tool.pre")).toEqual(expected);
    }
  });

  it("answers the VS Code-compatible shape at the top level and in hookSpecificOutput", () => {
    expect(copilotRespond("vscode", forcePush, "tool.pre")).toEqual({
      permissionDecision: "deny",
      permissionDecisionReason: "Tempa (universal/git): force pushes are blocked\n\nOpen a PR instead.",
      hookSpecificOutput: {
        hookEventName: "PreToolUse",
        permissionDecision: "deny",
        permissionDecisionReason: "Tempa (universal/git): force pushes are blocked\n\nOpen a PR instead.",
        additionalContext: "Open a PR instead.",
      },
    });
    expect(copilotSessionStart("vscode", "summary", "warning")).toEqual({
      additionalContext: "warning\n\nsummary",
      hookSpecificOutput: { hookEventName: "SessionStart", additionalContext: "warning\n\nsummary" },
      systemMessage: "warning",
    });
  });

  it("gives guidance and flagged results after the tool as additionalContext", () => {
    expect(copilotRespond("camel", { ...allow, guidance: "Run the tests." }, "tool.post")).toEqual({
      additionalContext: "Run the tests.",
    });
    expect(copilotRespond("camel", forcePush, "tool.post")).toEqual({
      additionalContext: "Tempa (universal/git): force pushes are blocked\n\nOpen a PR instead.",
    });
    expect(copilotRespond("camel", allow, "tool.post")).toBeUndefined();
    expect(copilotRespond("vscode", { ...allow, guidance: "x" }, "tool.post")).toEqual({
      additionalContext: "x",
      hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext: "x" },
    });
  });
});

describe("the Copilot hook end to end", () => {
  it("allows read-only tools locally, without the control plane", async () => {
    const { ctx, cp, repo } = setup();
    const calls = cp.calls.length;
    const view = payload("pre-tool-use-bash", "preToolUse", {
      cwd: repo,
      toolName: "view",
      toolArgs: '{"path":"README.md"}',
    });
    expect(await copilotAdapter.handle(ctx, view)).toEqual({
      permissionDecision: "allow",
      permissionDecisionReason: "Tempa: view is read-only",
    });
    expect(cp.calls.length).toBe(calls);
  });

  it("asks /v1/decide with the Copilot tool in Tempa's vocabulary and answers in Copilot's format", async () => {
    const { ctx, repo, decisions } = setup({ decision: forcePush });
    const out = await copilotAdapter.handle(ctx, shellCall(repo, "git push --force").camel);
    expect(out).toEqual({
      permissionDecision: "deny",
      permissionDecisionReason:
        "Tempa (universal/git): force pushes are blocked\nQuestions? Ask your Tempa admins.\n\nOpen a PR instead.",
    });
    expect(JSON.parse(decisions[0]?.body ?? "{}")).toMatchObject({
      type: "tool.pre",
      harness: "copilot",
      session_id: SESSION,
      repo: "github.com/devleaps/shop",
      tool: { name: "bash", kind: "shell", input: { command: "git push --force" } },
    });
  });

  it("gives /v1/decide a 2 s budget by default, then uses the cached profile's offline rules", async () => {
    expect(COPILOT_DECIDE_TIMEOUT_MS).toBe(2000);
    const { ctx, repo } = setup({ profile: { offline: { allow_tools: [], default_decision: "deny" } } });
    await syncProfile(ctx, repoContext(repo));
    hang(ctx);
    const t = Date.now();
    const out = await copilotAdapter.handle(ctx, shellCall(repo, "make deploy").camel);
    const took = Date.now() - t;
    expect(took).toBeGreaterThanOrEqual(1900);
    expect(took).toBeLessThan(5000);
    expect(out).toEqual({
      permissionDecision: "deny",
      permissionDecisionReason:
        "Tempa control plane unreachable; offline rules of cached profile 3f2c1a9: bash is blocked (fail mode closed). " +
        "Your organisation blocks what Tempa cannot check. Try again once the control plane answers; 'tempa doctor' says what is wrong.",
    });
  }, 10_000);

  it("honours the offline ask, and allows offline what the profile allows by Claude Code's tool name", async () => {
    const { ctx, repo } = setup({ profile: { offline: { allow_tools: ["Edit"], default_decision: "ask" } } });
    await syncProfile(ctx, repoContext(repo));
    ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "50";
    hang(ctx);
    expect(permission(await copilotAdapter.handle(ctx, shellCall(repo, "make deploy").camel))).toBe("ask");
    const edit = payload("pre-tool-use-bash", "preToolUse", { cwd: repo, toolName: "edit", toolArgs: "{}" });
    expect(await copilotAdapter.handle(ctx, edit)).toEqual({
      permissionDecision: "allow",
      permissionDecisionReason: "Tempa offline: edit is allowed by the cached profile",
    });
    const records = readSpool(ctx).flatMap((f) => f.records);
    expect(records.filter((r) => r.event === "session.offline_cached")).toHaveLength(1);
  });

  it("never allows without a cached profile: shell on a login that never had one is denied (TEMPA-224)", async () => {
    const { ctx, repo } = setup();
    ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    for (let i = 0; i < 2; i++) {
      const out = (await copilotAdapter.handle(ctx, shellCall(repo, "ls").camel)) as Record<string, string>;
      expect(out.permissionDecision).toBe("deny");
      expect(out.permissionDecisionReason).toMatch(
        /^Tempa control plane unreachable, no profile cached: this login never had a profile/,
      );
    }
  });

  it("syncs at session start and gives the summary as additionalContext", async () => {
    const { ctx, repo } = setup();
    const out = (await copilotAdapter.handle(
      ctx,
      payload("session-start", "sessionStart", { cwd: repo }),
    )) as {
      additionalContext: string;
    };
    expect(Object.keys(out)).toEqual(["additionalContext"]);
    expect(out.additionalContext).toContain("Tempa profile for devleaps.opco-nl.team-platform (Devleaps)");
  });

  it("renders Copilot's own layout at session start and points the summary at it (TEMPA-162)", async () => {
    const { ctx, repo } = setup();
    const out = (await copilotAdapter.handle(
      ctx,
      payload("session-start", "sessionStart", { cwd: repo }),
    )) as { additionalContext: string };
    expect(existsSync(join(repo, ".github/instructions/tempa-python-fastapi.instructions.md"))).toBe(true);
    expect(existsSync(join(repo, ".github/skills/tempa-tdd-workflow/SKILL.md"))).toBe(true);
    expect(existsSync(join(repo, ".claude"))).toBe(false);
    expect(out.additionalContext).toContain(".github/instructions/tempa-<name>.instructions.md");
    expect(out.additionalContext).not.toContain(".claude/");
    expect(out.additionalContext).toContain("tools named <endpoint>__<tool> on the tempa server");
    expect(out.additionalContext).not.toContain("mcp__tempa__");
    expect(readFileSync(join(repo, ".git/info/exclude"), "utf8")).toContain("# >>> tempa:copilot");
  });

  it("renders Copilot's layout with tempa sync --harness copilot, and refuses a harness it cannot render", async () => {
    const { ctx, repo } = setup();
    expect(await run(["sync", "--repo", repo, "--harness", "copilot"], ctx)).toBe(0);
    expect(existsSync(join(repo, ".github/instructions/tempa-python-fastapi.instructions.md"))).toBe(true);
    expect(existsSync(join(repo, ".claude"))).toBe(false);
    expect(await run(["sync", "--repo", repo, "--harness", "emacs"], ctx)).toBe(2);
    expect(ctx.err.join("\n")).toContain(
      "tempa sync cannot render for emacs (it can for: claude-code, codex, gemini-cli, copilot, antigravity)",
    );
  });

  it("applies the local MCP allowlist to Copilot's MCP tool names (TEMPA-164, naming unverified)", async () => {
    const mcp = [{ ...SIGNED_EXAMPLE.mcp[0]!, name: "company-docs", tools: ["search"] }];
    const { ctx, repo, decisions } = setup({ profile: { mcp } });
    await syncProfile(ctx, repoContext(repo));
    const call = (toolName: string) =>
      payload("pre-tool-use-bash", "preToolUse", { cwd: repo, toolName, toolArgs: "{}" });
    expect(await copilotAdapter.handle(ctx, call("tempa-company-docs__delete"))).toEqual({
      permissionDecision: "deny",
      permissionDecisionReason:
        "Tempa: tool 'delete' of MCP endpoint 'company-docs' is not on your profile's allowlist.",
    });
    expect(decisions).toHaveLength(0);
    await copilotAdapter.handle(ctx, call("tempa-company-docs__search"));
    expect(JSON.parse(decisions[0]?.body ?? "{}")).toMatchObject({
      tool: {
        name: "tempa-company-docs__search",
        kind: "mcp",
        mcp: { server: "tempa", endpoint: "company-docs", tool: "search" },
      },
    });
  });

  it("explains a missing login with the terminal command", async () => {
    const ctx = testContext();
    ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
    const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    const out = (await copilotAdapter.handle(
      ctx,
      payload("session-start", "sessionStart", { cwd: repo }),
    )) as {
      additionalContext: string;
    };
    expect(out.additionalContext).toContain("in a terminal");
    expect(out.additionalContext).not.toContain("/tempa:login");
  });

  it("cannot block a prompt with a secret in Copilot, but keeps it out of work tracking", async () => {
    const { ctx, repo } = setup();
    const secret = "deploy with AKIAIOSFODNN7EXAMPLE please";
    const camel = payload("user-prompt-submitted", "userPromptSubmitted", { cwd: repo, prompt: secret });
    expect(await copilotAdapter.handle(ctx, camel)).toBeUndefined();
    const vscode = payload("vscode-user-prompt-submit", undefined, { cwd: repo, prompt: secret });
    expect(await copilotAdapter.handle(ctx, vscode)).toMatchObject({ decision: "block" });
  });

  it("sends its heartbeat as copilot on agentStop, and cleans up on sessionEnd", async () => {
    const { ctx, cp, repo } = setup();
    await copilotAdapter.handle(ctx, payload("agent-stop", "agentStop", { cwd: repo }));
    const beat = cp.calls.find((c) => c.url.pathname === "/v1/heartbeat");
    expect(JSON.parse(beat?.body ?? "{}")).toMatchObject({ harness: "copilot", harness_version: "unknown" });
    expect(
      await copilotAdapter.handle(ctx, payload("session-end", "sessionEnd", { cwd: repo })),
    ).toBeUndefined();
  });
});

describe("the account policy in Copilot (TEMPA-132)", () => {
  const strict = (onViolation: OnViolation) => {
    const base = makeProfile(Date.now());
    const value = { allowed_kinds: ["api_key", "cloud", "team_or_enterprise"], on_violation: onViolation };
    const why = { node: "devleaps", mode: "locked" as const, version: "v" };
    return { settings: { ...base.settings, account_policy: { value, why } } };
  };
  const start = async ({ ctx, repo }: Setup) =>
    (await copilotAdapter.handle(ctx, payload("session-start", "sessionStart", { cwd: repo }))) as {
      additionalContext: string;
    };
  const view = (repo: string) =>
    payload("pre-tool-use-bash", "preToolUse", { cwd: repo, toolName: "view", toolArgs: '{"path":"a"}' });

  it("classifies a Copilot session as unknown (other_harness) and blocks in Copilot's format", async () => {
    const s = setup({ profile: strict("block") });
    const out = await start(s);
    expect(out.additionalContext).toContain("Tempa account check:");
    expect(out.additionalContext).toContain("Tempa denies tool calls");
    expect(lastAccount(s.ctx)).toMatchObject({ kind: "unknown", signal: "other_harness" });
    // Read-only tools too: their results go to the model as well.
    const denied = (await copilotAdapter.handle(s.ctx, view(s.repo))) as Record<string, string>;
    expect(Object.keys(denied)).toEqual(["permissionDecision", "permissionDecisionReason"]);
    expect(denied.permissionDecision).toBe("deny");
    expect(denied.permissionDecisionReason).toMatch(/^Tempa \(account policy\):/);
    const vscode = payload("vscode-pre-tool-use-bash", undefined, { cwd: s.repo });
    expect(await copilotAdapter.handle(s.ctx, vscode)).toMatchObject({
      permissionDecision: "deny",
      hookSpecificOutput: { hookEventName: "PreToolUse", permissionDecision: "deny" },
    });
  });

  it("asks once in Copilot's format, then lets calls through", async () => {
    const s = setup({ profile: strict("ask") });
    await start(s);
    expect(permission(await copilotAdapter.handle(s.ctx, shellCall(s.repo, "make test").camel))).toBe("ask");
    expect(permission(await copilotAdapter.handle(s.ctx, shellCall(s.repo, "make test").camel))).toBe(
      "allow",
    );
  });

  it("speaks of GitHub Copilot, not Claude Code, in the notice (TEMPA-162)", async () => {
    const s = setup({ profile: strict("inform") });
    const text = (await start(s)).additionalContext;
    expect(text).toContain("this session uses GitHub Copilot, whose account Tempa cannot identify");
    expect(text).toContain("ask your Tempa admin to allow accounts Tempa cannot identify");
    expect(text).not.toContain("/logout");
    expect(text).not.toContain("consumer terms");
  });

  it("only informs at session start when the policy says inform", async () => {
    const s = setup({ profile: strict("inform") });
    expect((await start(s)).additionalContext).toContain("Tempa account check:");
    expect(permission(await copilotAdapter.handle(s.ctx, view(s.repo)))).toBe("allow");
  });

  it("reports the account kind in Copilot's heartbeat", async () => {
    const s = setup({ profile: strict("inform") });
    await start(s);
    await copilotAdapter.handle(s.ctx, payload("agent-stop", "agentStop", { cwd: s.repo }));
    const beat = s.cp.calls.find((c) => c.url.pathname === "/v1/heartbeat");
    expect(JSON.parse(beat?.body ?? "{}")).toMatchObject({
      harness: "copilot",
      account_kind: "unknown",
      account_signal: "other_harness",
    });
  });
});

describe("conformance with Claude Code", () => {
  it("sends the same shell call to /v1/decide and blocks it the same way in every form", async () => {
    const outputs: HookOutput[] = [];
    const bodies: Record<string, unknown>[] = [];
    for (const form of ["claude", "camel", "vscode"] as const) {
      const { ctx, repo, decisions } = setup({ decision: forcePush });
      const call = shellCall(repo, "git push --force origin main")[form];
      outputs.push(
        form === "claude"
          ? await handleClaudeCodeHook(ctx, call as HookPayload)
          : await copilotAdapter.handle(ctx, call as CopilotPayload),
      );
      const body = JSON.parse(decisions[0]?.body ?? "{}") as { tool: Record<string, unknown> };
      bodies.push({ kind: body.tool.kind, input: body.tool.input });
    }
    expect(bodies).toEqual(
      Array(3).fill({ kind: "shell", input: { command: "git push --force origin main" } }),
    );
    const [claude, camel, vscode] = outputs as Record<string, Record<string, unknown>>[];
    expect(claude?.hookSpecificOutput?.permissionDecision).toBe("deny");
    expect(camel?.permissionDecision).toBe("deny");
    expect(vscode?.permissionDecision).toBe("deny");
    expect(camel?.permissionDecisionReason).toContain(claude?.hookSpecificOutput?.permissionDecisionReason);
  });

  it("follows the same offline rules for the same tool", async () => {
    for (const offline of [
      { allow_tools: [], default_decision: "deny" as const },
      { allow_tools: ["Bash"], default_decision: "deny" as const },
    ]) {
      const results: (string | undefined)[] = [];
      for (const form of ["claude", "camel", "vscode"] as const) {
        const { ctx, repo } = setup({ profile: { offline } });
        await syncProfile(ctx, repoContext(repo));
        ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "50";
        hang(ctx);
        const call = shellCall(repo, "rm -rf build")[form];
        const out =
          form === "claude"
            ? (
                (await handleClaudeCodeHook(ctx, call as HookPayload)) as
                  { hookSpecificOutput: HookOutput } | undefined
              )?.hookSpecificOutput
            : await copilotAdapter.handle(ctx, call as CopilotPayload);
        // Claude Code gets no allow from Tempa: no decision is its allow (TEMPA-213).
        results.push(form === "claude" && !out ? "allow" : permission(out));
      }
      const expected = offline.allow_tools.length ? "allow" : "deny";
      expect(results).toEqual([expected, expected, expected]);
    }
  });
});

describe("tempa hook --harness copilot", () => {
  it("answers on stdout with exit 0, the event named by --event", async () => {
    const ctx = testContext();
    ctx.readStdin = async () =>
      JSON.stringify({ ...raw("pre-tool-use-bash"), toolName: "grep", toolArgs: "{}" });
    expect(await run(["hook", "--harness", "copilot", "--event", "preToolUse"], ctx)).toBe(0);
    expect(ctx.out.map((line) => JSON.parse(line))).toEqual([
      { permissionDecision: "allow", permissionDecisionReason: "Tempa: grep is read-only" },
    ]);
  });

  it("fails closed with exit 2 on a payload it cannot read", async () => {
    const ctx = testContext();
    ctx.readStdin = async () => JSON.stringify({ ...raw("pre-tool-use-bash"), toolArgs: "rm -rf /" });
    expect(await run(["hook", "--harness", "copilot", "--event", "preToolUse"], ctx)).toBe(2);
    expect(ctx.out).toEqual([]);
    expect(ctx.err[0]).toContain("toolArgs is not JSON");
  });
});
