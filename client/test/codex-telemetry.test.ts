// Codex telemetry (TEMPA-147): the lines `tempa otel-env --harness codex` prints, the `codex` wrapper the Codex
// renderer writes at the user level, and the harness version in heartbeats.
import { execFileSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { parseCodexPayload } from "../src/harness/codex.js";
import { codexAdapter } from "../src/harness/registry.js";
import { CODEX_OTEL_SCRIPT, codexOtelScript, codexRenderer } from "../src/render/codex.js";
import { codexOtelLines, codexOtelOverrides } from "../src/telemetry/codex-env.js";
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

const start = (repo: string) =>
  parseCodexPayload(
    JSON.stringify({
      hook_event_name: "SessionStart",
      session_id: "019a3c1e-7b2d-7c40-9f1e-3a5b6c7d8e9f",
      cwd: repo,
      model: "gpt-5-codex",
      transcript_path: null,
      permission_mode: "default",
      source: "startup",
    }),
  );

describe("Codex's OpenTelemetry overrides", () => {
  it("send the logs to Tempa's OTLP endpoint, prompts off unless the profile opts in", () => {
    expect(codexOtelOverrides({ ...TOKEN, telemetry: ON })).toEqual([
      'otel.environment="tempa"',
      "otel.log_user_prompt=false",
      'otel.exporter={otlp-http={endpoint="https://tempa.example.com/v1/otlp/v1/logs",protocol="binary"}}',
    ]);
    expect(codexOtelOverrides({ ...TOKEN, telemetry: { ...ON, log_prompts: true } })[1]).toBe(
      "otel.log_user_prompt=true",
    );
  });

  it("put the token in the environment and the overrides before the developer's arguments", () => {
    const lines = codexOtelLines({ ...TOKEN, telemetry: ON });
    expect(lines[0]).toBe("export OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20t");
    expect(lines[1]).toMatch(
      /^set -- -c 'otel\.environment="tempa"' -c otel\.log_user_prompt=false -c '.*' "\$@"$/,
    );
    expect(lines.join("\n").match(/Bearer/g)).toHaveLength(1);
    expect(codexOtelLines({ ...TOKEN, telemetry: { ...ON, enabled: false } })).toEqual([]);
  });
});

describe("tempa otel-env --harness codex", () => {
  it("prints the lines for the repo's token, asked for as Codex", async () => {
    const { ctx, tokens } = setup();
    expect(await run(["otel-env", "--harness", "codex"], ctx)).toBe(0);
    expect(ctx.out[0]).toBe("export OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20ttk-1");
    expect(ctx.out[1]).toContain("otel.exporter=");
    expect(JSON.parse(tokens[0]?.body ?? "{}")).toEqual({
      repo: "git@github.com:Devleaps/shop.git",
      harness: "codex",
    });
  });

  it("prints nothing when the profile turns telemetry off or there is no token", async () => {
    const off = setup({ ...ON, enabled: false });
    expect(await run(["otel-env", "--harness", "codex"], off.ctx)).toBe(0);
    expect(off.ctx.out).toEqual([]);
    const offline = setup();
    offline.ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    expect(await run(["otel-env", "--harness", "codex"], offline.ctx)).toBe(0);
    expect(offline.ctx.err.join("\n")).toContain("no telemetry for this Codex session");
  });
});

describe("the codex wrapper", () => {
  it("is a user-level file of the Codex render, the same for every repo, with no token in it", () => {
    const plan = codexRenderer.plan(SIGNED_EXAMPLE, { cli: "tempa" });
    const script = plan.files.find((f) => f.path === CODEX_OTEL_SCRIPT);
    expect(script).toMatchObject({ kind: "telemetry", target: "user" });
    expect(
      codexRenderer.plan({ ...SIGNED_EXAMPLE, version: "other" }, { cli: "tempa" }).files,
    ).toContainEqual(script);
    expect(script?.content).not.toMatch(/Bearer/);
  });

  // A POSIX shell script: Windows has its own (TEMPA-115).
  it.skipIf(process.platform === "win32")(
    "starts codex with the overrides and the token, and plainly when tempa fails",
    () => {
      const dir = tempDir();
      const bin = join(dir, "bin");
      mkdirSync(bin);
      writeFileSync(
        join(bin, "codex"),
        '#!/bin/sh\necho "headers=${OTEL_EXPORTER_OTLP_HEADERS:-unset} args=$*"\n',
      );
      const lines = codexOtelLines({ ...TOKEN, telemetry: ON });
      writeFileSync(join(bin, "fake-tempa"), `#!/bin/sh\ncat <<'EOF'\n${lines.join("\n")}\nEOF\n`);
      writeFileSync(join(bin, "failing-tempa"), "#!/bin/sh\nexit 1\n");
      for (const f of ["codex", "fake-tempa", "failing-tempa"]) chmodSync(join(bin, f), 0o755);
      const call = (cli: string) => {
        const script = join(dir, `${cli}.sh`);
        writeFileSync(script, codexOtelScript(join(bin, cli)).content);
        return execFileSync(
          "sh",
          ["-c", `. '${script}'; codex exec "fix it"; echo "after=\${OTEL_EXPORTER_OTLP_HEADERS:-unset}"`],
          {
            encoding: "utf8",
            env: { PATH: `${bin}:/usr/bin:/bin` },
          },
        );
      };
      expect(call("fake-tempa")).toBe(
        'headers=Authorization=Bearer%20t args=-c otel.environment="tempa" -c otel.log_user_prompt=false ' +
          '-c otel.exporter={otlp-http={endpoint="https://tempa.example.com/v1/otlp/v1/logs",protocol="binary"}} ' +
          "exec fix it\nafter=unset\n",
      );
      expect(call("failing-tempa")).toBe("headers=unset args=exec fix it\nafter=unset\n");
    },
  );

  // zsh's `exec codex` ran the function again until FUNCNEST (TEMPA-195): every shell a developer loads it from.
  const shells = ["/bin/sh", "/bin/bash", "/bin/zsh"].filter((s) => existsSync(s));
  it.skipIf(process.platform === "win32").each(shells)("starts the real codex from %s", (shell) => {
    const bin = join(tempDir(), "bin");
    mkdirSync(bin);
    writeFileSync(join(bin, "codex"), '#!/bin/sh\necho "codex $*"\n');
    writeFileSync(join(bin, "failing-tempa"), "#!/bin/sh\nexit 1\n");
    for (const f of ["codex", "failing-tempa"]) chmodSync(join(bin, f), 0o755);
    const script = join(bin, "codex-otel.sh");
    writeFileSync(script, codexOtelScript(join(bin, "failing-tempa")).content);
    const out = execFileSync(shell, ["-c", `. '${script}'; codex exec hi; type codex`], {
      encoding: "utf8",
      env: { PATH: `${bin}:/usr/bin:/bin` },
    });
    expect(out.split("\n")[0]).toBe("codex exec hi");
    // The developer's shell keeps the function.
    expect(out).toMatch(/codex is (a shell function|a function)|codex \(\)/);
  });

  it("is written into the home directory at Codex's session start", async () => {
    const { ctx, repo } = setup();
    await codexAdapter.handle(ctx, start(repo));
    const script = join(ctx.home, CODEX_OTEL_SCRIPT);
    expect(existsSync(script)).toBe(true);
    expect(readFileSync(script, "utf8")).toContain("otel-env --harness codex");
  });
});

describe("the Codex harness version", () => {
  it("reports what codex --version said last in heartbeats", async () => {
    const { ctx, cp, repo } = setup();
    mkdirSync(ctx.tempaHome, { recursive: true });
    writeFileSync(join(ctx.tempaHome, "state.json"), JSON.stringify({ codex_version: "0.50.0" }));
    const stop = parseCodexPayload(
      JSON.stringify({
        hook_event_name: "Stop",
        session_id: "s1",
        turn_id: "t",
        cwd: repo,
        model: "gpt-5-codex",
        transcript_path: null,
        permission_mode: "default",
        stop_hook_active: false,
      }),
    );
    await codexAdapter.handle(ctx, stop);
    const beat = cp.calls.find((c) => c.url.pathname === "/v1/heartbeat");
    expect(JSON.parse(beat?.body ?? "{}")).toMatchObject({ harness: "codex", harness_version: "0.50.0" });
  });
});
