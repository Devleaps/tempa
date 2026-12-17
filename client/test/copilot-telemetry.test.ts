// GitHub Copilot telemetry (TEMPA-165): the OpenTelemetry environment `tempa otel-env --harness copilot` prints,
// the `copilot` wrapper the Copilot renderer writes at the user level, and the harness version.
import { execFileSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { COPILOT_TOKEN_FRESH_FOR_MS } from "../src/commands/otel-env.js";
import { copilotAdapter } from "../src/harness/registry.js";
import { parseCopilotPayload } from "../src/harness/copilot.js";
import { COPILOT_OTEL_SCRIPT, copilotRenderer, otelScript } from "../src/render/copilot.js";
import { copilotOtelEnv, otlpHeaders, shellExports } from "../src/telemetry/copilot-env.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, telemetryTokenBody, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const ON = { enabled: true, log_prompts: false, log_tool_details: false };

function setup(telemetry = ON): {
  ctx: TestContext;
  cp: FakeControlPlane;
  tokens: FakeRequest[];
  repo: string;
} {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_HARNESS_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const tokens: FakeRequest[] = [];
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/telemetry/token"] = (req) => {
    tokens.push(req);
    return { json: telemetryTokenBody(ctx.clock.now, tokens.length, telemetry) };
  };
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  ctx.cwd = repo;
  return { ctx, cp, tokens, repo };
}

describe("Copilot's OpenTelemetry environment", () => {
  it("encodes the token's headers the way OTEL_EXPORTER_OTLP_HEADERS wants them", () => {
    expect(otlpHeaders({ Authorization: "Bearer abc", "x-a": "1,2" })).toBe(
      "Authorization=Bearer%20abc,x-a=1%2C2",
    );
  });

  it("exports spans and metrics over OTLP/HTTP, without content unless the profile opts in", () => {
    const token = {
      otel_endpoint: "https://tempa.example.com/v1/otlp",
      headers: { Authorization: "Bearer t" },
    };
    const env = copilotOtelEnv({ ...token, telemetry: ON }, "/work/bridge");
    expect(env).toEqual({
      COPILOT_OTEL_ENABLED: "true",
      COPILOT_OTEL_EXPORTER_TYPE: "otlp-http",
      OTEL_EXPORTER_OTLP_PROTOCOL: "http/protobuf",
      OTEL_EXPORTER_OTLP_ENDPOINT: "https://tempa.example.com/v1/otlp",
      OTEL_EXPORTER_OTLP_HEADERS: "Authorization=Bearer%20t",
      OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE: "delta",
      OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT: "false",
      TEMPA_REPO_DIR: "/work/bridge",
    });
    const opted = copilotOtelEnv({ ...token, telemetry: { ...ON, log_prompts: true } }, "/w");
    expect(opted.OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT).toBe("true");
    expect(copilotOtelEnv({ ...token, telemetry: { ...ON, enabled: false } }, "/w")).toEqual({});
  });

  it("quotes every value for eval", () => {
    expect(shellExports({ A: "plain", B: "it's $HOME" })).toEqual([
      "export A=plain",
      "export B='it'\\''s $HOME'",
    ]);
  });
});

describe("tempa otel-env --harness copilot", () => {
  it("prints export lines for the repo's token, asked for as Copilot", async () => {
    const { ctx, tokens } = setup();
    expect(await run(["otel-env", "--harness", "copilot"], ctx)).toBe(0);
    expect(ctx.out).toContain("export COPILOT_OTEL_ENABLED=true");
    expect(ctx.out).toContain("export OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20ttk-1");
    expect(JSON.parse(tokens[0]?.body ?? "{}")).toEqual({
      repo: "git@github.com:Devleaps/shop.git",
      harness: "copilot",
    });
  });

  it("takes a fresh token unless the cached one lasts almost a full hour, since Copilot keeps it all session", async () => {
    expect(COPILOT_TOKEN_FRESH_FOR_MS).toBe(55 * 60_000);
    const { ctx, tokens } = setup();
    await run(["otel-env", "--harness", "copilot"], ctx);
    await run(["otel-env", "--harness", "copilot"], ctx);
    expect(tokens).toHaveLength(1);
    ctx.clock.now += 10 * 60_000;
    await run(["otel-env", "--harness", "copilot"], ctx);
    expect(tokens).toHaveLength(2);
  });

  it("prints nothing when the profile turns telemetry off or there is no token", async () => {
    const off = setup({ ...ON, enabled: false });
    expect(await run(["otel-env", "--harness", "copilot"], off.ctx)).toBe(0);
    expect(off.ctx.out).toEqual([]);
    const offline = setup();
    offline.ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    expect(await run(["otel-env", "--harness", "copilot"], offline.ctx)).toBe(0);
    expect(offline.ctx.out).toEqual([]);
    expect(offline.ctx.err.join("\n")).toContain("no telemetry for this Copilot session");
  });

  it("needs --harness copilot", async () => {
    const { ctx } = setup();
    expect(await run(["otel-env"], ctx)).toBe(2);
  });
});

describe("Copilot's headers provider", () => {
  it("is Tempa's part of ~/.copilot/settings.json, with the CLI as executable and arguments", () => {
    const plan = copilotRenderer.plan(SIGNED_EXAMPLE, { cliArgv: ["/usr/bin/node", "/opt/tempa.mjs"] });
    expect(plan.settings).toEqual([
      {
        format: "json",
        path: ".copilot/settings.json",
        target: "user",
        what: "the telemetry headers provider",
        values: [
          {
            key: ["telemetry"],
            values: {
              headersProvider: {
                path: "/usr/bin/node",
                args: ["/opt/tempa.mjs", "otel-headers", "--harness", "copilot"],
              },
            },
          },
        ],
      },
    ]);
  });

  it("prints the token's headers as JSON for the repo the wrapper named, though Copilot runs it from home", async () => {
    const { ctx, tokens, repo } = setup();
    ctx.cwd = ctx.home;
    ctx.env.TEMPA_REPO_DIR = repo;
    expect(await run(["otel-headers", "--harness", "copilot"], ctx)).toBe(0);
    expect(JSON.parse(ctx.out[0] ?? "{}")).toEqual({ Authorization: "Bearer ttk-1" });
    expect(JSON.parse(tokens[0]?.body ?? "{}")).toEqual({
      repo: "git@github.com:Devleaps/shop.git",
      harness: "copilot",
    });
  });

  it("is merged into the developer's settings at Copilot's session start, next to their own keys", async () => {
    const { ctx, repo } = setup();
    ctx.runtime = { node: "/usr/bin/node", cli: "/opt/tempa.mjs" };
    mkdirSync(join(ctx.home, ".copilot"), { recursive: true });
    writeFileSync(join(ctx.home, ".copilot/settings.json"), JSON.stringify({ model: "auto" }));
    const start = parseCopilotPayload(JSON.stringify({ cwd: repo, sessionId: "s2", source: "new" }), {
      event: "sessionStart",
    });
    await copilotAdapter.handle(ctx, start);
    expect(JSON.parse(readFileSync(join(ctx.home, ".copilot/settings.json"), "utf8"))).toEqual({
      model: "auto",
      telemetry: {
        headersProvider: {
          path: "/usr/bin/node",
          args: ["/opt/tempa.mjs", "otel-headers", "--harness", "copilot"],
        },
      },
    });
    // The wrapper holds no token: it asks tempa otel-env at every start.
    const script = readFileSync(join(ctx.home, COPILOT_OTEL_SCRIPT), "utf8");
    expect(script).toContain("/usr/bin/node /opt/tempa.mjs otel-env --harness copilot");
    expect(script).not.toMatch(/Bearer|ttk-/);
  });
});

describe("the copilot wrapper", () => {
  it("is a user-level file of the Copilot render, the same for every repo", () => {
    const plan = copilotRenderer.plan(SIGNED_EXAMPLE, { cli: "tempa" });
    const script = plan.files.find((f) => f.target === "user");
    expect(script).toMatchObject({ path: COPILOT_OTEL_SCRIPT, kind: "telemetry" });
    expect(
      copilotRenderer.plan({ ...SIGNED_EXAMPLE, version: "other" }, { cli: "tempa" }).files,
    ).toContainEqual(script);
    expect(copilotRenderer.plan(SIGNED_EXAMPLE).files.some((f) => f.target === "user")).toBe(false);
  });

  // A POSIX shell script: Windows has its own (TEMPA-115).
  it.skipIf(process.platform === "win32")(
    "starts copilot with the environment tempa otel-env prints, and without it when that fails",
    () => {
      const dir = tempDir();
      const bin = join(dir, "bin");
      mkdirSync(bin);
      // A fake copilot that prints what it got, and a fake tempa that prints one export.
      writeFileSync(join(bin, "copilot"), '#!/bin/sh\necho "otel=${COPILOT_OTEL_ENABLED:-unset} args=$*"\n');
      writeFileSync(join(bin, "fake-tempa"), "#!/bin/sh\necho 'export COPILOT_OTEL_ENABLED=true'\n");
      writeFileSync(join(bin, "failing-tempa"), "#!/bin/sh\nexit 1\n");
      for (const f of ["copilot", "fake-tempa", "failing-tempa"]) chmodSync(join(bin, f), 0o755);
      const call = (cli: string) => {
        const script = join(dir, `${cli}.sh`);
        writeFileSync(script, otelScript(join(bin, cli)).content);
        return execFileSync(
          "sh",
          ["-c", `. '${script}'; copilot -p hi; echo "after=\${COPILOT_OTEL_ENABLED:-unset}"`],
          {
            encoding: "utf8",
            env: { PATH: `${bin}:/usr/bin:/bin` },
          },
        );
      };
      // The function's subshell keeps the variables out of the developer's own shell.
      expect(call("fake-tempa")).toBe("otel=true args=-p hi\nafter=unset\n");
      expect(call("failing-tempa")).toBe("otel=unset args=-p hi\nafter=unset\n");
    },
  );

  it("is written into the home directory at Copilot's session start", async () => {
    const { ctx, repo } = setup();
    const start = parseCopilotPayload(JSON.stringify({ cwd: repo, sessionId: "s1", source: "new" }), {
      event: "sessionStart",
    });
    await copilotAdapter.handle(ctx, start);
    const script = join(ctx.home, COPILOT_OTEL_SCRIPT);
    expect(existsSync(script)).toBe(true);
    expect(readFileSync(script, "utf8")).toContain("otel-env --harness copilot");
    expect(existsSync(join(ctx.tempaHome, "user-manifest-copilot.json"))).toBe(true);
  });
});

describe("the Copilot harness version", () => {
  it("reports what copilot --version said last in events and heartbeats", async () => {
    const { ctx, cp, repo } = setup();
    mkdirSync(ctx.tempaHome, { recursive: true });
    writeFileSync(join(ctx.tempaHome, "state.json"), JSON.stringify({ copilot_version: "1.2.3" }));
    const stop = parseCopilotPayload(JSON.stringify({ cwd: repo, sessionId: "s1", stopReason: "end_turn" }), {
      event: "agentStop",
    });
    await copilotAdapter.handle(ctx, stop);
    const beat = cp.calls.find((c) => c.url.pathname === "/v1/heartbeat");
    expect(JSON.parse(beat?.body ?? "{}")).toMatchObject({ harness: "copilot", harness_version: "1.2.3" });
  });
});

describe("what the Copilot CLI exports (recorded, TEMPA-167)", () => {
  // A sample of the Copilot CLI 1.0.105's OTel file export (a BYOK session), with fictional ids: the shape the
  // views read (deploy/clickhouse/views.sql) and TEMPA-199 builds on.
  interface Exported {
    type: "span" | "metric";
    name: string;
    traceId?: string;
    attributes?: Record<string, unknown>;
  }
  const records = readFileSync(new URL("./fixtures/copilot/otel-export.jsonl", import.meta.url), "utf8")
    .trim()
    .split("\n")
    .map((line) => JSON.parse(line) as Exported);
  const hookPayload = JSON.parse(
    readFileSync(new URL("./fixtures/copilot/pre-tool-use-bash.json", import.meta.url), "utf8"),
  ) as { sessionId: string; traceparent: string };

  it("ties its spans to the hook's session and trace", () => {
    const root = records.find((r) => r.name === "invoke_agent");
    expect(root?.attributes?.["gen_ai.conversation.id"]).toBe(hookPayload.sessionId);
    expect(hookPayload.traceparent.split("-")[1]).toBe(root?.traceId);
  });

  it("reports a hook's deny as a permission span", () => {
    const permission = records.find((r) => r.name === "permission");
    expect(permission?.attributes).toMatchObject({
      "github.copilot.permission.kind": "hook",
      "github.copilot.permission.tool_name": "bash",
    });
  });

  it("counts tokens with counters, not the gen_ai.client.token.usage histogram the views read", () => {
    const metrics = records.filter((r) => r.type === "metric").map((r) => r.name);
    expect(metrics).toContain("gen_ai.client.inference.usage.input_tokens");
    expect(metrics).not.toContain("gen_ai.client.token.usage");
  });
});
