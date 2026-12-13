// The conformance suite every harness adapter must pass (TEMPA-137): the same checks for every supported harness
// in the registry, in each of its payload forms. Only the payload format comes from the harness's kit
// (conformance-kits.ts); every expectation is harness-neutral or derived from the harness's capability matrix.
import { rmSync } from "node:fs";
import { describe, expect, it } from "vitest";

import type { AccountKind } from "../src/account/kind.js";
import { cacheRoot } from "../src/cache.js";
import { run } from "../src/cli.js";
import type { Decision, Profile, ToolKind } from "../src/generated/index.js";
import type { HarnessAdapter, HookOutput } from "../src/harness/adapter.js";
import { HARNESSES, supportedHarnessIds } from "../src/harness/registry.js";
import { TOOL_KINDS } from "../src/harness/tools.js";
import { readSpool } from "../src/hook/state.js";
import { repoContext, syncProfile } from "../src/sync.js";
import type { ConformanceKit, NeutralEvent, Verdict } from "./conformance-kits.js";
import { KITS, toolOfKind } from "./conformance-kits.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const SESSION = "0d6c3e7a-4f1b-4c2a-9e55-1b2c3d4e5f60";
const EVENT_CTX = { harnessVersion: "conformance", repo: "github.com/devleaps/shop", now: Date.now() };
const LIFECYCLE: NeutralEvent[] = [
  { type: "session.start" },
  { type: "prompt.submit", prompt: "run the tests" },
  { type: "tool.pre", tool: "x", input: {} },
  { type: "tool.post", tool: "x", input: {}, response: { ok: true } },
  { type: "turn.stop" },
  { type: "session.end" },
];

const base: Decision = {
  decision: "allow",
  reason: null,
  guidance: null,
  policy_ids: [],
  bundle_version: "v1",
};
const DENY: Decision = {
  ...base,
  decision: "deny",
  reason: "force pushes are blocked",
  guidance: "Open a PR instead.",
  policy_ids: ["universal/git"],
};

function adapterOf(kit: ConformanceKit): HarnessAdapter {
  const adapter = HARNESSES[kit.harness].adapter;
  if (!adapter) throw new Error(`${kit.harness} has no adapter`);
  return adapter;
}

interface Setup {
  ctx: TestContext;
  cp: FakeControlPlane;
  repo: string;
  decisions: FakeRequest[];
}

function setup(
  kit: ConformanceKit,
  options: { decision?: Decision; profile?: Partial<Profile> } = {},
): Setup {
  const ctx = testContext();
  kit.prepare?.(ctx);
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const decisions: FakeRequest[] = [];
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, options.profile) });
  cp.extra["POST /v1/decide"] = (req) => {
    decisions.push(req);
    return { json: options.decision ?? base };
  };
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  return { ctx, cp, repo, decisions };
}

/** /v1/decide never answers: the hook's budget runs out and the offline rules apply. */
function hang(ctx: TestContext): void {
  const online = ctx.fetch;
  ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "50";
  ctx.fetch = (input, init) =>
    input.includes("/v1/decide")
      ? new Promise((_, reject) => init?.signal?.addEventListener("abort", () => reject(init.signal?.reason)))
      : online(input, init);
}

/** What a harness without ask answers instead of ask (the `ask-as-deny` degrade rule). */
function expectedAsk(kit: ConformanceKit): string {
  return HARNESSES[kit.harness].descriptor.capabilities.ask.level === "native" ? "ask" : "deny";
}

/** An allow as the harness writes it: `allow`, or no decision where its hook output has no allow. */
function expectAllowed(kit: ConformanceKit, verdict: Verdict | undefined): void {
  if (kit.allowIsNoDecision) expect(verdict).toBeUndefined();
  else expect(verdict?.decision).toBe("allow");
}

describe("every supported harness has a conformance kit", () => {
  it("and every kit belongs to a supported harness", () => {
    expect([...new Set(KITS.map((k) => k.harness))].sort()).toEqual(supportedHarnessIds().sort());
  });
});

describe.each(KITS)("conformance: $label", (kit) => {
  const adapter = adapterOf(kit);
  const parse = (e: NeutralEvent, cwd = "/work/project") => {
    const { stdin, event } = kit.payload(e, SESSION, cwd);
    return adapter.parsePayload(stdin, event ? { event } : {});
  };
  const handle = (s: Setup, e: NeutralEvent) => adapter.handle(s.ctx, parse(e, s.repo));
  const shell = (command: string): NeutralEvent => ({
    type: "tool.pre",
    tool: toolOfKind(kit, "shell"),
    input: { command },
  });

  describe("event mapping", () => {
    const events = LIFECYCLE.filter((e) => !(e.type in (kit.unsupportedEvents ?? {})));
    it.each(events.map((e) => [e.type, e] as const))("maps %s", (type, e) => {
      const tool = e.type === "tool.pre" || e.type === "tool.post" ? { tool: toolOfKind(kit, "shell") } : {};
      expect(adapter.toEvent(parse({ ...e, ...tool } as NeutralEvent), EVENT_CTX)).toMatchObject({
        type,
        harness: kit.harness,
        session_id: SESSION,
        cwd: "/work/project",
      });
    });

    const kinds = TOOL_KINDS.filter((k) => !(k in kit.unsupportedKinds));
    it.each(kinds)("puts a %s tool in Tempa's vocabulary", (kind: ToolKind) => {
      const name = toolOfKind(kit, kind);
      const tool = adapter.toEvent(parse({ type: "tool.pre", tool: name, input: {} }), EVENT_CTX)?.tool;
      expect(tool).toMatchObject({ name, kind });
      if (kind === "mcp")
        expect(tool?.mcp).toEqual({ server: "tempa", endpoint: "company-docs", tool: "search" });
    });

    it("lists the kinds it cannot express yet, each with a reason", () => {
      for (const reason of Object.values(kit.unsupportedKinds)) expect(reason).toMatch(/TEMPA-\d+/);
      for (const reason of Object.values(kit.unsupportedEvents ?? {})) expect(reason).toMatch(/TEMPA-\d+/);
      if (kit.allowIsNoDecision) expect(kit.allowIsNoDecision).toMatch(/TEMPA-\d+/);
    });

    it("puts the shell command where policies read it", () => {
      const event = adapter.toEvent(parse(shell("git push --force")), EVENT_CTX);
      expect(event?.tool?.input).toMatchObject({ command: "git push --force" });
    });
  });

  describe("decision mapping, after the harness's degrade rules", () => {
    const pre = (d: Decision) => kit.verdict(adapter.respond(d, "tool.pre"));

    it("denies with the policy's reason and guidance", () => {
      const out = adapter.respond(DENY, "tool.pre");
      expect(kit.verdict(out)).toMatchObject({ decision: "deny" });
      expect(kit.verdict(out)?.reason).toContain("Tempa (universal/git): force pushes are blocked");
      expect(JSON.stringify(out)).toContain("Open a PR instead.");
    });

    it("allows, and allows with guidance the model sees", () => {
      expectAllowed(kit, pre(base));
      const guided = adapter.respond({ ...base, decision: "guidance", guidance: "Use uv run." }, "tool.pre");
      expectAllowed(kit, kit.verdict(guided));
      expect(JSON.stringify(guided)).toContain("Use uv run.");
    });

    it("asks where the harness can, and denies with the way on where it cannot", () => {
      const verdict = pre({ ...DENY, decision: "ask", reason: "this rewrites history" });
      expect(verdict?.decision).toBe(expectedAsk(kit));
      expect(verdict?.reason).toContain("this rewrites history");
      if (verdict?.decision === "deny") expect(verdict.reason).toContain("To go on");
    });

    it("has no opinion on defer", () => {
      expect(pre({ ...base, decision: "defer" })).toBeUndefined();
    });

    it("tells the model after the tool when a policy flags a result", () => {
      expect(JSON.stringify(adapter.respond(DENY, "tool.post"))).toContain("force pushes are blocked");
      expect(adapter.respond(base, "tool.post")).toBeUndefined();
    });
  });

  describe("end to end", () => {
    it("sends the call to /v1/decide in Tempa's vocabulary and blocks what the control plane denies", async () => {
      const s = setup(kit, { decision: DENY });
      const out = await handle(s, shell("git push --force origin main"));
      expect(kit.verdict(out)?.decision).toBe("deny");
      expect(JSON.parse(s.decisions[0]?.body ?? "{}")).toMatchObject({
        type: "tool.pre",
        harness: kit.harness,
        session_id: SESSION,
        repo: "github.com/devleaps/shop",
        tool: { kind: "shell", input: { command: "git push --force origin main" } },
      });
    });

    it("allows read-only tools locally, without the control plane", async () => {
      const s = setup(kit, { decision: DENY });
      const read: NeutralEvent = { type: "tool.pre", tool: toolOfKind(kit, "read"), input: { path: "a" } };
      expectAllowed(kit, kit.verdict(await handle(s, read)));
      expect(s.decisions).toHaveLength(0);
    });

    it("syncs at session start and gives the profile summary to the model", async () => {
      const s = setup(kit);
      expect(kit.context(await handle(s, { type: "session.start" }))).toContain("Tempa profile for");
    });

    it("tags its telemetry events with the harness (TEMPA-136)", async () => {
      const s = setup(kit, { decision: DENY });
      await handle(s, shell("git push --force"));
      const records = readSpool(s.ctx).flatMap((f) => f.records);
      const decision = records.find((r) => r.event === "policy.decision");
      expect(decision?.attributes).toMatchObject({ harness: kit.harness, decision: "deny" });
    });
  });

  describe("offline fallback", () => {
    const offline = async (rules: Profile["offline"], command = "make deploy") => {
      const s = setup(kit, { profile: { offline: rules } });
      await syncProfile(s.ctx, repoContext(s.repo));
      hang(s.ctx);
      return kit.verdict(await handle(s, shell(command)));
    };

    it("applies the cached profile's offline default when /v1/decide does not answer", async () => {
      expect((await offline({ allow_tools: [], default_decision: "deny" }))?.decision).toBe("deny");
      expect((await offline({ allow_tools: [], default_decision: "ask" }))?.decision).toBe(expectedAsk(kit));
    });

    it("honours allow_tools written with Claude Code's names", async () => {
      expectAllowed(kit, await offline({ allow_tools: ["Bash"], default_decision: "deny" }));
    });

    it("without a cached profile never allows: shell on a new login is denied, an edit asks every time (TEMPA-224)", async () => {
      const s = setup(kit);
      s.ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
      expect(kit.verdict(await handle(s, shell("ls")))?.decision).toBe("deny");
      expect(kit.verdict(await handle(s, shell("ls")))?.decision).toBe("deny");
      const edit: NeutralEvent = {
        type: "tool.pre",
        tool: toolOfKind(kit, "edit"),
        input: { file_path: "a" },
      };
      expect(kit.verdict(await handle(s, edit))?.decision).toBe(expectedAsk(kit));
      expect(kit.verdict(await handle(s, edit))?.decision).toBe(expectedAsk(kit));
    });
  });

  describe("fail mode closed (TEMPA-294)", () => {
    const CLOSED: Partial<Profile> = {
      settings: { fail_mode: { value: "closed", why: { node: "devleaps", mode: "locked", version: "v1" } } },
      offline: { allow_tools: ["Read"], default_decision: "deny" },
    };
    const edit: NeutralEvent = { type: "tool.pre", tool: toolOfKind(kit, "edit"), input: { file_path: "a" } };
    const read: NeutralEvent = { type: "tool.pre", tool: toolOfKind(kit, "read"), input: { path: "a" } };
    const closed = async () => {
      const s = setup(kit, { profile: CLOSED });
      await syncProfile(s.ctx, repoContext(s.repo));
      s.ctx.env.TEMPA_DECIDE_TIMEOUT_MS = "50";
      s.ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
      return s;
    };

    it("denies a call it cannot decide with the cached profile, with the way on, and lets reads through", async () => {
      const s = await closed();
      const denied = kit.verdict(await handle(s, shell("make deploy")));
      expect(denied?.decision).toBe("deny");
      expect(denied?.reason).toContain("fail mode closed");
      expect(kit.verdict(await handle(s, edit))?.decision).toBe("deny");
      expectAllowed(kit, kit.verdict(await handle(s, read)));
    });

    it("keeps denying without a cached profile, and lets reads through", async () => {
      const s = await closed();
      rmSync(cacheRoot(s.ctx), { recursive: true, force: true });
      const denied = kit.verdict(await handle(s, edit));
      expect(denied?.decision).toBe("deny");
      expect(denied?.reason).toContain("tempa sync");
      expect(kit.verdict(await handle(s, shell("make deploy")))?.decision).toBe("deny");
      expectAllowed(kit, kit.verdict(await handle(s, read)));
    });
  });

  describe("fail closed", () => {
    // A harness that ignores a failing hook's exit code (adapter.fail) gets a deny as its answer, with exit 0.
    const how = adapter.fail ? "exit 0 and a deny" : "exit 2, nothing on stdout";
    it.each([
      ["not JSON", "not json"],
      ["a JSON array", "[]"],
      ["an object without a working directory", JSON.stringify({ session_id: SESSION, sessionId: SESSION })],
    ])(`refuses %s: ${how}`, async (_what, stdin) => {
      const ctx = testContext();
      ctx.readStdin = async () => stdin;
      const event = kit.payload({ type: "tool.pre", tool: "x", input: {} }, SESSION, "/w").event;
      const argv = ["hook", "--harness", kit.harness, ...(event ? ["--event", event] : [])];
      const code = await run(argv, ctx);
      expect(ctx.err.join("\n")).toContain("fail closed");
      if (adapter.fail) {
        expect(code).toBe(0);
        expect(ctx.out).toHaveLength(1);
        expect(kit.verdict(JSON.parse(ctx.out[0] ?? "null") as HookOutput)?.decision).toBe("deny");
        return;
      }
      expect(code).toBe(2);
      expect(ctx.out).toEqual([]);
    });
  });

  describe("account policy", () => {
    const strict = (onViolation: "block" | "ask") => {
      const value = {
        allowed_kinds: ["api_key", "cloud", "team_or_enterprise"] as AccountKind[],
        on_violation: onViolation,
      };
      const settings = makeProfile(Date.now()).settings;
      const why = { node: "devleaps", mode: "locked" as const, version: "v" };
      return { settings: { ...settings, account_policy: { value, why } } };
    };

    it("blocks every tool call, read-only ones too, when the account is not allowed", async () => {
      const s = setup(kit, { profile: strict("block") });
      expect(kit.context(await handle(s, { type: "session.start" }))).toContain("Tempa account check:");
      const read: NeutralEvent = { type: "tool.pre", tool: toolOfKind(kit, "read"), input: { path: "a" } };
      const verdict = kit.verdict(await handle(s, read));
      expect(verdict?.decision).toBe("deny");
      expect(verdict?.reason).toMatch(/^Tempa \(account policy\):/);
    });

    it("asks once per session when the policy says ask", async () => {
      const s = setup(kit, { profile: strict("ask") });
      await handle(s, { type: "session.start" });
      expect(kit.verdict(await handle(s, shell("make test")))?.decision).toBe(expectedAsk(kit));
      expectAllowed(kit, kit.verdict(await handle(s, shell("make test"))));
    });
  });
});

describe("the suite itself", () => {
  it("reads every kit's verdicts the way the harness writes them", () => {
    const outputs: Record<string, HookOutput> = {};
    for (const kit of KITS) outputs[kit.label] = adapterOf(kit).respond(DENY, "tool.pre");
    for (const kit of KITS) expect(kit.verdict(outputs[kit.label])?.decision, kit.label).toBe("deny");
  });
});
