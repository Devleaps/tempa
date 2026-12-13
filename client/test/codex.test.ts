import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { validateJson } from "../plugins/json-schema.js";
import type { JsonSchema } from "../plugins/json-schema.js";
import { run } from "../src/cli.js";
import type { Decision, Profile } from "../src/generated/index.js";
import type { HookOutput } from "../src/harness/adapter.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { CODEX_HOOK, codexPreToolUse, codexRespond, parseCodexPayload } from "../src/harness/codex.js";
import { codexAdapter } from "../src/harness/registry.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import { repoContext, syncProfile } from "../src/sync.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

// Recorded from Codex CLI 0.157.1 with `codex exec` (TEMPA-149, 2026-11-05), with fictional ids and paths.
// permission-request.json is still written from Codex's hook input schemas (codex-rs/hooks/schema/generated):
// Tempa does not hook PermissionRequest.
const FIXTURES = [
  "session-start",
  "user-prompt-submit",
  "pre-tool-use-bash",
  "pre-tool-use-apply-patch",
  "pre-tool-use-view-image",
  "pre-tool-use-spawn-agent",
  "pre-tool-use-mcp",
  "post-tool-use-bash",
  "post-tool-use-apply-patch",
  "stop",
  "session-end",
] as const;

const CWD = "/Users/example/code/project";

const SCHEMAS = JSON.parse(
  readFileSync(new URL("./fixtures/codex/hook-output.schemas.json", import.meta.url), "utf8"),
) as Record<string, JsonSchema>;

/** Every problem Codex's output parser would have with an answer; empty when Codex accepts it. */
function codexErrors(
  event: "PreToolUse" | "PostToolUse" | "SessionStart" | "UserPromptSubmit",
  out: HookOutput,
) {
  return out === undefined ? [] : validateJson(out, SCHEMAS[event] as JsonSchema);
}

function fixture(name: string, overrides: Record<string, unknown> = {}): HookPayload {
  const text = readFileSync(new URL(`./fixtures/codex/${name}.json`, import.meta.url), "utf8");
  return parseCodexPayload(JSON.stringify({ ...(JSON.parse(text) as object), ...overrides }));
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

type Specific = {
  permissionDecision?: string;
  permissionDecisionReason?: string;
  additionalContext?: string;
};
const specific = (out: HookOutput): Specific =>
  ((out as { hookSpecificOutput?: Specific } | undefined)?.hookSpecificOutput ?? {}) as Specific;

describe("Codex payloads", () => {
  const ctx = { harnessVersion: "0.50.0", repo: "github.com/devleaps/shop", now: Date.now() };

  it.each(FIXTURES)("maps %s to a Tempa event for codex", (name) => {
    const event = codexAdapter.toEvent(fixture(name), ctx);
    expect(event).toMatchObject({ harness: "codex", harness_version: "0.50.0", cwd: CWD });
  });

  it("reads Bash as a shell command, apply_patch as an edit, view_image as a read and a spawn as an agent", () => {
    const tool = (name: string) => codexAdapter.toEvent(fixture(name), ctx)?.tool;
    expect(tool("pre-tool-use-bash")).toMatchObject({
      name: "Bash",
      kind: "shell",
      input: { command: "ls -a" },
    });
    expect(tool("pre-tool-use-apply-patch")).toMatchObject({ name: "apply_patch", kind: "edit" });
    expect(tool("pre-tool-use-view-image")).toMatchObject({ name: "view_image", kind: "read" });
    expect(tool("pre-tool-use-spawn-agent")).toMatchObject({
      name: "collaborationspawn_agent",
      kind: "agent",
    });
  });

  // Codex replaces every character but [A-Za-z0-9_] in an MCP tool's name (TEMPA-149): company-docs arrives as
  // company_docs. The hook takes the profile's name back (see "the tempa proxy's endpoints" below).
  it("reads mcp__ names as MCP tools of the tempa server, as Codex sanitises them", () => {
    expect(codexAdapter.toEvent(fixture("pre-tool-use-mcp"), ctx)?.tool?.mcp).toEqual({
      server: "tempa",
      endpoint: "company_docs",
      tool: "list_collections",
    });
  });

  it("keeps a tool's output as the string Codex sends for Bash and apply_patch", () => {
    expect(fixture("post-tool-use-bash").tool_response).toBe("hello\n");
    expect(fixture("post-tool-use-apply-patch").tool_response).toMatch(/^Exit code: 0\n.*Success\./s);
  });

  it("drops a null transcript_path and keeps a string one", () => {
    expect(fixture("pre-tool-use-bash", { transcript_path: null })).not.toHaveProperty("transcript_path");
    expect(fixture("user-prompt-submit").transcript_path).toContain(".codex/sessions/");
  });

  it("ignores the events Tempa does not handle (PermissionRequest, SubagentStart, ...)", async () => {
    const payload = fixture("permission-request");
    expect(codexAdapter.toEvent(payload, ctx)).toBeUndefined();
    expect(await codexAdapter.handle(testContext(), payload)).toBeUndefined();
  });

  it.each([
    ["no session_id", { session_id: undefined }],
    ["no cwd", { cwd: undefined }],
    ["no hook_event_name", { hook_event_name: undefined }],
    ["tool_input that is not an object", { tool_input: "rm -rf /" }],
  ])("refuses a payload with %s", (_what, overrides) => {
    expect(() => fixture("pre-tool-use-bash", overrides)).toThrow();
  });
});

describe("Codex output", () => {
  const decisions: Decision[] = [
    forcePush,
    { ...forcePush, decision: "ask", reason: "this rewrites history" },
    { ...allow, decision: "guidance", guidance: "Use uv run." },
    allow,
    { ...allow, decision: "defer" },
    { ...allow, decision: "defer", guidance: "Mind the lock file." },
  ];

  it.each(decisions.map((d) => [d.decision, d] as const))(
    "answers %s in a form Codex accepts, before and after the tool",
    (_name, d) => {
      expect(codexErrors("PreToolUse", codexRespond(d, "tool.pre"))).toEqual([]);
      expect(codexErrors("PostToolUse", codexRespond(d, "tool.post"))).toEqual([]);
    },
  );

  it("never answers allow (Codex only takes it with updatedInput) or ask (Codex has none)", () => {
    for (const d of decisions) {
      expect(["deny", undefined]).toContain(specific(codexRespond(d, "tool.pre")).permissionDecision);
    }
    expect(codexPreToolUse("allow", "Tempa: Read is read-only")).toBeUndefined();
  });

  it("denies with the policy's reason and the guidance as context", () => {
    expect(specific(codexRespond(forcePush, "tool.pre"))).toEqual({
      hookEventName: "PreToolUse",
      permissionDecision: "deny",
      permissionDecisionReason: "Tempa (universal/git): force pushes are blocked",
      additionalContext: "Open a PR instead.",
    });
  });

  it("turns ask into a deny that says how to go on, also from the offline rules and the account policy", () => {
    const fromPolicy = specific(
      codexRespond({ ...forcePush, decision: "ask", reason: "this rewrites history" }, "tool.pre"),
    );
    const local = specific(codexPreToolUse("ask", "Tempa offline: confirm this"));
    for (const out of [fromPolicy, local]) {
      expect(out.permissionDecision).toBe("deny");
      expect(out.permissionDecisionReason).toContain("Codex cannot ask you to confirm this from a hook");
      expect(out.permissionDecisionReason).toContain("To go on");
    }
    expect(local.permissionDecisionReason).toMatch(/^Tempa offline: confirm this\./);
  });

  it("never denies without a reason (Codex would ignore the deny)", () => {
    expect(specific(codexPreToolUse("deny", "  ")).permissionDecisionReason).toBe("Tempa: blocked by policy");
  });

  it("blocks a prompt without Claude Code's suppressOriginalPrompt, which Codex rejects", () => {
    const out = CODEX_HOOK.blockPrompt("Tempa blocked this prompt");
    expect(out).toEqual({ decision: "block", reason: "Tempa blocked this prompt" });
    expect(codexErrors("UserPromptSubmit", out)).toEqual([]);
  });
});

describe("Codex end to end", () => {
  it("gives the same deny as Claude Code for the same shell call", async () => {
    const s = setup({ decision: forcePush });
    const command = "git push --force origin main";
    const claude = await handleClaudeCodeHook(s.ctx, {
      hook_event_name: "PreToolUse",
      session_id: "claude-session",
      cwd: s.repo,
      tool_name: "Bash",
      tool_input: { command },
    });
    const codex = await codexAdapter.handle(
      s.ctx,
      fixture("pre-tool-use-bash", { cwd: s.repo, tool_input: { command } }),
    );
    expect(specific(codex).permissionDecision).toBe("deny");
    expect(specific(codex).permissionDecisionReason).toBe(specific(claude).permissionDecisionReason);
    const sent = s.decisions.map((r) => JSON.parse(r.body ?? "{}") as { harness: string; tool: unknown });
    expect(sent.map((b) => b.harness)).toEqual(["claude-code", "codex"]);
    expect(sent[1]?.tool).toMatchObject({ kind: "shell", input: { command } });
  });

  it("says where to ask for an exception and who decides, after the way on for an ask (TEMPA-259)", async () => {
    const next =
      "Blocks legitimate work? Ask for an exception at https://tempa.example.test/me/decisions " +
      "(the Tempa admins of team-platform decide).";
    const pip: Decision = {
      ...forcePush,
      reason: "uv pip is not allowed",
      guidance: null,
      policy_ids: ["python_uv"],
    };
    const deny = setup({ decision: pip });
    await syncProfile(deny.ctx, repoContext(deny.repo));
    const denied = await codexAdapter.handle(deny.ctx, fixture("pre-tool-use-bash", { cwd: deny.repo }));
    expect(specific(denied).permissionDecisionReason).toBe(
      `Tempa (python_uv): uv pip is not allowed\n${next}`,
    );

    const ask = setup({ decision: { ...pip, decision: "ask", reason: "confirm this" } });
    await syncProfile(ask.ctx, repoContext(ask.repo));
    const asked = await codexAdapter.handle(ask.ctx, fixture("pre-tool-use-bash", { cwd: ask.repo }));
    expect(specific(asked).permissionDecision).toBe("deny");
    expect(specific(asked).permissionDecisionReason).toMatch(
      /^Tempa \(python_uv\): confirm this\. Codex cannot ask you to confirm this from a hook, .+\n/,
    );
    expect(specific(asked).permissionDecisionReason?.endsWith(`\n${next}`)).toBe(true);
  });

  it("gives the same deny offline, from the cached profile's rules", async () => {
    const s = setup({ profile: { offline: { allow_tools: [], default_decision: "deny" } } });
    await syncProfile(s.ctx, repoContext(s.repo));
    s.ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "50";
    s.ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    const out = await codexAdapter.handle(s.ctx, fixture("pre-tool-use-bash", { cwd: s.repo }));
    expect(specific(out).permissionDecision).toBe("deny");
    expect(codexErrors("PreToolUse", out)).toEqual([]);
  });

  it("starts a session with the profile summary in a form Codex accepts, and renders Codex's layout", async () => {
    const s = setup();
    const out = await codexAdapter.handle(s.ctx, fixture("session-start", { cwd: s.repo }));
    expect(codexErrors("SessionStart", out)).toEqual([]);
    expect(specific(out).additionalContext).toContain("Tempa profile for");
    expect(specific(out).additionalContext).toContain("Standards (in AGENTS.md");
    expect(existsSync(join(s.repo, "AGENTS.md"))).toBe(true);
    expect(readFileSync(join(s.repo, ".git/info/exclude"), "utf8")).toContain("# >>> tempa:codex");
    expect(existsSync(join(s.repo, ".claude"))).toBe(false);
  });

  it("blocks a prompt with a secret", async () => {
    const s = setup();
    const out = await codexAdapter.handle(
      s.ctx,
      fixture("user-prompt-submit", { cwd: s.repo, prompt: "deploy with AKIAIOSFODNN7EXAMPLE please" }),
    );
    expect(out).toMatchObject({ decision: "block" });
    expect(codexErrors("UserPromptSubmit", out)).toEqual([]);
  });

  it("reports its decisions and heartbeat as codex", async () => {
    const s = setup({ decision: forcePush });
    await codexAdapter.handle(s.ctx, fixture("pre-tool-use-bash", { cwd: s.repo }));
    const records = readSpool(s.ctx).flatMap((f) => f.records);
    expect(records.find((r) => r.event === "policy.decision")?.attributes).toMatchObject({
      harness: "codex",
    });
  });

  it("takes the tempa proxy's endpoints back from Codex's sanitised MCP names (TEMPA-149)", async () => {
    const mcp = [
      { ...SIGNED_EXAMPLE.mcp[0]!, name: "company-docs", tools: ["list_collections", "list-docs"] },
    ];
    const s = setup({ profile: { mcp } });
    await syncProfile(s.ctx, repoContext(s.repo));
    // A tool_use_id per call: Tempa answers each event once (TEMPA-145's claim), the plugin's or the user hooks.
    const call = (name: string) =>
      codexAdapter.handle(
        s.ctx,
        fixture("pre-tool-use-mcp", { cwd: s.repo, tool_name: name, tool_use_id: name }),
      );
    // Before TEMPA-149 this was denied: "MCP endpoint 'company_docs' is not in your profile".
    expect(
      specific(await call("mcp__tempa__company_docs__list_collections")).permissionDecision,
    ).toBeUndefined();
    await call("mcp__tempa__company_docs__list_docs");
    const sent = s.decisions.map((r) => (JSON.parse(r.body ?? "{}") as { tool: { mcp: unknown } }).tool.mcp);
    expect(sent).toEqual([
      { server: "tempa", endpoint: "company-docs", tool: "list_collections" },
      { server: "tempa", endpoint: "company-docs", tool: "list-docs" },
    ]);
    expect(specific(await call("mcp__tempa__company_docs__delete")).permissionDecisionReason).toBe(
      "Tempa: tool 'delete' of MCP endpoint 'company-docs' is not on your profile's allowlist.",
    );
    expect(specific(await call("mcp__tempa__third_brain__fetch")).permissionDecisionReason).toBe(
      "Tempa: MCP endpoint 'third_brain' is not in your profile.",
    );
  });

  it("speaks of Codex when the account policy blocks", async () => {
    const value = { allowed_kinds: ["team_or_enterprise" as const], on_violation: "block" as const };
    const settings = makeProfile(Date.now()).settings;
    const why = { node: "devleaps", mode: "locked" as const, version: "v" };
    const s = setup({ profile: { settings: { ...settings, account_policy: { value, why } } } });
    const out = await codexAdapter.handle(s.ctx, fixture("session-start", { cwd: s.repo }));
    expect(specific(out).additionalContext).toContain("Codex, whose account Tempa cannot identify");
  });
});

describe("tempa hook --harness codex", () => {
  it("prints Codex's deny and exits 0", async () => {
    const s = setup({ decision: forcePush });
    s.ctx.readStdin = async () =>
      readFileSync(new URL("./fixtures/codex/pre-tool-use-bash.json", import.meta.url), "utf8").replace(
        `"cwd": "${CWD}"`,
        `"cwd": ${JSON.stringify(s.repo)}`, // escaped: a Windows path has backslashes
      );
    expect(await run(["hook", "--harness", "codex"], s.ctx)).toBe(0);
    expect(specific(JSON.parse(s.ctx.out.join("")) as HookOutput).permissionDecision).toBe("deny");
  });

  it("fails closed with exit 2 and a reason on stderr, which Codex reads as a block", async () => {
    const ctx = testContext();
    ctx.readStdin = async () => "not json";
    expect(await run(["hook", "--harness", "codex"], ctx)).toBe(2);
    expect(ctx.out).toEqual([]);
    expect(ctx.err.join("\n")).toContain("blocking (fail closed)");
  });
});
