// Gemini CLI telemetry (TEMPA-156): what `tempa otel-env --harness gemini-cli` prints, the `gemini` wrapper and the
// prompt logging setting the Gemini renderer writes at the user level, and the harness version in heartbeats.
import { execFileSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { parseGeminiPayload } from "../src/harness/gemini.js";
import { geminiAdapter } from "../src/harness/registry.js";
import {
  GEMINI_OTEL_SCRIPT,
  GEMINI_USER_SETTINGS,
  geminiOtelScript,
  geminiRenderer,
} from "../src/render/gemini.js";
import { shellExports } from "../src/telemetry/copilot-env.js";
import { geminiOtelEnv } from "../src/telemetry/gemini-env.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, telemetryTokenBody, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const ON = { enabled: true, log_prompts: false, log_tool_details: false };
const TOKEN = { otel_endpoint: "https://tempa.example.com/v1/otlp/", headers: { Authorization: "Bearer t" } };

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

const event = (repo: string, hook_event_name: string, extra: Record<string, unknown> = {}) =>
  parseGeminiPayload(
    JSON.stringify({
      session_id: "6f1d2c3b-4a5e-4f60-8b7c-9d0e1f2a3b4c",
      cwd: repo,
      hook_event_name,
      timestamp: new Date().toISOString(),
      ...extra,
    }),
  );

describe("Gemini's OpenTelemetry environment", () => {
  it("exports to Tempa's OTLP endpoint over HTTP, with prompts off unless the profile opts in", () => {
    expect(geminiOtelEnv({ ...TOKEN, telemetry: ON })).toEqual({
      GEMINI_TELEMETRY_ENABLED: "true",
      GEMINI_TELEMETRY_TARGET: "local",
      GEMINI_TELEMETRY_OTLP_ENDPOINT: "https://tempa.example.com/v1/otlp",
      GEMINI_TELEMETRY_OTLP_PROTOCOL: "http",
      GEMINI_TELEMETRY_OTLP_HEADERS: '{"Authorization":"Bearer t"}',
      GEMINI_TELEMETRY_LOG_PROMPTS: "false",
    });
    expect(
      geminiOtelEnv({ ...TOKEN, telemetry: { ...ON, log_prompts: true } }).GEMINI_TELEMETRY_LOG_PROMPTS,
    ).toBe("true");
  });

  it("still turns prompt logging off when the profile turns telemetry off", () => {
    expect(geminiOtelEnv({ ...TOKEN, telemetry: { ...ON, enabled: false, log_prompts: true } })).toEqual({
      GEMINI_TELEMETRY_LOG_PROMPTS: "false",
    });
  });
});

describe("tempa otel-env --harness gemini-cli", () => {
  it("prints the exports for the repo's token, asked for as the Gemini CLI", async () => {
    const { ctx, tokens } = setup();
    expect(await run(["otel-env", "--harness", "gemini-cli"], ctx)).toBe(0);
    expect(ctx.out).toContain("export GEMINI_TELEMETRY_OTLP_PROTOCOL=http");
    expect(ctx.out).toContain("export GEMINI_TELEMETRY_LOG_PROMPTS=false");
    expect(ctx.out.join("\n")).toContain("GEMINI_TELEMETRY_OTLP_HEADERS=");
    expect(JSON.parse(tokens[0]?.body ?? "{}")).toEqual({
      repo: "git@github.com:Devleaps/shop.git",
      harness: "gemini-cli",
    });
  });

  it("without a token exports nothing but prompt logging off", async () => {
    const offline = setup();
    offline.ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    expect(await run(["otel-env", "--harness", "gemini-cli"], offline.ctx)).toBe(0);
    expect(offline.ctx.out).toEqual(["export GEMINI_TELEMETRY_LOG_PROMPTS=false"]);
    expect(offline.ctx.err.join("\n")).toContain("no telemetry for this Gemini CLI session");
  });
});

describe("the gemini wrapper and the user settings", () => {
  it("are user-level parts of the Gemini render, the same for every repo, with no token in them", () => {
    const plan = geminiRenderer.plan(SIGNED_EXAMPLE, { cli: "tempa" });
    const script = plan.files.find((f) => f.path === GEMINI_OTEL_SCRIPT);
    expect(script).toMatchObject({ kind: "telemetry", target: "user" });
    expect(
      geminiRenderer.plan({ ...SIGNED_EXAMPLE, version: "other" }, { cli: "tempa" }).files,
    ).toContainEqual(script);
    expect(script?.content).not.toMatch(/Bearer/);
    expect(plan.settings).toContainEqual({
      format: "json",
      path: GEMINI_USER_SETTINGS,
      target: "user",
      what: "prompt logging off",
      values: [{ key: ["telemetry"], values: { logPrompts: false } }],
    });
  });

  // A POSIX shell script: Windows has its own (TEMPA-115).
  it.skipIf(process.platform === "win32")(
    "starts gemini with the environment and the token, and plainly when tempa fails",
    () => {
      const dir = tempDir();
      const bin = join(dir, "bin");
      mkdirSync(bin);
      writeFileSync(
        join(bin, "gemini"),
        '#!/bin/sh\necho "endpoint=${GEMINI_TELEMETRY_OTLP_ENDPOINT:-unset} prompts=${GEMINI_TELEMETRY_LOG_PROMPTS:-unset} args=$*"\n',
      );
      const lines = shellExports(geminiOtelEnv({ ...TOKEN, telemetry: ON }));
      writeFileSync(join(bin, "fake-tempa"), `#!/bin/sh\ncat <<'EOF'\n${lines.join("\n")}\nEOF\n`);
      writeFileSync(join(bin, "failing-tempa"), "#!/bin/sh\nexit 1\n");
      for (const f of ["gemini", "fake-tempa", "failing-tempa"]) chmodSync(join(bin, f), 0o755);
      const call = (cli: string) => {
        const script = join(dir, `${cli}.sh`);
        writeFileSync(script, geminiOtelScript(join(bin, cli)).content);
        return execFileSync(
          "sh",
          ["-c", `. '${script}'; gemini -p "fix it"; echo "after=\${GEMINI_TELEMETRY_OTLP_HEADERS:-unset}"`],
          { encoding: "utf8", env: { PATH: `${bin}:/usr/bin:/bin` } },
        );
      };
      expect(call("fake-tempa")).toBe(
        "endpoint=https://tempa.example.com/v1/otlp prompts=false args=-p fix it\nafter=unset\n",
      );
      expect(call("failing-tempa")).toBe("endpoint=unset prompts=unset args=-p fix it\nafter=unset\n");
    },
  );

  // zsh's `exec gemini` ran the function again until FUNCNEST, as Codex's did (TEMPA-195): every shell a developer
  // loads it from.
  const shells = ["/bin/sh", "/bin/bash", "/bin/zsh"].filter((s) => existsSync(s));
  it.skipIf(process.platform === "win32").each(shells)("starts the real gemini from %s", (shell) => {
    const bin = join(tempDir(), "bin");
    mkdirSync(bin);
    writeFileSync(join(bin, "gemini"), '#!/bin/sh\necho "gemini $*"\n');
    writeFileSync(join(bin, "failing-tempa"), "#!/bin/sh\nexit 1\n");
    for (const f of ["gemini", "failing-tempa"]) chmodSync(join(bin, f), 0o755);
    const script = join(bin, "gemini-otel.sh");
    writeFileSync(script, geminiOtelScript(join(bin, "failing-tempa")).content);
    const out = execFileSync(shell, ["-c", `. '${script}'; gemini -p hi; type gemini`], {
      encoding: "utf8",
      env: { PATH: `${bin}:/usr/bin:/bin` },
    });
    expect(out.split("\n")[0]).toBe("gemini -p hi");
    // The developer's shell keeps the function.
    expect(out).toMatch(/gemini is (a shell function|a function)|gemini \(\)/);
  });

  it("are written into the home directory at Gemini's session start, next to the developer's settings", async () => {
    const { ctx, repo } = setup();
    mkdirSync(join(ctx.home, ".gemini"), { recursive: true });
    writeFileSync(join(ctx.home, GEMINI_USER_SETTINGS), JSON.stringify({ theme: "Dracula" }));
    await geminiAdapter.handle(ctx, event(repo, "SessionStart", { source: "startup" }));
    expect(readFileSync(join(ctx.home, GEMINI_OTEL_SCRIPT), "utf8")).toContain(
      "otel-env --harness gemini-cli",
    );
    expect(JSON.parse(readFileSync(join(ctx.home, GEMINI_USER_SETTINGS), "utf8"))).toEqual({
      theme: "Dracula",
      telemetry: { logPrompts: false },
    });
    expect(existsSync(join(ctx.home, GEMINI_OTEL_SCRIPT))).toBe(true);
  });
});

describe("the Gemini CLI harness version", () => {
  it("reports what gemini --version said last in heartbeats", async () => {
    const { ctx, cp, repo } = setup();
    mkdirSync(ctx.tempaHome, { recursive: true });
    writeFileSync(join(ctx.tempaHome, "state.json"), JSON.stringify({ gemini_version: "0.66.0" }));
    await geminiAdapter.handle(ctx, event(repo, "AfterAgent", { prompt: "x", prompt_response: "y" }));
    const beat = cp.calls.find((c) => c.url.pathname === "/v1/heartbeat");
    expect(JSON.parse(beat?.body ?? "{}")).toMatchObject({
      harness: "gemini-cli",
      harness_version: "0.66.0",
    });
  });
});
