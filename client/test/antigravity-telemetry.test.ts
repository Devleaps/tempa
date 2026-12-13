// Antigravity telemetry from Tempa's own hook (TEMPA-182, degrade rule `telemetry-from-hook`): Antigravity exports
// no OpenTelemetry, so the hook reports sessions, turns, model calls and tool calls as Tempa events, with counts,
// names and flags only. Fixtures as in antigravity.test.ts (recorded from agy 1.5.2 in TEMPA-185).
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import type { AntigravityPayload } from "../src/harness/antigravity.js";
import { parseAntigravityPayload } from "../src/harness/antigravity.js";
import { antigravityAdapter } from "../src/harness/registry.js";
import { readSpool } from "../src/hook/state.js";
import { antigravityTelemetry } from "../src/telemetry/from-hook.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, telemetryTokenBody, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const FIXTURES = {
  "session-start": "SessionStart",
  "pre-invocation": "PreInvocation",
  "pre-tool-use-run-command": "PreToolUse",
  "pre-tool-use-mcp": "PreToolUse",
  "post-tool-use-run-command": "PostToolUse",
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

/** What must never leave the laptop: the prompt, the command, a path, an error text. */
const PROMPT = "Fix the failing test in TEMPA-42 and push the branch";
const SECRETS = [
  PROMPT,
  "npm test",
  "/Users/example",
  "transcript_full.jsonl",
  "2 tests failed",
  "lastUserInput",
];

const attrs = (events: ReturnType<typeof antigravityTelemetry>) =>
  events.map((e) => [e.event, e.attributes] as const);

describe("what an Antigravity hook event stands for", () => {
  it("reports the session with the model and Antigravity's version", () => {
    expect(attrs(antigravityTelemetry(fixture("session-start"), {}, "1.5.1"))).toEqual([
      [
        "hook.session_start",
        { harness: "antigravity", harness_version: "1.5.1", model: "gemini-3.8-flash-high" },
      ],
    ]);
  });

  it("counts the first model call of a turn as a prompt too, and a later one as a model call only", () => {
    expect(attrs(antigravityTelemetry(fixture("pre-invocation"), {}, "v")).map(([e]) => e)).toEqual([
      "hook.prompt",
      "hook.model_call",
    ]);
    expect(attrs(antigravityTelemetry(fixture("pre-invocation", { invocationNum: 3 }), {}, "v"))).toEqual([
      ["hook.model_call", { harness: "antigravity", invocation: 3, model: "gemini-3.8-flash-high" }],
    ]);
  });

  it("reports a prompt Tempa stopped as blocked, without a model call", () => {
    const stopped = { injectSteps: [], terminationBehavior: "terminate" };
    expect(attrs(antigravityTelemetry(fixture("pre-invocation"), stopped, "v"))).toEqual([
      ["hook.prompt", { harness: "antigravity", blocked: true, model: "gemini-3.8-flash-high" }],
    ]);
  });

  it("reports a tool call with its kind and Tempa's answer, and its result with an error flag", () => {
    expect(
      attrs(
        antigravityTelemetry(fixture("pre-tool-use-run-command"), { decision: "deny", reason: "no" }, "v"),
      ),
    ).toEqual([
      [
        "hook.tool_call",
        { harness: "antigravity", tool_name: "run_command", tool_kind: "shell", answer: "deny" },
      ],
    ]);
    const failed = fixture("post-tool-use-run-command", { error: "exit status 1: 2 tests failed" });
    expect(attrs(antigravityTelemetry(failed, {}, "v"))).toEqual([
      [
        "hook.tool_result",
        { harness: "antigravity", tool_name: "run_command", tool_kind: "shell", error: true },
      ],
    ]);
    expect(antigravityTelemetry(fixture("post-tool-use-run-command"), {}, "v")[0]?.attributes.error).toBe(
      false,
    );
  });

  it("reports an MCP tool called through call_mcp_tool as an mcp call, without its server, tool or arguments", () => {
    const [event] = antigravityTelemetry(fixture("pre-tool-use-mcp"), { decision: "allow" }, "v");
    expect(event?.attributes).toEqual({
      harness: "antigravity",
      tool_name: "call_mcp_tool",
      tool_kind: "mcp",
      answer: "allow",
    });
  });

  it("ends a turn on Stop with a reason code only, and reports nothing for PostInvocation", () => {
    expect(attrs(antigravityTelemetry(fixture("stop"), {}, "v"))).toEqual([
      [
        "hook.turn_end",
        {
          harness: "antigravity",
          error: false,
          termination_reason: "NO_TOOL_CALL",
          model: "gemini-3.8-flash-high",
        },
      ],
    ]);
    const odd = fixture("stop", {
      terminationReason: "something with spaces",
      error: "boom at /Users/example",
    });
    expect(antigravityTelemetry(odd, {}, "v")[0]?.attributes).toMatchObject({
      termination_reason: "other",
      error: true,
    });
    expect(antigravityTelemetry(fixture("post-invocation"), {}, "v")).toEqual([]);
  });
});

interface Setup {
  ctx: TestContext;
  repo: string;
  logs: FakeRequest[];
}

function setup(): Setup {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_HARNESS_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const logs: FakeRequest[] = [];
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/decide"] = () => ({
    json: { decision: "allow", reason: null, guidance: null, policy_ids: [], bundle_version: "v1" },
  });
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  cp.extra["POST /v1/telemetry/token"] = () => ({ json: telemetryTokenBody(ctx.clock.now) });
  cp.open["POST /v1/otlp/v1/logs"] = (req) => {
    logs.push(req);
    return { status: 200, json: {} };
  };
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  return { ctx, repo, logs };
}

/** Every Tempa event the hook sent or still holds, as [name, attributes]. */
function shipped(s: Setup): { name: string; attributes: Record<string, unknown>; session?: string }[] {
  const sent = s.logs.flatMap((req) => {
    const body = JSON.parse(String(req.body)) as {
      resourceLogs: {
        scopeLogs: {
          logRecords: {
            body: { stringValue: string };
            attributes: { key: string; value: Record<string, unknown> }[];
          }[];
        }[];
      }[];
    };
    return body.resourceLogs.flatMap((r) =>
      r.scopeLogs.flatMap((sl) =>
        sl.logRecords.map((lr) => {
          const attributes = Object.fromEntries(lr.attributes.map((a) => [a.key, Object.values(a.value)[0]]));
          return { name: lr.body.stringValue, attributes, session: attributes["session.id"] as string };
        }),
      ),
    );
  });
  const held = readSpool(s.ctx).flatMap((f) =>
    f.records.map((r) => ({
      name: r.event,
      attributes: (r.attributes ?? {}) as Record<string, unknown>,
      ...(r.session_id ? { session: r.session_id } : {}),
    })),
  );
  return [...sent, ...held];
}

describe("an Antigravity conversation end to end", () => {
  const handle = (s: Setup, name: Fixture, overrides: Record<string, unknown> = {}) =>
    antigravityAdapter.handle(s.ctx, fixture(name, { workspacePaths: [s.repo], ...overrides }));

  async function conversation(s: Setup): Promise<void> {
    await handle(s, "session-start");
    await handle(s, "pre-invocation");
    await handle(s, "pre-tool-use-run-command");
    await handle(s, "post-tool-use-run-command", { error: "exit status 1: 2 tests failed" });
    await handle(s, "pre-invocation", { invocationNum: 1 });
    await handle(s, "post-invocation", { invocationNum: 1 });
    await handle(s, "stop");
  }

  it("reports the session, the turn, two model calls, the tool call and its result under antigravity", async () => {
    const s = setup();
    await conversation(s);
    const events = shipped(s).filter((e) => e.name.startsWith("hook."));
    const count = (name: string) => events.filter((e) => e.name === name).length;
    expect({
      session_start: count("hook.session_start"),
      prompt: count("hook.prompt"),
      model_call: count("hook.model_call"),
      tool_call: count("hook.tool_call"),
      tool_result: count("hook.tool_result"),
      turn_end: count("hook.turn_end"),
    }).toEqual({ session_start: 1, prompt: 1, model_call: 2, tool_call: 1, tool_result: 1, turn_end: 1 });
    for (const e of events) {
      expect(e.attributes.harness).toBe("antigravity");
      expect(e.session).toBe("3b9f2c1e-7a4d-4e8b-9c5f-2d1e0a9b8c7d");
    }
    expect(events.find((e) => e.name === "hook.tool_result")?.attributes.error).toBe(true);
    // Stop ships the whole turn, its own event included: nothing of it waits in the spool.
    const held = readSpool(s.ctx).flatMap((f) => f.records.filter((r) => r.event.startsWith("hook.")));
    expect(held).toEqual([]);
    // Tempa's own decision on the call is there too, as for every harness.
    expect(
      shipped(s).some((e) => e.name === "policy.decision" && e.attributes.harness === "antigravity"),
    ).toBe(true);
  });

  it("sends no prompt text, command, path or error text in any event", async () => {
    const s = setup();
    await conversation(s);
    const everything = JSON.stringify([...s.logs.map((l) => l.body), ...readSpool(s.ctx)]);
    for (const secret of SECRETS) expect(everything).not.toContain(secret);
  });

  it("reports an event once when two Tempa hooks run it", async () => {
    const s = setup();
    await handle(s, "pre-tool-use-run-command");
    await handle(s, "pre-tool-use-run-command");
    expect(shipped(s).filter((e) => e.name === "hook.tool_call")).toHaveLength(1);
  });
});
