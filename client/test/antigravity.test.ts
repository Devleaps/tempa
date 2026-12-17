import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { Decision, Profile } from "../src/generated/index.js";
import type { HookOutput } from "../src/harness/adapter.js";
import type { AntigravityPayload } from "../src/harness/antigravity.js";
import {
  antigravityEventKey,
  antigravityFailure,
  antigravityRespond,
  parseAntigravityPayload,
} from "../src/harness/antigravity.js";
import { antigravitySettings } from "../src/harness/antigravity-rules.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { antigravityAdapter } from "../src/harness/registry.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSession, readSpool } from "../src/hook/state.js";
import { startWorkspace } from "../src/mcp/workspace.js";
import { mergeJsonSettings } from "../src/render/local-files.js";
import { repoContext, syncProfile } from "../src/sync.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

// Fixtures recorded from a real `agy -p` 1.5.2 in TEMPA-185, with fictional ids and paths
// (fixtures/antigravity/README.md). The payload names no event, so each fixture goes with the `--event` its hook
// line passes.
const FIXTURES = {
  "session-start": "SessionStart",
  "pre-invocation": "PreInvocation",
  "pre-tool-use-run-command": "PreToolUse",
  "pre-tool-use-read-file": "PreToolUse",
  "pre-tool-use-write-file": "PreToolUse",
  "pre-tool-use-edit-file": "PreToolUse",
  "pre-tool-use-invoke-subagent": "PreToolUse",
  "pre-tool-use-mcp": "PreToolUse",
  "post-tool-use-run-command": "PostToolUse",
  "post-tool-use-read-file": "PostToolUse",
  "post-invocation": "PostInvocation",
  stop: "Stop",
} as const;
type Fixture = keyof typeof FIXTURES;

const raw = (name: Fixture): Record<string, unknown> =>
  JSON.parse(readFileSync(new URL(`./fixtures/antigravity/${name}.json`, import.meta.url), "utf8")) as Record<
    string,
    unknown
  >;

function fixture(name: Fixture, overrides: Record<string, unknown> = {}): AntigravityPayload {
  return parseAntigravityPayload(JSON.stringify({ ...raw(name), ...overrides }), { event: FIXTURES[name] });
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

/** /v1/decide never answers within the budget. */
function hang(ctx: TestContext): void {
  const online = ctx.fetch;
  ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "50";
  ctx.fetch = (input, init) =>
    input.includes("/v1/decide")
      ? new Promise((_, reject) => init?.signal?.addEventListener("abort", () => reject(init.signal?.reason)))
      : online(input, init);
}

type Out = {
  decision?: string;
  reason?: string;
  terminationBehavior?: string;
  injectSteps?: { systemMessage?: { systemMessage: string }; errorMessage?: { userMessage: string } }[];
};
const out = (o: HookOutput): Out => (o ?? {}) as Out;
const handle = (s: Setup, name: Fixture, overrides: Record<string, unknown> = {}) =>
  antigravityAdapter.handle(s.ctx, fixture(name, { workspacePaths: [s.repo], ...overrides }));

describe("Antigravity payloads", () => {
  const ctx = { harnessVersion: "1.5.1", repo: "github.com/devleaps/shop", now: Date.now() };

  it.each(Object.keys(FIXTURES) as Fixture[])("maps %s to a Tempa event for antigravity", (name) => {
    expect(antigravityAdapter.toEvent(fixture(name), ctx)).toMatchObject({
      harness: "antigravity",
      harness_version: "1.5.1",
      session_id: "3b9f2c1e-7a4d-4e8b-9c5f-2d1e0a9b8c7d",
      cwd: "/Users/example/project",
    });
  });

  it("maps the six events by the hook line's --event, a later model call of a turn to none", () => {
    const types = (Object.keys(FIXTURES) as Fixture[]).map(
      (name) => antigravityAdapter.toEvent(fixture(name), ctx)?.type,
    );
    expect(types).toEqual([
      "session.start",
      "prompt.submit",
      "tool.pre",
      "tool.pre",
      "tool.pre",
      "tool.pre",
      "tool.pre",
      "tool.pre",
      "tool.post",
      "tool.post",
      "turn.stop",
      "turn.stop",
    ]);
    expect(antigravityAdapter.toEvent(fixture("pre-invocation", { invocationNum: 3 }), ctx)).toBeUndefined();
  });

  it("reads run_command's CommandLine as the shell command and the recorded file and agent tools by kind", () => {
    expect(antigravityAdapter.toEvent(fixture("pre-tool-use-run-command"), ctx)?.tool).toMatchObject({
      name: "run_command",
      kind: "shell",
      input: { command: "git push --force origin main", CommandLine: "git push --force origin main" },
    });
    const kind = (name: Fixture) => antigravityAdapter.toEvent(fixture(name), ctx)?.tool?.kind;
    expect(kind("pre-tool-use-read-file")).toBe("read");
    expect(kind("pre-tool-use-write-file")).toBe("write");
    expect(kind("pre-tool-use-edit-file")).toBe("edit");
    expect(kind("pre-tool-use-invoke-subagent")).toBe("agent");
    // The docs' names stay known: the IDE and other models may use them.
    for (const [name, k] of [
      ["view_file", "read"],
      ["write_to_file", "write"],
      ["replace_file_content", "edit"],
    ] as const)
      expect(
        antigravityAdapter.toEvent(fixture("pre-tool-use-read-file", { toolCall: { name, args: {} } }), ctx)
          ?.tool?.kind,
      ).toBe(k);
  });

  it("reads call_mcp_tool as the MCP tool it names, with its Arguments as the input (recorded, TEMPA-185)", () => {
    expect(antigravityAdapter.toEvent(fixture("pre-tool-use-mcp"), ctx)?.tool).toMatchObject({
      name: "call_mcp_tool",
      kind: "mcp",
      mcp: { server: "tempa", endpoint: "company-docs", tool: "list_collections" },
      input: {},
    });
    const other = fixture("pre-tool-use-mcp", {
      toolCall: {
        name: "call_mcp_tool",
        args: { ServerName: "github", ToolName: "create_issue", Arguments: { title: "Example" } },
      },
    });
    expect(antigravityAdapter.toEvent(other, ctx)?.tool).toMatchObject({
      kind: "mcp",
      mcp: { server: "github", endpoint: null, tool: "create_issue" },
      input: { title: "Example" },
    });
    const nameless = fixture("pre-tool-use-mcp", { toolCall: { name: "call_mcp_tool", args: {} } });
    expect(antigravityAdapter.toEvent(nameless, ctx)?.tool).toMatchObject({ kind: "other" });
  });

  it("reads MCP names in each form Antigravity might send, and never one of its own tools (TEMPA-185)", () => {
    const mcp = (name: string) =>
      antigravityAdapter.toEvent(fixture("pre-tool-use-mcp", { toolCall: { name, args: {} } }), ctx)?.tool;
    for (const name of [
      "mcp__tempa_tempa__company-docs__search",
      "tempa_tempa/company-docs__search",
      "mcp_tempa_company-docs__search",
    ])
      expect(mcp(name)?.mcp, name).toEqual({ server: "tempa", endpoint: "company-docs", tool: "search" });
    expect(mcp("github/create_issue")?.mcp).toEqual({
      server: "github",
      endpoint: null,
      tool: "create_issue",
    });
    expect(mcp("grep_search")).toMatchObject({ kind: "search" });
    expect(mcp("grep_search")?.mcp).toBeUndefined();
  });

  it("takes args sent as a JSON string, and the first workspace as the working directory", () => {
    const payload = fixture("pre-tool-use-run-command", {
      toolCall: { name: "run_command", args: JSON.stringify({ CommandLine: "ls" }) },
      workspacePaths: ["/home/dev/a", "/home/dev/b"],
    });
    expect(payload).toMatchObject({ cwd: "/home/dev/a", tool_input: { CommandLine: "ls" } });
  });

  it("refuses input that is not a hook payload, and a hook line without --event", () => {
    expect(() => parseAntigravityPayload("not json", { event: "PreToolUse" })).toThrow("not JSON");
    expect(() => parseAntigravityPayload("{}", { event: "PreToolUse" })).toThrow("conversationId");
    expect(() => parseAntigravityPayload(JSON.stringify(raw("stop")))).toThrow("--event");
    expect(() =>
      parseAntigravityPayload(JSON.stringify({ ...raw("stop"), toolCall: { args: {} } }), {
        event: "PreToolUse",
      }),
    ).toThrow("toolCall");
  });
});

describe("Antigravity output", () => {
  it("denies with the reason and the guidance, which the model reads", () => {
    expect(antigravityRespond(forcePush, "tool.pre")).toEqual({
      decision: "deny",
      reason: "Tempa (universal/git): force pushes are blocked\n\nOpen a PR instead.",
    });
  });

  it("allows as no objection, guidance as the reason; no opinion on defer", () => {
    expect(antigravityRespond(allow, "tool.pre")).toEqual({ decision: "allow" });
    expect(
      antigravityRespond({ ...allow, decision: "guidance", guidance: "Use uv run." }, "tool.pre"),
    ).toEqual({
      decision: "allow",
      reason: "Use uv run.",
    });
    expect(antigravityRespond({ ...allow, decision: "defer" }, "tool.pre")).toBeUndefined();
  });

  it("asks with force_ask and the reason, so an earlier 'always allow' does not silence it (TEMPA-179)", () => {
    expect(
      antigravityRespond({ ...forcePush, decision: "ask", reason: "this rewrites history" }, "tool.pre"),
    ).toEqual({
      decision: "force_ask",
      reason: "Tempa (universal/git): this rewrites history\n\nOpen a PR instead.",
    });
  });

  it("turns ask into a deny with the way on where no one can answer, and after the tool", () => {
    const ask: Decision = { ...forcePush, decision: "ask", reason: "this rewrites history" };
    const answer = out(antigravityRespond(ask, "tool.pre", false));
    expect(answer.decision).toBe("deny");
    expect(answer.reason).toContain("this rewrites history");
    expect(answer.reason).toContain("Antigravity cannot ask you to confirm this from a hook");
    expect(
      out(antigravityRespond(ask, "tool.post")).injectSteps?.[0]?.systemMessage?.systemMessage,
    ).toContain("Tempa blocked it instead");
  });

  it("answers Tempa's own failures in Antigravity's format, never with an exit code", () => {
    expect(antigravityFailure("boom", { event: "PreToolUse" })).toEqual({
      decision: "deny",
      reason: "Tempa: boom",
    });
    expect(antigravityFailure("boom")).toEqual({ decision: "deny", reason: "Tempa: boom" });
    expect(antigravityFailure("boom", { event: "PreInvocation" })).toEqual({
      injectSteps: [{ errorMessage: { userMessage: "Tempa: boom" } }],
      terminationBehavior: "terminate",
    });
    expect(
      out(antigravityFailure("boom", { event: "SessionStart" })).injectSteps?.[0]?.systemMessage,
    ).toBeDefined();
    expect(antigravityFailure("boom", { event: "Stop" })).toEqual({});
  });
});

describe("the Antigravity hook end to end", () => {
  it("decides run_command through /v1/decide in Tempa's vocabulary and denies with exit 0", async () => {
    const s = setup({ decision: forcePush });
    expect(out(await handle(s, "pre-tool-use-run-command")).decision).toBe("deny");
    expect(JSON.parse(s.decisions[0]?.body ?? "{}")).toMatchObject({
      type: "tool.pre",
      harness: "antigravity",
      session_id: "3b9f2c1e-7a4d-4e8b-9c5f-2d1e0a9b8c7d",
      tool: { name: "run_command", kind: "shell", input: { command: "git push --force origin main" } },
    });
  });

  it("always answers PreToolUse with a decision, also when Tempa has no opinion", async () => {
    const s = setup({ decision: { ...allow, decision: "defer" } });
    expect(
      await handle(s, "pre-tool-use-run-command", { toolCall: { name: "tempa_unknown", args: {} } }),
    ).toEqual({
      decision: "allow",
    });
  });

  it("stops the turn when the prompt holds a secret, before the model sees it", async () => {
    const s = setup();
    const blocked = out(
      await handle(s, "pre-invocation", { lastUserInput: "deploy with key AKIAIOSFODNN7EXAMPLE" }),
    );
    expect(blocked.terminationBehavior).toBe("terminate");
    expect(blocked.injectSteps?.[0]?.errorMessage?.userMessage).toContain("AWS access key");
    expect(JSON.stringify(blocked)).not.toContain("AKIAIOSFODNN7EXAMPLE");
    expect(await handle(s, "pre-invocation", { invocationNum: 1 })).toEqual({});
  });

  it("gives the model at the next model call what it had to say after a tool", async () => {
    const s = setup({ decision: { ...allow, decision: "guidance", guidance: "Run the linter too." } });
    // After a file edit: the only tool /v1/decide judges after the fact
    const edit = { toolCall: raw("pre-tool-use-edit-file").toolCall };
    expect(await handle(s, "post-tool-use-run-command", edit)).toEqual({});
    expect(readSession(s.ctx, "3b9f2c1e-7a4d-4e8b-9c5f-2d1e0a9b8c7d").pending_context).toEqual([
      "Run the linter too.",
    ]);
    expect(await handle(s, "pre-invocation", { invocationNum: 1 })).toEqual({
      injectSteps: [{ systemMessage: { systemMessage: "Run the linter too." } }],
    });
    expect(await handle(s, "pre-invocation", { invocationNum: 2 })).toEqual({});
  });

  it("syncs and renders at session start, and gives the summary without the standards' text", async () => {
    const s = setup();
    const answer = out(await handle(s, "session-start"));
    const text = answer.injectSteps?.[0]?.systemMessage?.systemMessage ?? "";
    expect(text).toContain("Tempa profile for");
    expect(text).toContain("rules in .agents/rules/tempa-<name>.md");
    expect(text).not.toContain("--- Standard ");
    const profile = makeProfile(s.ctx.clock.now);
    for (const standard of profile.standards)
      expect(readFileSync(join(s.repo, `.agents/rules/tempa-${standard.name}.md`), "utf8")).toMatch(
        /^---\ntrigger: /,
      );
    expect(readFileSync(join(s.repo, ".git/info/exclude"), "utf8")).toContain("# >>> tempa:antigravity");
  });

  it("renders Antigravity's layout from a terminal with tempa sync --harness antigravity", async () => {
    const s = setup();
    expect(await run(["sync", "--repo", s.repo, "--harness", "antigravity"], s.ctx)).toBe(0);
    expect(readFileSync(join(s.repo, ".agents/skills/tempa-tdd-workflow/SKILL.md"), "utf8")).toContain(
      "name: tempa-tdd-workflow",
    );
    expect(readFileSync(join(s.repo, ".git/info/exclude"), "utf8")).toContain(
      "/.agents/skills/tempa-tdd-workflow/SKILL.md",
    );
  });

  it("puts the standards' text in the summary outside git, where nothing is rendered", async () => {
    const s = setup();
    const answer = out(await handle(s, "session-start", { workspacePaths: [tempDir()] }));
    expect(answer.injectSteps?.[0]?.systemMessage?.systemMessage).toContain("--- Standard ");
  });

  it("ends a turn on Stop and PostInvocation with {} and a heartbeat as antigravity", async () => {
    const s = setup();
    let beat: Record<string, unknown> | undefined;
    const fetch = s.ctx.fetch;
    s.ctx.fetch = (input, init) => {
      if (input.includes("/v1/heartbeat")) beat = JSON.parse(String(init?.body)) as Record<string, unknown>;
      return fetch(input, init);
    };
    expect(await handle(s, "stop")).toEqual({});
    expect(beat).toMatchObject({ harness: "antigravity" });
    expect(await handle(s, "post-invocation")).toEqual({});
  });

  it("answers each event once when two Tempa hooks run it (the plugin's and a user-level group)", async () => {
    const s = setup({ decision: forcePush });
    const first = await handle(s, "pre-tool-use-run-command");
    const second = await handle(s, "pre-tool-use-run-command");
    expect(out(first).decision).toBe("deny");
    // The second run repeats the first one's answer instead of an allow (#593).
    expect(second).toEqual(first);
    expect(s.decisions).toHaveLength(1);
    // The next step is a new event.
    expect(out(await handle(s, "pre-tool-use-run-command", { stepIdx: 9 })).decision).toBe("deny");
    expect(antigravityEventKey(fixture("pre-tool-use-run-command", { stepIdx: undefined }))).toBeUndefined();
  });

  it("checks the next turn's prompt, whose first model call is invocation 0 again (recorded, TEMPA-185)", async () => {
    const s = setup();
    expect(await handle(s, "pre-invocation")).toEqual({});
    // The next turn of the same conversation, within the claim window: invocationNum restarts at 0, the step count
    // and the prompt move on.
    const next = out(
      await handle(s, "pre-invocation", {
        initialNumSteps: 6,
        lastUserInput: "deploy with key AKIAIOSFODNN7EXAMPLE",
      }),
    );
    expect(next.terminationBehavior).toBe("terminate");
  });

  it("tells the next turn's Stop, executionNum 0 again, from this one's, and two hooks' runs of one apart", () => {
    const next = { lastUserInput: "Now run the linter" };
    expect(antigravityEventKey(fixture("stop", next))).not.toEqual(antigravityEventKey(fixture("stop")));
    expect(antigravityEventKey(fixture("stop", next))).toEqual(antigravityEventKey(fixture("stop", next)));
  });

  it("speaks of Antigravity when the account policy blocks", async () => {
    const settings = makeProfile(Date.now()).settings;
    const value = { allowed_kinds: ["api_key" as const], on_violation: "block" as const };
    const why = { node: "devleaps", mode: "locked" as const, version: "v" };
    const s = setup({ profile: { settings: { ...settings, account_policy: { value, why } } } });
    const text = out(await handle(s, "session-start")).injectSteps?.[0]?.systemMessage?.systemMessage ?? "";
    expect(text).toContain("Antigravity, whose account Tempa cannot identify");
    expect(out(await handle(s, "pre-tool-use-read-file")).decision).toBe("deny");
  });

  it("tags its telemetry with the harness", async () => {
    const s = setup({ decision: forcePush });
    await handle(s, "pre-tool-use-run-command");
    const records = readSpool(s.ctx).flatMap((f) => f.records);
    expect(records.find((r) => r.event === "policy.decision")?.attributes).toMatchObject({
      harness: "antigravity",
      decision: "deny",
    });
  });
});

describe("an ask on Antigravity (TEMPA-179)", () => {
  const ask: Decision = { ...forcePush, decision: "ask", reason: "this rewrites history" };

  it("is a force_ask with the reason in an interactive session", async () => {
    const s = setup({ decision: ask });
    expect(out(await handle(s, "pre-tool-use-run-command"))).toEqual({
      decision: "force_ask",
      reason:
        "Tempa (universal/git): this rewrites history\nQuestions? Ask your Tempa admins.\n\nOpen a PR instead.",
    });
  });

  it("is a force_ask from the offline rules and from the account policy", async () => {
    const s = setup({ profile: { offline: { allow_tools: [], default_decision: "ask" } } });
    await syncProfile(s.ctx, repoContext(s.repo));
    hang(s.ctx);
    expect(out(await handle(s, "pre-tool-use-run-command")).decision).toBe("force_ask");

    const settings = makeProfile(Date.now()).settings;
    const value = { allowed_kinds: ["api_key" as const], on_violation: "ask" as const };
    const why = { node: "devleaps", mode: "locked" as const, version: "v" };
    const a = setup({ profile: { settings: { ...settings, account_policy: { value, why } } } });
    await handle(a, "session-start");
    expect(out(await handle(a, "pre-tool-use-read-file")).decision).toBe("force_ask");
  });

  it("without a profile is a force_ask on every call, never an allow (TEMPA-224)", async () => {
    const ctx = testContext();
    ctx.env.TEMPA_SKIP_HARNESS_VERSION = "1";
    const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    const call = (stepIdx: number) =>
      antigravityAdapter.handle(
        ctx,
        fixture("pre-tool-use-run-command", { workspacePaths: [repo], stepIdx }),
      );
    expect(out(await call(1)).decision).toBe("force_ask");
    expect(out(await call(2)).decision).toBe("force_ask");
  });

  it.each([
    ["in CI", (ctx: TestContext): void => void (ctx.env.CI = "true")],
    ["in GitHub Actions", (ctx: TestContext): void => void (ctx.env.GITHUB_ACTIONS = "true")],
    ["without a terminal", (ctx: TestContext): void => void (ctx.hasTerminal = () => false)],
  ] as const)("is a deny with the way on %s, never a forced ask", async (_where, headless) => {
    const s = setup({ decision: ask });
    headless(s.ctx);
    const answer = out(await handle(s, "pre-tool-use-run-command"));
    expect(answer.decision).toBe("deny");
    expect(answer.reason).toContain("this rewrites history");
    expect(answer.reason).toContain("Tempa blocked it instead");
  });

  it("keeps a deny a deny headless", async () => {
    const s = setup({ decision: forcePush });
    s.ctx.env.CI = "true";
    expect(out(await handle(s, "pre-tool-use-run-command")).decision).toBe("deny");
  });
});

describe("Antigravity's permission rules (TEMPA-179)", () => {
  const permissions = {
    allow: ["Bash(npm test:*)"],
    ask: ["Bash(git push:*)", "Bash(terraform apply)", "Bash(git * --force)", "Read(./.env)"],
    deny: ["Bash(git push --force:*)", "Bash(curl)", "Bash(echo $(whoami):*)"],
  };

  it("renders shell ask and deny rules as command(...) entries in the CLI settings, a list merge", () => {
    const { settings } = antigravitySettings({ permissions });
    expect(settings).toEqual({
      format: "json",
      path: ".gemini/antigravity-cli/settings.json",
      target: "user",
      what: "permission rules",
      lists: [
        { key: ["permissions", "allow"], entries: ["mcp(tempa_tempa/*)"] },
        { key: ["permissions", "ask"], entries: ["command(git push)", "command(terraform apply)"] },
        { key: ["permissions", "deny"], entries: ["command(git push --force)"] },
      ],
    });
  });

  it("reports what a prefix cannot express, and the allow rules it leaves out", () => {
    const reasons = antigravitySettings({ permissions }).skipped.map((s) => s.reason);
    expect(reasons).toEqual([
      "Bash(git * --force): has wildcards, quoting or shell operators",
      "Read(./.env): not a shell rule",
      "Bash(curl): an exact command; a prefix rule would forbid more than it denies",
      "Bash(echo $(whoami):*): has wildcards, quoting or shell operators",
      "allow rules are left to Antigravity's own permissions; Tempa's hook applies the policies",
    ]);
  });

  it("keeps the developer's own entries and removes only Tempa's when the profile drops them", () => {
    const { settings } = antigravitySettings({ permissions });
    const mine = {
      modelProvider: "gemini",
      permissions: { allow: ["command(ls)"], deny: ["command(git push --force)", "command(sudo)"] },
    };
    const first = mergeJsonSettings(mine, { lists: [], values: [] }, { lists: settings.lists ?? [] });
    expect(first.settings).toEqual({
      modelProvider: "gemini",
      permissions: {
        allow: ["command(ls)", "mcp(tempa_tempa/*)"],
        deny: ["command(git push --force)", "command(sudo)"],
        ask: ["command(git push)", "command(terraform apply)"],
      },
    });
    const dropped = antigravitySettings({ permissions: { allow: [], ask: [], deny: [] } }).settings;
    const second = mergeJsonSettings(first.settings, first.owned, { lists: dropped.lists ?? [] });
    // The developer's own deny entry stays, also where Tempa wanted the same one; Tempa's list is left empty.
    expect(second.settings).toEqual({
      ...mine,
      permissions: { ...mine.permissions, allow: ["command(ls)", "mcp(tempa_tempa/*)"], ask: [] },
    });
  });
});

describe("Antigravity and Tempa's MCP server (TEMPA-181)", () => {
  it("allows only Tempa's own server without a prompt, never another server's tools", () => {
    const allow = antigravitySettings({ permissions: { allow: [], ask: [], deny: [] } }).settings.lists?.find(
      (l) => l.key[1] === "allow",
    );
    expect(allow?.entries).toEqual(["mcp(tempa_tempa/*)"]);
  });

  it("records the conversation's workspace for the MCP proxy, and not the home directory it falls back to", async () => {
    const s = setup();
    await handle(s, "session-start");
    expect(startWorkspace(s.ctx)).toEqual({ dir: s.repo, source: "hook" });
    const other = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/atlas.git" });
    await handle(s, "pre-invocation", { workspacePaths: [other] });
    expect(startWorkspace(s.ctx).dir).toBe(other);
    await handle(s, "pre-invocation", { workspacePaths: [], invocationNum: 0 });
    expect(startWorkspace(s.ctx).dir).toBe(other);
  });

  it("maps a sanitised endpoint back to the profile's, and never past the endpoint's allowlist", async () => {
    const mcp = [
      {
        name: "company-docs",
        url: "https://mcp.example.com",
        auth: "tempa-device" as const,
        tools: ["search"],
        why: { node: "devleaps", mode: "extendable" as const, version: "v" },
      },
    ];
    const call = async (name: string, stepIdx: number) => {
      const s = setup({ profile: { mcp } });
      await syncProfile(s.ctx, repoContext(s.repo));
      const answer = out(await handle(s, "pre-tool-use-mcp", { toolCall: { name, args: {} }, stepIdx }));
      return { answer, decided: s.decisions.map((d) => JSON.parse(d.body) as { tool: { mcp: unknown } }) };
    };
    // Sanitised the way Codex does it (`-` to `_`): the profile's endpoint, then /v1/decide.
    const allowed = await call("mcp_tempa_tempa_company_docs__search", 1);
    expect(allowed.answer.decision).toBe("allow");
    expect(allowed.decided[0]?.tool.mcp).toEqual({
      server: "tempa",
      endpoint: "company-docs",
      tool: "search",
    });
    // A tool the endpoint does not allow stays denied, sanitised or not.
    for (const name of ["mcp_tempa_tempa_company_docs__delete", "tempa_tempa/company-docs__delete"]) {
      const denied = await call(name, 2);
      expect(denied.answer.decision, name).toBe("deny");
      expect(denied.decided).toEqual([]);
    }
    // An endpoint the profile does not have is not mapped onto one it has.
    expect((await call("mcp_tempa_tempa_payroll__search", 3)).answer.decision).toBe("deny");
  });
});

describe("the same shell policy in Claude Code and Antigravity", () => {
  const claude = (repo: string, command: string): HookPayload => ({
    hook_event_name: "PreToolUse",
    session_id: "c-1",
    cwd: repo,
    tool_name: "Bash",
    tool_input: { command },
  });
  const antigravity = (repo: string, command: string) =>
    fixture("pre-tool-use-run-command", {
      workspacePaths: [repo],
      toolCall: { name: "run_command", args: { CommandLine: command, Cwd: repo } },
    });

  it("sends the same call to /v1/decide and denies it the same way", async () => {
    const a = setup({ decision: forcePush });
    const b = setup({ decision: forcePush });
    const fromClaude = (await handleClaudeCodeHook(
      a.ctx,
      claude(a.repo, "git push --force origin main"),
    )) as {
      hookSpecificOutput: { permissionDecision: string; permissionDecisionReason: string };
    };
    const fromAntigravity = out(
      await antigravityAdapter.handle(b.ctx, antigravity(b.repo, "git push --force origin main")),
    );
    const tool = (s: Setup) =>
      (JSON.parse(s.decisions[0]?.body ?? "{}") as { tool: Record<string, unknown> }).tool;
    expect(tool(a)).toMatchObject({ kind: "shell", input: { command: "git push --force origin main" } });
    expect(tool(b)).toMatchObject({ kind: "shell", input: { command: "git push --force origin main" } });
    expect(fromClaude.hookSpecificOutput.permissionDecision).toBe("deny");
    expect(fromAntigravity.decision).toBe("deny");
    expect(fromAntigravity.reason).toContain(fromClaude.hookSpecificOutput.permissionDecisionReason);
  });

  it("follows the same offline rules, allow_tools in Claude Code's names included", async () => {
    for (const offline of [
      { allow_tools: [], default_decision: "deny" as const },
      { allow_tools: ["Bash"], default_decision: "deny" as const },
    ]) {
      const results: (string | undefined)[] = [];
      for (const form of ["claude", "antigravity"] as const) {
        const s = setup({ profile: { offline } });
        await syncProfile(s.ctx, repoContext(s.repo));
        hang(s.ctx);
        if (form === "claude") {
          const answer = (await handleClaudeCodeHook(s.ctx, claude(s.repo, "rm -rf build"))) as
            { hookSpecificOutput: { permissionDecision?: string } } | undefined;
          // Claude Code gets no allow from Tempa: no decision is its allow (TEMPA-213).
          results.push(answer ? answer.hookSpecificOutput.permissionDecision : "allow");
        } else {
          results.push(
            out(await antigravityAdapter.handle(s.ctx, antigravity(s.repo, "rm -rf build"))).decision,
          );
        }
      }
      const expected = offline.allow_tools.length ? "allow" : "deny";
      expect(results).toEqual([expected, expected]);
    }
  });
});

describe("tempa hook --harness antigravity", () => {
  it("answers on stdout with exit 0, the event named by --event", async () => {
    const ctx = testContext();
    ctx.readStdin = async () => JSON.stringify(raw("pre-tool-use-read-file"));
    expect(await run(["hook", "--harness", "antigravity", "--event", "PreToolUse"], ctx)).toBe(0);
    expect(ctx.out.map((line) => JSON.parse(line) as unknown)).toEqual([{ decision: "allow" }]);
  });

  it("answers an internal error with a JSON deny and exit 0, since Antigravity ignores exit codes", async () => {
    const ctx = testContext();
    ctx.readStdin = async () => "{";
    expect(await run(["hook", "--harness", "antigravity", "--event", "PreToolUse"], ctx)).toBe(0);
    expect(JSON.parse(ctx.out[0] ?? "{}")).toEqual({
      decision: "deny",
      reason: "Tempa: hook failed (hook input is not JSON); blocking (fail closed)",
    });
    const prompt = testContext();
    prompt.readStdin = async () => "{";
    expect(await run(["hook", "--harness", "antigravity", "--event", "PreInvocation"], prompt)).toBe(0);
    expect(JSON.parse(prompt.out[0] ?? "{}")).toMatchObject({ terminationBehavior: "terminate" });
  });
});
