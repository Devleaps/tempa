import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { Profile } from "../src/generated/index.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import { contentOffValues } from "../src/render/claude-code.js";
import {
  SettingsError,
  applyClaudeSettings,
  contentVariablesOn,
  desiredEnv,
  removeClaudeSettings,
} from "../src/telemetry/claude-settings.js";
import { emit, flush, otlpLogs } from "../src/telemetry/events.js";
import type { FakeRequest } from "./helpers.js";
import { FakeControlPlane, seedLogin, telemetryTokenBody, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const off = { enabled: true, log_prompts: false, log_tool_details: false };

function setup(options: { profile?: Partial<Profile>; telemetry?: typeof off } = {}) {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  let issued = 0;
  const tokenRequests: FakeRequest[] = [];
  const logs: FakeRequest[] = [];
  const ingest = { status: 200 };
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, options.profile) });
  cp.extra["POST /v1/decide"] = () => ({
    json: {
      decision: "deny",
      reason: "no",
      guidance: null,
      policy_ids: ["universal/git"],
      bundle_version: "v1",
    },
  });
  cp.extra["POST /v1/telemetry/token"] = (req) => {
    tokenRequests.push(req);
    issued += 1;
    return { json: telemetryTokenBody(ctx.clock.now, issued, options.telemetry) };
  };
  cp.open["POST /v1/otlp/v1/logs"] = (req) => {
    logs.push(req);
    return { status: ingest.status, json: {} };
  };
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  ctx.cwd = repo;
  const settingsPath = join(ctx.home, ".claude", "settings.json");
  return { ctx, cp, repo, tokenRequests, logs, ingest, settingsPath };
}

const readJson = (path: string) => JSON.parse(readFileSync(path, "utf8")) as Record<string, unknown>;

describe("env block", () => {
  it("never switches prompt or tool content capture on machine-wide, whatever the profile says (#590)", () => {
    const base = { otelEndpoint: "https://t/v1/otlp", deviceId: "dev-1" };
    const exporter = {
      CLAUDE_CODE_ENABLE_TELEMETRY: "1",
      OTEL_METRICS_EXPORTER: "otlp",
      OTEL_LOGS_EXPORTER: "otlp",
      OTEL_EXPORTER_OTLP_PROTOCOL: "http/protobuf",
      OTEL_EXPORTER_OTLP_ENDPOINT: "https://t/v1/otlp",
      OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE: "delta",
      OTEL_RESOURCE_ATTRIBUTES: "tempa.device=dev-1",
    };
    expect(desiredEnv({ ...base, telemetry: off })).toEqual(exporter);
    const on = { enabled: true, log_prompts: true, log_tool_details: true };
    expect(desiredEnv({ ...base, telemetry: on })).toEqual(exporter);
    expect(desiredEnv({ ...base, telemetry: { ...off, enabled: false } })).toEqual({});
  });

  it("merges into settings.json, backs it up once, and removes exactly its own keys", () => {
    const ctx = testContext();
    const path = join(ctx.home, ".claude", "settings.json");
    mkdirSync(join(ctx.home, ".claude"), { recursive: true });
    const original = {
      model: "opus",
      env: { MY_VAR: "x", OTEL_LOG_USER_PROMPTS: "1" },
      enabledPlugins: { a: true },
    };
    writeFileSync(path, JSON.stringify(original));
    const inputs = {
      otelEndpoint: "https://t/v1/otlp",
      deviceId: "dev-1",
      telemetry: off,
      helper: "tempa otel-headers",
    };
    expect(applyClaudeSettings(ctx, inputs)).toBe(true);
    const after = readJson(path);
    expect(after.model).toBe("opus");
    expect(after.enabledPlugins).toEqual({ a: true });
    expect(after.otelHeadersHelper).toBe("tempa otel-headers");
    expect(after.env).toMatchObject({
      MY_VAR: "x",
      CLAUDE_CODE_ENABLE_TELEMETRY: "1",
      OTEL_LOG_USER_PROMPTS: "1",
    });
    expect(readJson(`${path}.tempa-backup`)).toEqual(original);
    expect(applyClaudeSettings(ctx, inputs)).toBe(false);
    applyClaudeSettings(ctx, { ...inputs, otelEndpoint: "https://u/v1/otlp" });
    expect(readJson(`${path}.tempa-backup`)).toEqual(original); // backed up once
    expect(removeClaudeSettings(ctx)).toEqual([path]);
    // The developer's own OTEL_LOG_USER_PROMPTS was never Tempa's, so it stays.
    expect(readJson(path)).toEqual(original);
  });

  it("removes the content capture keys an earlier CLI wrote to the user settings, and nothing else (#590)", () => {
    const ctx = testContext();
    const path = join(ctx.home, ".claude", "settings.json");
    mkdirSync(join(ctx.home, ".claude"), { recursive: true });
    // What CLI 0.26 left behind after a sync in a repo whose profile turned both on.
    const exporter = {
      CLAUDE_CODE_ENABLE_TELEMETRY: "1",
      OTEL_EXPORTER_OTLP_ENDPOINT: "https://t",
      OTEL_RESOURCE_ATTRIBUTES: "tempa.device=d",
    };
    writeFileSync(
      path,
      JSON.stringify({
        model: "opus",
        env: { ...exporter, MY_VAR: "x", OTEL_LOG_USER_PROMPTS: "1", OTEL_LOG_TOOL_DETAILS: "1" },
        otelHeadersHelper: "h",
      }),
    );
    mkdirSync(ctx.tempaHome, { recursive: true });
    writeFileSync(
      join(ctx.tempaHome, "claude-settings.json"),
      JSON.stringify({
        env_keys: [...Object.keys(exporter), "OTEL_LOG_USER_PROMPTS", "OTEL_LOG_TOOL_DETAILS"],
        otel_headers_helper: "h",
      }),
    );
    const on = { enabled: true, log_prompts: true, log_tool_details: true };
    expect(
      applyClaudeSettings(ctx, { otelEndpoint: "https://t", deviceId: "d", helper: "h", telemetry: on }),
    ).toBe(true);
    const env = readJson(path).env as Record<string, string>;
    expect(env.OTEL_LOG_USER_PROMPTS).toBeUndefined();
    expect(env.OTEL_LOG_TOOL_DETAILS).toBeUndefined();
    expect(env).toMatchObject({ ...exporter, MY_VAR: "x" });
    expect(readJson(path).model).toBe("opus");
    applyClaudeSettings(ctx, {
      otelEndpoint: "https://t",
      deviceId: "d",
      helper: "h",
      telemetry: { ...off, enabled: false },
    });
    expect(readJson(path)).toEqual({ model: "opus", env: { MY_VAR: "x" } });
  });

  it("leaves a settings.json it cannot parse alone", () => {
    const ctx = testContext();
    const path = join(ctx.home, ".claude", "settings.json");
    mkdirSync(join(ctx.home, ".claude"), { recursive: true });
    writeFileSync(path, "{ broken");
    expect(() =>
      applyClaudeSettings(ctx, { otelEndpoint: "https://t", deviceId: "d", telemetry: off, helper: "h" }),
    ).toThrow(SettingsError);
    expect(readFileSync(path, "utf8")).toBe("{ broken");
  });

  it("is written by tempa sync and removed by tempa logout", async () => {
    const { ctx, settingsPath } = setup();
    expect(await run(["sync"], ctx)).toBe(0);
    const settings = readJson(settingsPath);
    expect(settings.otelHeadersHelper).toBe("tempa otel-headers");
    expect(settings.env).toMatchObject({
      OTEL_EXPORTER_OTLP_ENDPOINT: "https://tempa.example.test/otel",
      OTEL_RESOURCE_ATTRIBUTES: "tempa.device=dev-1",
    });
    expect(await run(["logout"], ctx)).toBe(0);
    expect(readJson(settingsPath)).toEqual({});
  });
});

describe("content capture per repo (#590)", () => {
  const OPTED_IN = "github.com/Devleaps/shop";
  const OTHER = "github.com/Devleaps/billing-api";

  /** Two repos of one tenant on one laptop: only shop's profile turns prompts and tool details on. */
  function twoRepos() {
    const s = setup();
    s.cp.extra["GET /v1/profile"] = (req) => {
      const repo = (req.url.searchParams.get("repo") ?? "").includes("shop") ? OPTED_IN : OTHER;
      const on = repo === OPTED_IN;
      return {
        json: makeProfile(s.ctx.clock.now, {
          repo,
          telemetry: { enabled: true, log_prompts: on, log_tool_details: on },
        }),
      };
    };
    const other = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/billing-api.git" });
    const local = (repo: string) => join(repo, ".claude", "settings.local.json");
    const envOf = (repo: string) => (readJson(local(repo)).env ?? {}) as Record<string, string>;
    const syncIn = async (repo: string) => {
      s.ctx.cwd = repo;
      expect(await run(["sync"], s.ctx)).toBe(0);
    };
    return { ...s, opted: s.repo, other, local, envOf, syncIn };
  }

  it("knows which user-level values switch capture on, and which profile switch covers each", () => {
    expect(
      contentVariablesOn({
        env: {
          OTEL_LOG_USER_PROMPTS: "0",
          OTEL_LOG_TOOL_DETAILS: " TRUE ",
          OTEL_LOG_TOOL_CONTENT: "1",
          X: "1",
        },
      }),
    ).toEqual(["OTEL_LOG_TOOL_DETAILS", "OTEL_LOG_TOOL_CONTENT"]);
    expect(contentVariablesOn({ env: { OTEL_LOG_USER_PROMPTS: "false" } })).toEqual([]);
    const all = ["OTEL_LOG_USER_PROMPTS", "OTEL_LOG_TOOL_DETAILS", "OTEL_LOG_TOOL_CONTENT"];
    const prompts = makeProfile(0, {
      telemetry: { enabled: true, log_prompts: true, log_tool_details: false },
    });
    expect(contentOffValues(prompts, all)).toEqual({
      OTEL_LOG_TOOL_DETAILS: "0",
      OTEL_LOG_TOOL_CONTENT: "0",
    });
    expect(contentOffValues(prompts, [])).toEqual({});
  });

  it("a sync in the opted-in repo does not switch capture on in the user settings or another repo", async () => {
    const { settingsPath, opted, other, local, envOf, syncIn } = twoRepos();
    await syncIn(other);
    const before = readFileSync(local(other), "utf8");
    await syncIn(opted);
    const user = readJson(settingsPath).env as Record<string, string>;
    expect(user.OTEL_LOG_USER_PROMPTS).toBeUndefined();
    expect(user.OTEL_LOG_TOOL_DETAILS).toBeUndefined();
    expect(user.OTEL_EXPORTER_OTLP_ENDPOINT).toBe("https://tempa.example.test/otel");
    expect(readFileSync(local(other), "utf8")).toBe(before);
    // Nothing to switch off: no telemetry variables in either repo, so Claude Code shows no notice for them.
    expect(envOf(opted)).toEqual({});
    expect(envOf(other)).toEqual({});
  });

  it("switches capture off where the profile does not opt in while the user settings turn it on", async () => {
    const { ctx, settingsPath, opted, other, envOf, syncIn } = twoRepos();
    // The developer's own machine-wide opt-in (or one an earlier CLI wrote and no sync has removed yet).
    mkdirSync(join(ctx.home, ".claude"), { recursive: true });
    writeFileSync(
      settingsPath,
      JSON.stringify({ env: { OTEL_LOG_USER_PROMPTS: "1", OTEL_LOG_TOOL_DETAILS: "true" } }),
    );
    await syncIn(opted);
    await syncIn(other);
    // A local off value beats the user settings (Claude Code honours only off values from a repo's files).
    expect(envOf(other)).toEqual({ OTEL_LOG_USER_PROMPTS: "0", OTEL_LOG_TOOL_DETAILS: "0" });
    expect(envOf(opted)).toEqual({});
    // The developer's own keys stay theirs.
    expect(readJson(settingsPath).env).toMatchObject({
      OTEL_LOG_USER_PROMPTS: "1",
      OTEL_LOG_TOOL_DETAILS: "true",
    });
    // Once the developer drops their opt-in, the next sync takes the off values away again.
    writeFileSync(settingsPath, JSON.stringify({}));
    await syncIn(other);
    expect(envOf(other)).toEqual({});
  });
});

describe("tempa otel-headers", () => {
  it("prints exactly the headers and caches the token", async () => {
    const { ctx, tokenRequests } = setup();
    expect(await run(["otel-headers"], ctx)).toBe(0);
    expect(ctx.out).toEqual(['{"Authorization":"Bearer ttk-1"}']);
    expect(JSON.parse(tokenRequests[0]?.body ?? "{}")).toEqual({
      repo: "git@github.com:Devleaps/shop.git",
      harness: "claude-code",
    });
    await run(["otel-headers"], ctx);
    expect(tokenRequests).toHaveLength(1);
    ctx.clock.now += 31 * 60_000; // under 30 minutes left: a new token
    await run(["otel-headers"], ctx);
    expect(tokenRequests).toHaveLength(2);
    expect(ctx.out.at(-1)).toBe('{"Authorization":"Bearer ttk-2"}');
  });

  it("serves a still-valid cached token offline, and fails without one", async () => {
    const { ctx } = setup();
    await run(["otel-headers"], ctx);
    ctx.clock.now += 40 * 60_000;
    ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    expect(await run(["otel-headers"], ctx)).toBe(0);
    expect(ctx.out.at(-1)).toBe('{"Authorization":"Bearer ttk-1"}');
    ctx.clock.now += 30 * 60_000;
    expect(await run(["otel-headers"], ctx)).toBe(1);
  });
});

describe("Tempa OTLP events", () => {
  it("encodes spooled records as OTLP JSON logs", () => {
    const body = otlpLogs(
      [
        {
          at: "2026-10-17T12:00:00.000Z",
          event: "policy.decision",
          session_id: "s1",
          attributes: { decision: "deny", policy_ids: ["a", "b"], latency_ms: 12, changed: true },
        },
      ],
      { deviceId: "dev-1", os: "linux", now: 0 },
    );
    const rl = body.resourceLogs[0];
    expect(rl?.resource.attributes).toContainEqual({
      key: "service.name",
      value: { stringValue: "tempa-cli" },
    });
    const record = rl?.scopeLogs[0]?.logRecords[0];
    expect(record?.timeUnixNano).toBe(`${Date.parse("2026-10-17T12:00:00.000Z")}000000`);
    expect(record?.body).toEqual({ stringValue: "policy.decision" });
    expect(record?.attributes).toEqual([
      { key: "event.name", value: { stringValue: "policy.decision" } },
      { key: "session.id", value: { stringValue: "s1" } },
      { key: "decision", value: { stringValue: "deny" } },
      { key: "policy_ids", value: { arrayValue: { values: [{ stringValue: "a" }, { stringValue: "b" }] } } },
      { key: "latency_ms", value: { intValue: "12" } },
      { key: "changed", value: { boolValue: true } },
    ]);
  });

  it("ships profile.synced and policy.decision with the telemetry token, then empties the spool", async () => {
    const { ctx, repo, logs } = setup();
    expect(await run(["sync"], ctx)).toBe(0); // profile.synced, flushed at the end of sync
    const pre = {
      hook_event_name: "PreToolUse",
      session_id: "s1",
      cwd: repo,
      tool_name: "Bash",
      tool_input: { command: "git push -f" },
    };
    await handleClaudeCodeHook(ctx, pre);
    await handleClaudeCodeHook(ctx, { hook_event_name: "Stop", session_id: "s1", cwd: repo });
    expect(logs).toHaveLength(2);
    expect(logs[0]?.headers.get("authorization")).toBe("Bearer ttk-1");
    expect(logs[0]?.headers.get("content-type")).toBe("application/json");
    const events = logs.flatMap((l) =>
      JSON.parse(l.body).resourceLogs[0].scopeLogs[0].logRecords.map(
        (r: { body: { stringValue: string }; attributes: { key: string; value: unknown }[] }) => ({
          event: r.body.stringValue,
          attrs: Object.fromEntries(r.attributes.map((a) => [a.key, a.value])),
        }),
      ),
    );
    expect(events.map((e: { event: string }) => e.event)).toEqual(["profile.synced", "policy.decision"]);
    expect(events[0].attrs).toMatchObject({
      profile_version: { stringValue: "3f2c1a9" },
      changed: { boolValue: true },
    });
    expect(events[1].attrs).toMatchObject({
      decision: { stringValue: "deny" },
      tool_name: { stringValue: "Bash" },
      bundle_version: { stringValue: "v1" },
      "session.id": { stringValue: "s1" },
      policy_ids: { arrayValue: { values: [{ stringValue: "universal/git" }] } },
    });
    expect(readSpool(ctx).flatMap((f) => f.records)).toEqual([]);
  });

  it("keeps events when ingest fails, and drops them when the profile turns telemetry off", async () => {
    const a = setup();
    a.ingest.status = 503;
    emit(
      a.ctx,
      "render.drift",
      { files: 1, repo: "github.com/devleaps/shop" },
      { repo: "github.com/devleaps/shop" },
    );
    expect(await flush(a.ctx)).toMatchObject({ sent: 0, kept: 1 });
    a.ingest.status = 200;
    expect(await flush(a.ctx)).toMatchObject({ sent: 1, kept: 0 });

    const b = setup({ telemetry: { ...off, enabled: false } });
    emit(b.ctx, "render.drift", { files: 1, repo: "" });
    expect(await flush(b.ctx)).toMatchObject({ sent: 0, dropped: 1 });
    expect(b.logs).toHaveLength(0);
  });

  it("drops events the tenant's ingest quota refuses (429) instead of keeping or retrying them", async () => {
    const { ctx, logs, ingest } = setup();
    ingest.status = 429;
    emit(ctx, "render.drift", { files: 1, repo: "" });
    emit(ctx, "render.drift", { files: 2, repo: "" });
    expect(await flush(ctx)).toEqual({ sent: 0, dropped: 2, kept: 0 });
    expect(logs).toHaveLength(1); // one attempt, no retry
    expect(readSpool(ctx).flatMap((f) => f.records)).toEqual([]);

    ingest.status = 200;
    emit(ctx, "render.drift", { files: 3, repo: "" });
    expect(await flush(ctx)).toEqual({ sent: 1, dropped: 0, kept: 0 });
  });

  it("records offline sessions with their cache age", async () => {
    const { ctx, repo } = setup();
    await run(["sync"], ctx);
    ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    await handleClaudeCodeHook(ctx, {
      hook_event_name: "PreToolUse",
      session_id: "s2",
      cwd: repo,
      tool_name: "Bash",
      tool_input: {},
    });
    const records = readSpool(ctx).flatMap((f) => f.records);
    expect(records.find((r) => r.event === "session.offline_cached")).toMatchObject({
      session_id: "s2",
      repo: "github.com/devleaps/shop",
      attributes: { cache_age_seconds: 0 },
    });
    expect(records.find((r) => r.event === "policy.decision")).toMatchObject({
      attributes: { policy_ids: ["tempa/offline"] },
    });
    expect(existsSync(join(ctx.tempaHome, "spool"))).toBe(true);
  });
});
