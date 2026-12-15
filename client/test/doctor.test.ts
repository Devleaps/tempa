import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { doctorCommand } from "../src/commands/doctor.js";
import type { CheckResult, ExecFn } from "../src/doctor.js";
import {
  compareVersions,
  decisionLatencyCheck,
  defaultExec,
  runChecks,
  tempaOnPathCheck,
} from "../src/doctor.js";
import { gitInfo } from "../src/git.js";
import { repoContext, syncProfile } from "../src/sync.js";
import { antigravityRenderer } from "../src/render/antigravity.js";
import { codexRenderer } from "../src/render/codex.js";
import { copilotRenderer } from "../src/render/copilot.js";
import { renderProfile, renderSession } from "../src/render/index.js";
import { FakeControlPlane, seedLogin, telemetryTokenBody, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const pluginDir = fileURLToPath(new URL("../../plugins/core", import.meta.url));

function fakeExec(options: { claude?: string | null; plugins?: unknown[] } = {}): ExecFn {
  return async (command, args, opts) => {
    if (command === "claude" && args[0] === "--version") {
      return options.claude === null
        ? { code: null, stdout: "", stderr: "ENOENT" }
        : { code: 0, stdout: `${options.claude ?? "2.1.302"} (Claude Code)\n`, stderr: "" };
    }
    if (command === "claude" && args[0] === "plugin") {
      return { code: 0, stdout: JSON.stringify(options.plugins ?? []), stderr: "" };
    }
    return defaultExec(command, args, opts);
  };
}

async function healthy() {
  const ctx = testContext();
  // Windows PowerShell, which the launcher check runs, needs the session's variables (TEMPA-115).
  if (process.platform === "win32") {
    ctx.env = { ...process.env, ...ctx.env };
    ctx.platform = "win32"; // the test context says linux; the launcher check runs for real here
  }
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/telemetry/token"] = () => ({ json: telemetryTokenBody(ctx.clock.now) });
  cp.extra["POST /v1/decide"] = () => ({ json: { decision: "allow" } });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  // tempa on PATH, and the paths the launcher reads
  const bin = tempDir();
  const cli = join(bin, "tempa");
  writeFileSync(cli, "console.log('0.1.0')\n");
  chmodSync(cli, 0o755);
  // On Windows the wrapper PowerShell and cmd run, next to the Git Bash one (install-cli installs both there).
  if (process.platform === "win32") writeFileSync(join(bin, "tempa.cmd"), "@echo off\n");
  ctx.env.PATH = bin;
  ctx.env.TEMPA_HOME = ctx.tempaHome;
  mkdirSync(ctx.tempaHome, { recursive: true });
  writeFileSync(join(ctx.tempaHome, "node-path"), `${process.execPath}\n`);
  writeFileSync(join(ctx.tempaHome, "cli-path"), `${cli}\n`);
  // Claude Code settings with the plugin enabled and the telemetry env
  mkdirSync(join(ctx.home, ".claude"), { recursive: true });
  writeFileSync(
    join(ctx.home, ".claude", "settings.json"),
    JSON.stringify({
      enabledPlugins: { "tempa@devleaps": true },
      otelHeadersHelper: "tempa otel-headers",
      env: { CLAUDE_CODE_ENABLE_TELEMETRY: "1", OTEL_EXPORTER_OTLP_ENDPOINT: "https://otel.example.test" },
    }),
  );
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  const synced = await syncProfile(ctx, repoContext(repo));
  renderProfile(repoContext(repo), synced.profile, ctx.now);
  const exec = fakeExec({ plugins: [{ id: "tempa@devleaps", enabled: true, installPath: pluginDir }] });
  return { ctx, cp, repo, exec };
}

const byName = (results: CheckResult[]) => Object.fromEntries(results.map((r) => [r.name, r]));

describe("tempa on PATH", () => {
  const bin = (...names: string[]) => {
    const dir = tempDir();
    for (const name of names) {
      writeFileSync(join(dir, name), "x\n");
      chmodSync(join(dir, name), 0o755);
    }
    return dir;
  };
  const windows = (dir: string) => ({ PATH: dir, PATHEXT: ".COM;.EXE;.BAT;.CMD" });

  it("warns on Windows when only the Git Bash wrapper is there: PowerShell and cmd cannot run it", () => {
    const check = tempaOnPathCheck(windows(bin("tempa")), "win32");
    expect(check).toMatchObject({ name: "tempa on PATH", status: "warn" });
    expect(check.detail).toContain("PowerShell and cmd");
    expect(check.fix).toContain("tempa.cmd");
  });

  it("passes on Windows with tempa.cmd", () => {
    const dir = bin("tempa", "tempa.cmd");
    expect(tempaOnPathCheck(windows(dir), "win32")).toMatchObject({
      status: "pass",
      detail: join(dir, "tempa.cmd"),
    });
  });

  it("passes the extensionless wrapper elsewhere", () => {
    const dir = bin("tempa");
    expect(tempaOnPathCheck({ PATH: dir }, "darwin")).toMatchObject({
      status: "pass",
      detail: join(dir, "tempa"),
    });
  });
});

describe("decision latency", () => {
  it("passes well inside the hook's budget", () => {
    expect(decisionLatencyCheck({ firstRequestMs: 420.4, decideMs: 95.2 }, 3000)).toEqual({
      name: "Decision latency",
      status: "pass",
      detail: "first request 420 ms (new connection), /v1/decide 95 ms; a hook waits 3000 ms",
    });
  });

  it("warns close to the budget: a slow first connection is what every hook pays", () => {
    const check = decisionLatencyCheck({ firstRequestMs: 2300, decideMs: 80 }, 3000);
    expect(check).toMatchObject({ status: "warn" });
    expect(check.detail).toContain("close to the limit");
    expect(check.fix).toContain("decide_timeout_ms");
  });

  it("fails past the budget: hooks then answer from the offline rules", () => {
    const check = decisionLatencyCheck({ firstRequestMs: 200, decideMs: 3100 }, 3000);
    expect(check).toMatchObject({ status: "fail" });
    expect(check.detail).toContain("hooks fall back to the offline rules");
  });

  it("warns when /v1/decide does not answer", () => {
    const check = decisionLatencyCheck({ firstRequestMs: 300, error: "timed out after 10000 ms" }, 3000);
    expect(check).toMatchObject({ status: "warn" });
    expect(check.detail).toContain("timed out after 10000 ms");
    expect(check.fix).toContain("proxy");
  });
});

describe("tempa doctor", () => {
  it("passes on a healthy setup and exits 0", async () => {
    const { ctx, repo, exec } = await healthy();
    const results = await runChecks(ctx, { exec, repoDir: repo });
    expect(results.filter((r) => r.status !== "pass")).toEqual([]);
    expect(results.map((r) => r.name)).toEqual([
      "Node.js",
      "tempa on PATH",
      "Harnesses",
      "Claude Code",
      "Claude config",
      "Plugin",
      "Minimal PATH launch",
      "Login",
      "Endpoint",
      "CLI version",
      "Profile",
      "Local policies",
      "Decision latency",
      "Rendered files",
      "Git exclude",
      "Telemetry",
    ]);
    expect(byName(results)["Minimal PATH launch"]?.detail).toContain("starts tempa 0.1.0");
    expect(byName(results)["Local policies"]?.detail).toBe(
      "the profile has no policy module: /v1/decide decides shell calls",
    );
    ctx.cwd = repo;
    expect(await doctorCommand({ exec })(ctx, { positionals: [], options: {} })).toBe(0);
    expect(ctx.out.at(-1)).toBe("All checks passed.");
    // Twice the real launcher: on Windows two PowerShell starts (TEMPA-115).
  }, 60_000);

  it("reports each problem with a fix and exits 1", async () => {
    const { ctx, repo } = await healthy();
    const exec = fakeExec({ claude: "2.1.200", plugins: [] });
    writeFileSync(join(repo, ".claude/rules/tempa-python-fastapi.md"), "edited\n");
    const info = gitInfo(repo);
    if (info) writeFileSync(info.excludePath, "");
    writeFileSync(join(ctx.home, ".claude", "settings.json"), "{}");
    ctx.env.PATH = "";
    ctx.cwd = repo;
    const code = await doctorCommand({ exec })(ctx, { positionals: [], options: {} });
    expect(code).toBe(1);
    const text = ctx.out.join("\n");
    expect(text).toContain("[warn] tempa on PATH");
    expect(text).toContain("Fix: /tempa:install-cli in Claude Code, or copy the plugin's scripts/tempa");
    expect(text).toContain("[FAIL] Claude Code          2.1.200 ignores onFailure");
    expect(text).toContain("[FAIL] Plugin               tempa@devleaps is not installed");
    expect(text).toContain(
      "Fix: claude plugin marketplace add Devleaps/tempa-claude-code && claude plugin install tempa@devleaps",
    );
    expect(text).toContain("[FAIL] Rendered files       .claude/rules/tempa-python-fastapi.md changed");
    expect(text).toContain("[FAIL] Git exclude");
    expect(text).toContain("[FAIL] Telemetry");
    // every failing check has a fix line right after it
    const lines = ctx.out;
    lines.forEach((line, i) => {
      if (line.startsWith("[FAIL]")) expect(lines[i + 1]).toMatch(/^\s+Fix: /);
    });
  });

  it("checks that a shell profile loads the Copilot telemetry wrapper (TEMPA-165)", async () => {
    const { ctx, repo, exec } = await healthy();
    const profile = (await syncProfile(ctx, repoContext(repo))).profile;
    const check = async () =>
      byName(await runChecks(ctx, { exec, repoDir: repo }))["Telemetry (GitHub Copilot)"];
    renderProfile(repoContext(repo), profile, ctx.now, copilotRenderer);
    expect(await check()).toMatchObject({ status: "warn", fix: "tempa sync --harness copilot" });
    renderProfile(repoContext(repo), profile, ctx.now, copilotRenderer, renderSession(ctx, "copilot"));
    expect(await check()).toMatchObject({
      status: "warn",
      detail: "no shell profile loads the copilot wrapper",
    });
    writeFileSync(join(ctx.home, ".zshrc"), '. "$HOME/.tempa/copilot-otel.sh"\n');
    expect(await check()).toMatchObject({ status: "pass", detail: "copilot wrapper loaded from ~/.zshrc" });
  });

  it("checks Copilot's render too once there is one (TEMPA-162)", async () => {
    const { ctx, repo, exec } = await healthy();
    const profile = (await syncProfile(ctx, repoContext(repo))).profile;
    renderProfile(repoContext(repo), profile, ctx.now, copilotRenderer);
    expect(
      byName(await runChecks(ctx, { exec, repoDir: repo }))["Rendered files (GitHub Copilot)"],
    ).toMatchObject({ status: "pass" });
    writeFileSync(join(repo, ".github/instructions/tempa-python-fastapi.instructions.md"), "edited\n");
    const results = byName(await runChecks(ctx, { exec, repoDir: repo }));
    expect(results["Rendered files (GitHub Copilot)"]).toMatchObject({
      status: "fail",
      detail: ".github/instructions/tempa-python-fastapi.instructions.md changed",
    });
    expect(results["Rendered files (GitHub Copilot)"]?.fix).toMatch(/^tempa sync --harness copilot/);
    expect(results["Git exclude (GitHub Copilot)"]).toMatchObject({ status: "pass" });
    expect(results["Rendered files"]).toMatchObject({ status: "pass" });
  });

  it("checks Codex's render too once there is one (TEMPA-144)", async () => {
    const { ctx, repo, exec } = await healthy();
    const profile = (await syncProfile(ctx, repoContext(repo))).profile;
    renderProfile(repoContext(repo), profile, ctx.now, codexRenderer);
    expect(byName(await runChecks(ctx, { exec, repoDir: repo }))["Rendered files (Codex)"]).toMatchObject({
      status: "pass",
    });
    writeFileSync(join(repo, "AGENTS.md"), "edited\n");
    const results = byName(await runChecks(ctx, { exec, repoDir: repo }));
    expect(results["Rendered files (Codex)"]).toMatchObject({ status: "fail", detail: "AGENTS.md changed" });
    expect(results["Rendered files (Codex)"]?.fix).toMatch(/^tempa sync --harness codex/);
    // The codex wrapper (TEMPA-147) was not rendered here: no session, so no CLI command line.
    expect(results["Telemetry (Codex)"]).toMatchObject({ status: "warn", fix: "tempa sync --harness codex" });
  });

  it("checks Antigravity's render too once there is one (TEMPA-180)", async () => {
    const { ctx, repo, exec } = await healthy();
    const profile = (await syncProfile(ctx, repoContext(repo))).profile;
    renderProfile(repoContext(repo), profile, ctx.now, antigravityRenderer);
    const rule = ".agents/rules/tempa-python-fastapi.md";
    expect(
      byName(await runChecks(ctx, { exec, repoDir: repo }))["Rendered files (Antigravity)"],
    ).toMatchObject({
      status: "pass",
    });
    writeFileSync(join(repo, rule), "edited\n");
    const results = byName(await runChecks(ctx, { exec, repoDir: repo }));
    expect(results["Rendered files (Antigravity)"]).toMatchObject({
      status: "fail",
      detail: `${rule} changed`,
    });
    expect(results["Rendered files (Antigravity)"]?.fix).toMatch(/^tempa sync --harness antigravity/);
    expect(results["Git exclude (Antigravity)"]).toMatchObject({ status: "pass" });
  });

  it("fails login, endpoint and profile when offline and logged out", async () => {
    const ctx = testContext();
    const results = byName(await runChecks(ctx, { exec: fakeExec({ claude: null }), repoDir: tempDir() }));
    expect(results.Login).toMatchObject({ status: "fail", fix: "tempa login" });
    expect(results.Endpoint?.status).toBe("fail");
    expect(results.Profile).toMatchObject({ status: "fail", fix: "tempa sync" });
    expect(results["Claude Code"]?.status).toBe("fail");
    expect(results["Rendered files"]).toMatchObject({
      status: "pass",
      detail: "not a git repo: nothing is rendered here",
    });
  });

  it("flags an expired profile and a disabled plugin", async () => {
    const { ctx, repo } = await healthy();
    ctx.clock.now += 8 * 86_400_000;
    const exec = fakeExec({ plugins: [{ id: "tempa@devleaps", enabled: false, installPath: pluginDir }] });
    const results = byName(await runChecks(ctx, { exec, repoDir: repo }));
    expect(results.Profile?.status).toBe("fail");
    expect(results.Profile?.detail).toContain("expired");
    expect(results.Plugin).toMatchObject({ status: "fail", fix: "claude plugin enable tempa@devleaps" });
  });

  it("is a registered command", async () => {
    const ctx = testContext();
    expect(await run(["doctor", "--bogus"], ctx)).toBe(2);
  });

  it("compares versions numerically", () => {
    expect(compareVersions("2.1.302", "2.1.295")).toBe(1);
    expect(compareVersions("2.1.29", "2.1.295")).toBe(-1);
    expect(compareVersions("2.1.295", "2.1.295")).toBe(0);
  });
});
