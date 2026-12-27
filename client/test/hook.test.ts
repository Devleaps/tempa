import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { Decision, Profile } from "../src/generated/index.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { parsePayload, toEvent } from "../src/harness/claude-code.js";
import { handleClaudeCodeHook, inClaudeCode } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import { installationId } from "../src/installation.js";
import { repoContext, syncProfile } from "../src/sync.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

function fixture(name: string, overrides: Partial<HookPayload> = {}): HookPayload {
  const raw = JSON.parse(
    readFileSync(new URL(`./fixtures/claude-code/${name}.json`, import.meta.url), "utf8"),
  ) as HookPayload;
  return { ...raw, ...overrides };
}

interface Setup {
  ctx: TestContext;
  cp: FakeControlPlane;
  repo: string;
  decisions: FakeRequest[];
}

function setup(
  options: { decision?: Decision | (() => Decision); profile?: Partial<Profile>; login?: boolean } = {},
): Setup {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const decisions: FakeRequest[] = [];
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, options.profile) });
  cp.extra["POST /v1/decide"] = (req) => {
    decisions.push(req);
    const d = typeof options.decision === "function" ? options.decision() : options.decision;
    return { json: d ?? allow };
  };
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  ctx.fetch = cp.fetch;
  if (options.login !== false) seedLogin(ctx, cp);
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

function bash(repo: string, command = "make test"): HookPayload {
  return fixture("pre-tool-use-bash", { cwd: repo, tool_input: { command, description: "x" } });
}

const unreachable = () => Promise.reject(new TypeError("fetch failed", { cause: { code: "ECONNREFUSED" } }));

describe("Claude Code adapter", () => {
  it("maps every recorded payload to a Tempa event", () => {
    const ctx = {
      harnessVersion: "2.1.302",
      repo: "github.com/devleaps/shop",
      now: Date.parse("2026-10-17T12:00:00Z"),
    };
    const types = {
      "session-start": "session.start",
      "user-prompt-submit": "prompt.submit",
      "pre-tool-use-bash": "tool.pre",
      "post-tool-use-bash": "tool.post",
      stop: "turn.stop",
      "session-end": "session.end",
    };
    for (const [name, type] of Object.entries(types)) {
      const e = toEvent(fixture(name), ctx);
      expect(e).toMatchObject({
        type,
        harness: "claude-code",
        harness_version: "2.1.302",
        session_id: "648de171-c7ef-41fa-b92d-69dbac186473",
        cwd: "/home/dev/project",
        repo: "github.com/devleaps/shop",
        timestamp: "2026-10-17T12:00:00.000Z",
      });
    }
    expect(toEvent(fixture("pre-tool-use-bash"), ctx).tool).toEqual({
      name: "Bash",
      kind: "shell",
      input: { command: "echo hi", description: "Print hi" },
    });
    const mcp = {
      ...fixture("pre-tool-use-bash"),
      tool_name: "mcp__tempa__company-docs__search",
      tool_input: {},
    };
    expect(toEvent(mcp, ctx).tool).toEqual({
      name: "mcp__tempa__company-docs__search",
      kind: "mcp",
      mcp: { server: "tempa", endpoint: "company-docs", tool: "search" },
      input: {},
    });
    const edit = { ...fixture("pre-tool-use-bash"), tool_name: "Edit", tool_input: { file_path: "a.py" } };
    expect(toEvent(edit, ctx).tool).toEqual({ name: "Edit", kind: "edit", input: { file_path: "a.py" } });
    expect(toEvent(fixture("post-tool-use-bash"), ctx).tool?.response).toBeNull();
    expect(
      toEvent(fixture("post-tool-use-bash"), { ...ctx, captureToolResponse: true }).tool?.response,
    ).toMatchObject({ stdout: "hi" });
    expect(toEvent(fixture("user-prompt-submit"), ctx).prompt).toBeNull();
    expect(toEvent(fixture("user-prompt-submit"), { ...ctx, capturePrompt: true }).prompt).toContain(
      "echo hi",
    );
    expect(toEvent(fixture("session-end"), ctx).reason).toBe("other");
  });

  it("rejects payloads without the basics", () => {
    expect(() => parsePayload("not json")).toThrow(/not JSON/);
    expect(() => parsePayload('{"session_id":"s","cwd":"/"}')).toThrow(/hook_event_name/);
  });
});

describe("PreToolUse", () => {
  it("lets read-only tools through locally in under 30 ms", async () => {
    const { ctx, cp, repo } = setup();
    const calls = cp.calls.length;
    const t = performance.now();
    const out = await handleClaudeCodeHook(
      ctx,
      fixture("pre-tool-use-bash", { cwd: repo, tool_name: "Read", tool_input: { file_path: "x" } }),
    );
    expect(performance.now() - t).toBeLessThan(30);
    expect(out).toBeUndefined(); // no objection: Claude Code's own permissions decide (TEMPA-213)
    expect(cp.calls.length).toBe(calls);
  });

  it("asks /v1/decide for other tools and maps each decision", async () => {
    const cases: [Decision, unknown][] = [
      [
        {
          decision: "deny",
          reason: "force pushes are blocked",
          guidance: "Open a PR instead.",
          policy_ids: ["universal/git"],
          bundle_version: "v1",
        },
        {
          hookSpecificOutput: {
            hookEventName: "PreToolUse",
            permissionDecision: "deny",
            // No exception can waive universal/git, and there is no profile or cached web app here (TEMPA-259).
            permissionDecisionReason:
              "Tempa (universal/git): force pushes are blocked\nQuestions? Ask your Tempa admins.",
            additionalContext: "Open a PR instead.",
          },
        },
      ],
      [
        { decision: "ask", reason: "unknown command", guidance: null, policy_ids: [], bundle_version: "v1" },
        {
          hookSpecificOutput: {
            hookEventName: "PreToolUse",
            permissionDecision: "ask",
            permissionDecisionReason: "Tempa: unknown command\nQuestions? Ask your Tempa admins.",
          },
        },
      ],
      [
        {
          decision: "guidance",
          reason: null,
          guidance: "Use uv run pytest.",
          policy_ids: ["python_uv/pytest"],
          bundle_version: "v1",
        },
        // Guidance reaches the model; the call is left to Claude Code's own permissions (TEMPA-213).
        { hookSpecificOutput: { hookEventName: "PreToolUse", additionalContext: "Use uv run pytest." } },
      ],
      [
        {
          decision: "allow",
          reason: "safe",
          guidance: null,
          policy_ids: ["universal/ls"],
          bundle_version: "v1",
        },
        undefined, // no decision: Claude Code's own permissions decide (TEMPA-213)
      ],
      [{ decision: "defer", reason: null, guidance: null, policy_ids: [], bundle_version: "v1" }, undefined],
      [
        {
          decision: "defer",
          reason: null,
          guidance: "Run the formatter after editing.",
          policy_ids: [],
          bundle_version: "v1",
        },
        {
          hookSpecificOutput: {
            hookEventName: "PreToolUse",
            additionalContext: "Run the formatter after editing.",
          },
        },
      ],
    ];
    for (const [decision, expected] of cases) {
      const { ctx, repo, decisions } = setup({ decision });
      expect(await handleClaudeCodeHook(ctx, bash(repo))).toEqual(expected);
      const body = JSON.parse(decisions[0]?.body ?? "{}");
      expect(body).toMatchObject({
        type: "tool.pre",
        harness: "claude-code",
        session_id: "648de171-c7ef-41fa-b92d-69dbac186473",
        repo: "github.com/devleaps/shop",
        tool: { name: "Bash", input: { command: "make test" } },
      });
      expect(decisions[0]?.headers.get("authorization")).toBe("Bearer at-1");
    }
  });

  describe("a policy's deny (TEMPA-259)", () => {
    const decision: Decision = {
      decision: "deny",
      reason: "uv pip is not allowed in /Users/someone/project",
      guidance: null,
      policy_ids: ["python_uv"],
      bundle_version: "v1",
    };
    const node = { id: "team-platform", path: "devleaps.team-platform", kind: "team" as const };

    async function denied(logToolDetails: boolean) {
      const telemetry = { ...makeProfile(Date.now()).telemetry, log_tool_details: logToolDetails };
      const s = setup({ decision, profile: { node, telemetry } });
      await syncProfile(s.ctx, repoContext(s.repo)); // caches the profile and the endpoint's discovery document
      const out = (await handleClaudeCodeHook(s.ctx, bash(s.repo, "uv pip install x"))) as {
        hookSpecificOutput: { permissionDecisionReason: string };
      };
      const logged = readSpool(s.ctx)
        .flatMap((f) => f.records)
        .find((r) => r.event === "policy.decision");
      return { ...s, out, logged: logged?.attributes as Record<string, unknown> | undefined };
    }

    it("says where to ask for an exception and who decides", async () => {
      const { cp, out } = await denied(false);
      expect(out.hookSpecificOutput.permissionDecisionReason).toBe(
        "Tempa (python_uv): uv pip is not allowed in /Users/someone/project\n" +
          `Blocks legitimate work? Ask for an exception at ${cp.endpoint}/me/decisions ` +
          "(the Tempa admins of team-platform decide).",
      );
    });

    it("logs no reason unless the repo's profile turns on tool details", async () => {
      const { logged } = await denied(false);
      expect(logged).toMatchObject({ decision: "deny", policy_ids: ["python_uv"] });
      expect(logged).not.toHaveProperty("decision_reason");
    });

    it("logs the reason without paths when the repo's profile turns on tool details", async () => {
      const { logged } = await denied(true);
      expect(logged).toMatchObject({ decision: "deny", decision_reason: "uv pip is not allowed in …" });
    });
  });

  describe("an ask's signature for the asks report (#679)", () => {
    const ask: Decision = {
      decision: "ask",
      reason: "gh api can change GitHub",
      guidance: null,
      policy_ids: ["github"],
      bundle_version: "v1",
    };

    async function logged(command: string, decision: Decision = ask) {
      const s = setup({ decision });
      await syncProfile(s.ctx, repoContext(s.repo));
      await handleClaudeCodeHook(s.ctx, bash(s.repo, command));
      const record = readSpool(s.ctx)
        .flatMap((f) => f.records)
        .find((r) => r.event === "policy.decision");
      return record?.attributes as Record<string, unknown> | undefined;
    }

    it("carries the command's shape and the tool call's id, never the command", async () => {
      const attributes = await logged("gh api repos/acme-example/billing --method DELETE -f token=s3cret");
      expect(attributes).toMatchObject({
        decision: "ask",
        policy_ids: ["github"],
        tool_name: "Bash",
        command_shape: "gh api",
        tool_use_id: "toolu_012ELeQjaAy9QyXmaK9E7nfk",
      });
      const sent = JSON.stringify(attributes);
      for (const secret of ["acme-example", "DELETE", "s3cret", "repos/"]) expect(sent).not.toContain(secret);
    });

    it("names a path by its class", async () => {
      expect((await logged("cat ~/.aws/credentials"))?.command_shape).toBe("cat path:home");
    });

    it("is not added to an allow or a deny", async () => {
      const deny: Decision = { ...ask, decision: "deny" };
      const attributes = await logged("gh api user", deny);
      expect(attributes).not.toHaveProperty("command_shape");
      expect(attributes).not.toHaveProperty("tool_use_id");
    });
  });

  it("uses the cached profile's offline rules when /v1/decide times out", async () => {
    const { ctx, repo } = setup({
      profile: { offline: { allow_tools: ["Read", "Edit"], default_decision: "ask" } },
    });
    await syncProfile(ctx, repoContext(repo));
    ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "50";
    const online = ctx.fetch;
    ctx.fetch = (input, init) =>
      input.includes("/v1/decide")
        ? new Promise((_, reject) =>
            init?.signal?.addEventListener("abort", () => reject(init.signal?.reason)),
          )
        : online(input, init);
    const t = Date.now();
    const out = await handleClaudeCodeHook(ctx, bash(repo));
    expect(Date.now() - t).toBeLessThan(1000);
    expect(out).toEqual({
      hookSpecificOutput: {
        hookEventName: "PreToolUse",
        permissionDecision: "ask",
        permissionDecisionReason:
          "Tempa control plane unreachable; offline rules of cached profile 3f2c1a9: confirm Bash",
      },
    });
    const edit = await handleClaudeCodeHook(
      ctx,
      fixture("pre-tool-use-bash", { cwd: repo, tool_name: "Edit", tool_input: {} }),
    );
    expect(edit).toBeUndefined(); // allowed offline: Claude Code's own permissions decide (TEMPA-213)
    const records = readSpool(ctx)
      .flatMap((f) => f.records)
      .filter((r) => r.event.startsWith("session."));
    expect(records.map((r) => r.event)).toEqual(["session.offline_cached"]);
  });

  it("over the rate limit (429) uses the offline rules, never blocks, and skips decide for Retry-After", async () => {
    const { ctx, cp, repo, decisions } = setup({
      profile: { offline: { allow_tools: ["Edit"], default_decision: "allow" } },
    });
    await syncProfile(ctx, repoContext(repo));
    cp.extra["POST /v1/decide"] = (req) => {
      decisions.push(req);
      return {
        status: 429,
        json: {
          detail: "Too many requests: the decide_device limit for this device is used up, retry in 30 s",
        },
        headers: { "Retry-After": "30" },
      };
    };
    const sources = () =>
      readSpool(ctx)
        .flatMap((f) => f.records)
        .filter((r) => r.event === "policy.decision")
        .map((r) => r.attributes as Record<string, unknown>)
        .map((a) => `${String(a.decision)}/${String(a.source)}`);

    // The offline default allows: no decision, Claude Code's own permissions decide (TEMPA-213).
    expect(await handleClaudeCodeHook(ctx, bash(repo))).toBeUndefined();
    expect(sources()).toEqual(["allow/offline"]);
    expect(decisions).toHaveLength(1);

    // Within Retry-After the hook does not ask again, before or after the tool.
    ctx.clock.now += 10_000;
    expect(await handleClaudeCodeHook(ctx, bash(repo, "make lint"))).toBeUndefined();
    expect(
      await handleClaudeCodeHook(
        ctx,
        fixture("post-tool-use-bash", { cwd: repo, session_id: bash(repo).session_id }),
      ),
    ).toBeUndefined();
    expect(decisions).toHaveLength(1);

    // Afterwards it asks the control plane again; another session was never held back.
    ctx.clock.now += 21_000;
    cp.extra["POST /v1/decide"] = (req) => {
      decisions.push(req);
      return { json: allow };
    };
    expect(await handleClaudeCodeHook(ctx, bash(repo))).toBeUndefined();
    expect(sources()).toEqual(["allow/offline", "allow/offline", "allow/remote"]);
    expect(decisions).toHaveLength(2);
  });

  it("in a suspended organisation (403) follows the cached profile's offline rules, never blocks", async () => {
    const { ctx, cp, repo } = setup({
      profile: { offline: { allow_tools: ["Edit"], default_decision: "allow" } },
    });
    await syncProfile(ctx, repoContext(repo));
    const suspended = () => ({
      status: 403,
      json: { detail: "This Tempa organisation is suspended. Ask your Tempa administrator." },
    });
    cp.extra["POST /v1/decide"] = suspended;
    cp.extra["GET /v1/profile"] = suspended;
    const out = await handleClaudeCodeHook(ctx, bash(repo));
    // The offline default allows: no decision, Claude Code's own permissions decide (TEMPA-213).
    expect(out).toBeUndefined();
    const offline = readSpool(ctx)
      .flatMap((f) => f.records)
      .find((r) => r.event === "policy.decision");
    expect(offline?.attributes).toMatchObject({ decision: "allow", source: "offline" });
    // After the tool: no guidance, no error.
    expect(
      await handleClaudeCodeHook(
        ctx,
        fixture("post-tool-use-bash", { cwd: repo, session_id: bash(repo).session_id }),
      ),
    ).toBeUndefined();
    // The profile refresh keeps the cache.
    ctx.clock.now += 3600_000;
    const synced = await syncProfile(ctx, repoContext(repo), { maxAgeMs: 60_000 });
    expect(synced.source).toBe("cache");
    expect(synced.remoteError?.message).toContain("organisation is suspended");
  });

  it("over the rate limit with a strict profile follows its offline default, like a timeout", async () => {
    const { ctx, cp, repo } = setup({
      profile: { offline: { allow_tools: ["Edit"], default_decision: "ask" } },
    });
    await syncProfile(ctx, repoContext(repo));
    cp.extra["POST /v1/decide"] = () => ({ status: 429, json: { detail: "slow down" } });
    const out = await handleClaudeCodeHook(ctx, bash(repo));
    expect(out).toEqual({
      hookSpecificOutput: {
        hookEventName: "PreToolUse",
        permissionDecision: "ask",
        permissionDecisionReason:
          "Tempa rate limit reached; offline rules of cached profile 3f2c1a9: confirm Bash",
      },
    });
    const edit = await handleClaudeCodeHook(
      ctx,
      fixture("pre-tool-use-bash", { cwd: repo, tool_name: "Edit", tool_input: {} }),
    );
    expect(edit).toBeUndefined(); // allowed offline: Claude Code's own permissions decide (TEMPA-213)
  });

  it("says a control plane refused the request (422, 400) or failed (5xx), not that it is unreachable", async () => {
    const { ctx, cp, repo } = setup({
      profile: { offline: { allow_tools: [], default_decision: "ask" } },
    });
    await syncProfile(ctx, repoContext(repo));
    const reason = (out: unknown) =>
      (out as { hookSpecificOutput: { permissionDecisionReason: string } }).hookSpecificOutput
        .permissionDecisionReason;
    // An older control plane does not know a field the CLI sends (TEMPA-195: `tool.kind`).
    const validation = { detail: [{ type: "extra_forbidden", loc: ["body", "tool", "kind"] }] };
    for (const status of [422, 400]) {
      cp.extra["POST /v1/decide"] = () => ({ status, json: validation });
      expect(reason(await handleClaudeCodeHook(ctx, bash(repo)))).toBe(
        "Tempa control plane rejected the decision request (it may be older than this CLI); " +
          "offline rules of cached profile 3f2c1a9: confirm Bash",
      );
    }
    cp.extra["POST /v1/decide"] = () => ({ status: 500, json: { detail: "boom" } });
    expect(reason(await handleClaudeCodeHook(ctx, bash(repo)))).toBe(
      "Tempa control plane failed on the decision request; offline rules of cached profile 3f2c1a9: confirm Bash",
    );
  });

  it("without a cache, says a refused request was refused", async () => {
    const { ctx, cp, repo } = setup();
    cp.extra["GET /v1/profile"] = () => ({ status: 503, json: { detail: "down" } });
    cp.extra["POST /v1/decide"] = () => ({ status: 422, json: { detail: [] } });
    const out = (await handleClaudeCodeHook(ctx, bash(repo))) as {
      hookSpecificOutput: Record<string, string>;
    };
    // A login that never had a profile: shell is denied (TEMPA-224).
    expect(out.hookSpecificOutput.permissionDecision).toBe("deny");
    expect(out.hookSpecificOutput.permissionDecisionReason).toMatch(
      /^Tempa control plane rejected the decision request \(it may be older than this CLI\), no profile cached: /,
    );
  });

  it("without a cache: never allows, and spools offline_no_profile once per session (TEMPA-224)", async () => {
    const { ctx, repo } = setup();
    ctx.fetch = unreachable;
    const decision = async (payload: HookPayload) =>
      ((await handleClaudeCodeHook(ctx, payload)) as { hookSpecificOutput: Record<string, string> })
        .hookSpecificOutput;
    const first = await decision(bash(repo));
    expect(first.permissionDecision).toBe("deny");
    expect(first.permissionDecisionReason).toBe(
      "Tempa control plane unreachable, no profile cached: this login never had a profile, so shell commands " +
        "are blocked. Run 'tempa sync' when the control plane is reachable again ('tempa doctor' says what is wrong).",
    );
    expect((await decision(bash(repo, "ls"))).permissionDecision).toBe("deny");
    const edit = fixture("pre-tool-use-bash", {
      cwd: repo,
      tool_name: "Edit",
      tool_input: { file_path: "a" },
    });
    expect((await decision(edit)).permissionDecision).toBe("ask");
    expect((await decision(edit)).permissionDecision).toBe("ask");
    // another session is recorded too
    expect((await decision({ ...bash(repo), session_id: "other-session" })).permissionDecision).toBe("deny");
    const records = readSpool(ctx)
      .flatMap((f) => f.records)
      .filter((r) => r.event.startsWith("session."));
    expect(records.map((r) => [r.event, r.session_id])).toEqual([
      ["session.offline_no_profile", "648de171-c7ef-41fa-b92d-69dbac186473"],
      ["session.offline_no_profile", "other-session"],
    ]);
    expect(records[0]).toMatchObject({ repo: "github.com/devleaps/shop" });
  });

  it("treats a missing login like an unreachable control plane", async () => {
    const { ctx, repo } = setup({ login: false });
    const out = (await handleClaudeCodeHook(ctx, bash(repo))) as {
      hookSpecificOutput: Record<string, string>;
    };
    expect(out.hookSpecificOutput.permissionDecision).toBe("ask");
    expect(out.hookSpecificOutput.permissionDecisionReason).toMatch(
      /^Tempa control plane unreachable, no profile cached: Tempa asks before every such call/,
    );
  });

  it("denies MCP servers other than tempa, and endpoints or tools outside the profile", async () => {
    const { ctx, repo, decisions } = setup({
      profile: {
        policies: { bundles: [], default_decision: "ask", allow_external_mcp: false },
        mcp: [
          {
            name: "company-docs",
            url: "https://x",
            auth: "tempa-device",
            tools: ["search"],
            why: { node: "devleaps", mode: "open", version: "v" },
          },
        ],
      },
    });
    const mcp = (tool_name: string) => fixture("pre-tool-use-bash", { cwd: repo, tool_name, tool_input: {} });
    const reason = async (name: string) =>
      (
        (await handleClaudeCodeHook(ctx, mcp(name))) as
          { hookSpecificOutput: Record<string, string> } | undefined
      )?.hookSpecificOutput;

    await syncProfile(ctx, repoContext(repo));
    expect(await reason("mcp__github__create_issue")).toMatchObject({
      permissionDecision: "deny",
      permissionDecisionReason: expect.stringContaining("'github' is not allowed"),
    });
    expect(decisions).toHaveLength(0);
    expect((await reason("mcp__tempa__payroll__read"))?.permissionDecisionReason).toBe(
      "Tempa: MCP endpoint 'payroll' is not in your profile.",
    );
    expect((await reason("mcp__tempa__company-docs__delete"))?.permissionDecision).toBe("deny");
    // Allowed by the control plane: no decision, Claude Code's own permissions decide (TEMPA-213).
    expect(await reason("mcp__tempa__company-docs__search")).toBeUndefined();
    expect(await reason("mcp__plugin_tempa_tempa__company-docs__search")).toBeUndefined();
    expect(await reason("mcp__tempa__work_item")).toBeUndefined();
    expect(await reason("mcp__tempa__work_step")).toBeUndefined();
    expect(decisions).toHaveLength(4);
  });

  it("leaves other MCP servers to the remote decision when the profile allows them", async () => {
    const { ctx, repo, decisions } = setup({
      profile: { policies: { bundles: [], default_decision: "ask", allow_external_mcp: true } },
    });
    await syncProfile(ctx, repoContext(repo));
    const out = (await handleClaudeCodeHook(
      ctx,
      fixture("pre-tool-use-bash", { cwd: repo, tool_name: "mcp__github__create_issue", tool_input: {} }),
    )) as { hookSpecificOutput: Record<string, string> } | undefined;
    expect(out?.hookSpecificOutput.permissionDecisionReason ?? "").not.toContain("is not allowed");
    expect(decisions).toHaveLength(1);
  });

  it("leaves other MCP servers to the remote decision without a cached profile", async () => {
    const { ctx, repo, decisions } = setup();
    const out = (await handleClaudeCodeHook(
      ctx,
      fixture("pre-tool-use-bash", { cwd: repo, tool_name: "mcp__github__create_issue", tool_input: {} }),
    )) as { hookSpecificOutput: Record<string, string> } | undefined;
    expect(out).toBeUndefined(); // the remote allow: Claude Code's own permissions decide (TEMPA-213)
    expect(decisions).toHaveLength(1);
  });

  it("leaves other MCP servers to the remote decision when the cached profile has expired (#133)", async () => {
    const { ctx, repo, decisions } = setup({
      profile: { policies: { bundles: [], default_decision: "ask", allow_external_mcp: true } },
    });
    await syncProfile(ctx, repoContext(repo));
    ctx.clock.now += 8 * 86_400_000; // past the profile's 7 day validity
    const out = (await handleClaudeCodeHook(
      ctx,
      fixture("pre-tool-use-bash", {
        cwd: repo,
        tool_name: "mcp__claude_ai_Devleaps_Atlas__list_documents",
        tool_input: {},
      }),
    )) as { hookSpecificOutput: Record<string, string> } | undefined;
    expect(out).toBeUndefined(); // the remote allow: Claude Code's own permissions decide (TEMPA-213)
    expect(decisions).toHaveLength(1);
  });
});

describe("UserPromptSubmit", () => {
  it("lets ordinary prompts through", async () => {
    const { ctx, repo, cp } = setup();
    const calls = cp.calls.length;
    expect(await handleClaudeCodeHook(ctx, fixture("user-prompt-submit", { cwd: repo }))).toBeUndefined();
    expect(cp.calls.length).toBe(calls);
  });

  it("blocks a prompt with a secret without echoing it", async () => {
    const { ctx, repo } = setup();
    const out = (await handleClaudeCodeHook(
      ctx,
      fixture("user-prompt-submit", { cwd: repo, prompt: "deploy with AKIAIOSFODNN7EXAMPLE please" }),
    )) as Record<string, unknown>;
    expect(out.decision).toBe("block");
    expect(out.suppressOriginalPrompt).toBe(true);
    expect(out.reason).toContain("an AWS access key");
    expect(out.reason).not.toContain("AKIA");
  });
});

describe("PostToolUse", () => {
  it("passes guidance back as additional context", async () => {
    const { ctx, repo, decisions } = setup({
      decision: {
        decision: "guidance",
        reason: null,
        guidance: "Keep functions under 15 lines.",
        policy_ids: ["universal/lint"],
        bundle_version: "v1",
      },
    });
    const edit = { file_path: join(repo, "app.py"), old_string: "a", new_string: "b" };
    const out = await handleClaudeCodeHook(
      ctx,
      fixture("post-tool-use-bash", { cwd: repo, tool_name: "Edit", tool_input: edit }),
    );
    expect(out).toEqual({
      hookSpecificOutput: {
        hookEventName: "PostToolUse",
        additionalContext: "Keep functions under 15 lines.",
      },
    });
    const body = JSON.parse(decisions[0]?.body ?? "{}");
    expect(body.type).toBe("tool.post");
    expect(body.tool.response).toBeNull();
  });

  it("leaves /v1/decide alone after a tool that is not a file edit, which it only answers with defer", async () => {
    const { ctx, repo, decisions } = setup({
      decision: { decision: "defer", reason: null, guidance: null, policy_ids: [], bundle_version: "v1" },
    });
    expect(await handleClaudeCodeHook(ctx, fixture("post-tool-use-bash", { cwd: repo }))).toBeUndefined();
    expect(decisions).toEqual([]);
  });

  it("stays quiet when the control plane fails", async () => {
    const { ctx, repo } = setup();
    ctx.fetch = unreachable;
    expect(await handleClaudeCodeHook(ctx, fixture("post-tool-use-bash", { cwd: repo }))).toBeUndefined();
  });
});

describe("SessionStart", () => {
  it("syncs, renders and returns a short summary", async () => {
    const { ctx, repo } = setup();
    const out = (await handleClaudeCodeHook(ctx, fixture("session-start", { cwd: repo }))) as {
      hookSpecificOutput: { hookEventName: string; additionalContext: string };
      systemMessage?: string;
    };
    expect(out.hookSpecificOutput.hookEventName).toBe("SessionStart");
    const text = out.hookSpecificOutput.additionalContext;
    expect(text).toContain("Tempa profile for devleaps.opco-nl.team-platform (Devleaps), config 3f2c1a9");
    expect(text).toContain("Denied: Bash(terraform apply:*)");
    expect(text).toContain("- python-fastapi:");
    expect(text).toContain("tempa-tdd-workflow: Test first");
    expect(text).toContain("company-docs");
    expect(text.length).toBeLessThan(6000);
    // The developer is told what the first profile for the repo holds (TEMPA-213).
    expect(out.systemMessage).toBe(
      "Tempa: first profile for github.com/devleaps/shop: 2 permission rules, 1 policy bundle, 1 skill, " +
        "0 commands and agents, 1 MCP endpoint.",
    );
    expect(existsSync(join(repo, ".claude/rules/tempa-python-fastapi.md"))).toBe(true);
  });

  it("says once which MCP servers the person still has to sign in to, with the link (TEMPA-283)", async () => {
    const atlas = {
      name: "company-docs",
      description: "Atlas",
      url: "https://atlas.example.test/mcp",
      auth: "per-user" as const,
      tools: null,
      why: { node: "devleaps", mode: "extendable" as const, version: "v" },
    };
    const { ctx, cp, repo } = setup({ profile: { mcp: [atlas] } });
    const link = "https://tempa.example.test/me/servers?connect=company-docs";
    cp.extra["GET /v1/me/connections"] = () => ({
      json: {
        connections: [
          {
            endpoint: "company-docs",
            description: "Atlas",
            status: "not_connected",
            in_profile: true,
            connect_url: link,
          },
        ],
      },
    });
    const out = (await handleClaudeCodeHook(ctx, fixture("session-start", { cwd: repo }))) as {
      systemMessage?: string;
    };
    expect(out.systemMessage).toContain(
      `Tempa: Atlas (company-docs) is not connected for you yet. Open ${link}`,
    );
    // Without a per-user endpoint nothing is asked.
    const plain = setup();
    let asked = false;
    plain.cp.extra["GET /v1/me/connections"] = () => {
      asked = true;
      return { json: { connections: [] } };
    };
    await handleClaudeCodeHook(plain.ctx, fixture("session-start", { cwd: plain.repo }));
    expect(asked).toBe(false);
  });

  it("says other MCP servers are blocked only when the profile blocks them (#133)", async () => {
    const summary = async (allow_external_mcp: boolean) => {
      const { ctx, repo } = setup({
        profile: { policies: { bundles: [], default_decision: "ask", allow_external_mcp } },
      });
      const out = (await handleClaudeCodeHook(ctx, fixture("session-start", { cwd: repo }))) as {
        hookSpecificOutput: { additionalContext: string };
      };
      return out.hookSpecificOutput.additionalContext;
    };
    const allowed = await summary(true);
    expect(allowed).not.toContain("Other MCP servers are blocked by Tempa.");
    expect(allowed).toContain("MCP servers from other providers may be used next to these");
    expect(await summary(false)).toContain("Other MCP servers are blocked by Tempa.");
  });

  it("carries the tenant's plan notice as one line, and nothing when there is none (TEMPA-075)", async () => {
    const summary = async (notice: string | null) => {
      const { ctx, repo } = setup({ profile: { tenant: { id: "devleaps", name: "Devleaps", notice } } });
      const out = (await handleClaudeCodeHook(ctx, fixture("session-start", { cwd: repo }))) as {
        hookSpecificOutput: { additionalContext: string };
        systemMessage?: string;
      };
      expect(out.systemMessage ?? "").not.toContain("plan is over");
      return out.hookSpecificOutput.additionalContext;
    };
    const line =
      "Tempa: this organisation's plan is over one of its limits; nothing changes for this session.";
    const lines = (await summary(line)).split("\n");
    expect(lines[1]).toBe(line);
    expect(lines.filter((l) => l.includes("plan is over"))).toHaveLength(1);
    // Only the first line of a notice, and never a long one.
    const long = (await summary(`first line\nsecond line ${"x".repeat(400)}`)).split("\n");
    expect(long[1]).toBe("first line");
    expect(long.some((l) => l.startsWith("second line"))).toBe(false);
    const capped = (await summary("y".repeat(400))).split("\n")[1] ?? "";
    expect(capped.length).toBeLessThanOrEqual(300);
    expect((await summary(null)).split("\n")[1]).toBe("");
  });

  it("warns when it has to use the cached profile", async () => {
    const { ctx, repo } = setup();
    await handleClaudeCodeHook(ctx, fixture("session-start", { cwd: repo }));
    ctx.clock.now += 3600_000; // past the 15 minute sync interval
    ctx.fetch = unreachable;
    const out = (await handleClaudeCodeHook(ctx, fixture("session-start", { cwd: repo }))) as {
      systemMessage: string;
      hookSpecificOutput: { additionalContext: string };
    };
    expect(out.systemMessage).toMatch(/^Tempa offline: using the cached profile from/);
    expect(out.hookSpecificOutput.additionalContext).toContain("Tempa is offline");
  });

  it("explains the fix when not logged in", async () => {
    const { ctx, repo } = setup({ login: false });
    const out = (await handleClaudeCodeHook(ctx, fixture("session-start", { cwd: repo }))) as {
      systemMessage: string;
    };
    expect(out.systemMessage).toBe(
      "Tempa: Not logged in to Tempa. Run /tempa:login (or 'tempa login' in a terminal).",
    );
  });

  it("points every login fix at /tempa:login", () => {
    expect(inClaudeCode("The login code expired before it was confirmed. Run 'tempa login' again.")).toBe(
      "The login code expired before it was confirmed. Run /tempa:login again (or 'tempa login' in a terminal).",
    );
    expect(inClaudeCode("This device was revoked by an admin.")).toBe("This device was revoked by an admin.");
  });

  it("caps the summary at 10,000 characters", async () => {
    const many = Array.from({ length: 400 }, (_, i) => ({
      name: `rule-${i}`,
      description: "A long description of a standard that keeps going and going",
      content: "x",
      content_hash: "h",
      why: { node: "devleaps", mode: "open" as const, version: "v" },
    }));
    const { ctx, repo } = setup({ profile: { standards: many } });
    const out = (await handleClaudeCodeHook(ctx, fixture("session-start", { cwd: repo }))) as {
      hookSpecificOutput: { additionalContext: string };
    };
    expect(out.hookSpecificOutput.additionalContext.length).toBeLessThanOrEqual(10_000);
    expect(out.hookSpecificOutput.additionalContext).toContain("summary shortened");
  });
});

describe("Stop and SessionEnd", () => {
  it("sends a heartbeat at most every 10 minutes on Stop", async () => {
    const { ctx, cp, repo } = setup();
    await handleClaudeCodeHook(ctx, fixture("stop", { cwd: repo }));
    await handleClaudeCodeHook(ctx, fixture("stop", { cwd: repo }));
    const beats = cp.calls.filter((c) => c.url.pathname === "/v1/heartbeat");
    expect(beats).toHaveLength(1);
    expect(JSON.parse(beats[0]?.body ?? "{}")).toMatchObject({
      harness: "claude-code",
      os: "linux",
      cli_version: expect.any(String),
      installation_id: installationId(ctx),
    });
  });

  it("never touches the network on SessionEnd", async () => {
    const { ctx, cp, repo } = setup();
    await handleClaudeCodeHook(ctx, bash(repo));
    const calls = cp.calls.length;
    expect(await handleClaudeCodeHook(ctx, fixture("session-end", { cwd: repo }))).toBeUndefined();
    expect(cp.calls.length).toBe(calls);
  });
});

describe("tempa hook", () => {
  it("prints exactly one JSON object", async () => {
    const { ctx, repo } = setup({ decision: { ...allow, decision: "deny", reason: "no" } });
    ctx.readStdin = async () => JSON.stringify(bash(repo));
    expect(await run(["hook", "--harness", "claude-code"], ctx)).toBe(0);
    expect(ctx.out).toHaveLength(1);
    expect(JSON.parse(ctx.out[0] as string).hookSpecificOutput.permissionDecision).toBe("deny");
  });

  it("answers an allow with {}, never allow: Claude Code's own permissions decide (TEMPA-213)", async () => {
    const { ctx, repo } = setup();
    ctx.readStdin = async () => JSON.stringify(bash(repo));
    expect(await run(["hook", "--harness", "claude-code"], ctx)).toBe(0);
    // `{}` is an answer with no opinion, which the launcher can pass on if the process crashes at exit.
    expect(ctx.out).toEqual(["{}"]);
  });

  it("answers a prompt it lets through with {}, and an event that is not a gate with nothing", async () => {
    const { ctx, repo } = setup();
    ctx.readStdin = async () =>
      JSON.stringify({ hook_event_name: "UserPromptSubmit", session_id: "s", cwd: repo, prompt: "hello" });
    expect(await run(["hook", "--harness", "claude-code"], ctx)).toBe(0);
    expect(ctx.out).toEqual(["{}"]);
    const after = setup();
    after.ctx.readStdin = async () =>
      JSON.stringify({ hook_event_name: "SessionEnd", session_id: "s", cwd: after.repo });
    expect(await run(["hook", "--harness", "claude-code"], after.ctx)).toBe(0);
    expect(after.ctx.out).toEqual([]);
  });

  it("answers {} for no opinion only for Claude Code: Codex keeps its empty answer", async () => {
    const { ctx, repo } = setup();
    ctx.readStdin = async () => JSON.stringify(bash(repo));
    expect(await run(["hook", "--harness", "codex"], ctx)).toBe(0);
    expect(ctx.out).not.toContain("{}");
  });

  it("fails closed: nothing on stdout, a reason on stderr, exit 2", async () => {
    const { ctx } = setup();
    ctx.readStdin = async () => '{"hookSpecificOutput": not json';
    expect(await run(["hook", "--harness", "claude-code"], ctx)).toBe(2);
    expect(ctx.out).toEqual([]);
    expect(ctx.err[0]).toBe("tempa: hook failed (hook input is not JSON); blocking (fail closed)");
  });

  it("needs --harness claude-code", async () => {
    const { ctx } = setup();
    expect(await run(["hook"], ctx)).toBe(2);
  });

  it("ignores events it does not know", async () => {
    const { ctx } = setup();
    ctx.readStdin = async () =>
      JSON.stringify({ hook_event_name: "Notification", session_id: "s", cwd: "/" });
    expect(await run(["hook", "--harness", "claude-code"], ctx)).toBe(0);
    expect(ctx.out).toEqual([]);
  });
});
