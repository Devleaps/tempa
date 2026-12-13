// Claude Code reads its user settings and plugins from CLAUDE_CONFIG_DIR when it is set (code.claude.com/docs/en/env-vars):
// Tempa writes, cleans and checks the same folder.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import {
  claudeConfig,
  claudeSettingsFile,
  configDirOfPlugin,
  resolveConfigDir,
} from "../src/claude-config.js";
import { run } from "../src/cli.js";
import type { CheckResult, ExecFn } from "../src/doctor.js";
import { defaultExec, runChecks } from "../src/doctor.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { detectHarnesses } from "../src/setup.js";
import { FakeControlPlane, seedLogin, telemetryTokenBody, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const readJson = (path: string) => JSON.parse(readFileSync(path, "utf8")) as Record<string, unknown>;

describe("resolveConfigDir", () => {
  const mac = { home: "/Users/dev", cwd: "/Users/dev/code/app", platform: "darwin" as const };
  const win = { home: "C:\\Users\\dev", cwd: "C:\\Users\\dev\\code\\app", platform: "win32" as const };

  it("is undefined when the variable is unset or blank", () => {
    expect(resolveConfigDir(undefined, mac)).toBeUndefined();
    expect(resolveConfigDir("", mac)).toBeUndefined();
    expect(resolveConfigDir("  ", win)).toBeUndefined();
  });

  it("keeps an absolute path, on macOS, Linux and Windows", () => {
    expect(resolveConfigDir("/Users/dev/.claude-work", mac)).toBe("/Users/dev/.claude-work");
    expect(resolveConfigDir("/Users/dev/.claude-work/", mac)).toBe("/Users/dev/.claude-work");
    expect(resolveConfigDir("C:\\Users\\dev\\.claude-work", win)).toBe("C:\\Users\\dev\\.claude-work");
    expect(resolveConfigDir("C:/Users/dev/.claude-work", win)).toBe("C:\\Users\\dev\\.claude-work");
  });

  it("expands a leading ~ to the home directory", () => {
    expect(resolveConfigDir("~/.claude-work", mac)).toBe("/Users/dev/.claude-work");
    expect(resolveConfigDir("~", mac)).toBe("/Users/dev");
    expect(resolveConfigDir("~\\.claude-work", win)).toBe("C:\\Users\\dev\\.claude-work");
    expect(resolveConfigDir("~/.claude-work", win)).toBe("C:\\Users\\dev\\.claude-work");
  });

  it("resolves a relative path against the working directory", () => {
    expect(resolveConfigDir("claude-cfg", mac)).toBe("/Users/dev/code/app/claude-cfg");
    expect(resolveConfigDir(".\\claude-cfg", win)).toBe("C:\\Users\\dev\\code\\app\\claude-cfg");
  });
});

describe("configDirOfPlugin", () => {
  it("finds the config folder above Claude Code's plugin cache", () => {
    expect(configDirOfPlugin("/Users/dev/.claude-work/plugins/cache/devleaps/tempa/0.1.7")).toBe(
      "/Users/dev/.claude-work",
    );
    expect(configDirOfPlugin("C:\\Users\\dev\\.claude-work\\plugins\\cache\\devleaps\\tempa\\0.1.7")).toBe(
      "C:\\Users\\dev\\.claude-work",
    );
  });

  it("is undefined for any other folder", () => {
    expect(configDirOfPlugin("/Users/dev/code/tempa/plugins/core")).toBeUndefined();
    expect(configDirOfPlugin("/Users/dev/.copilot/installed-plugins/devleaps/tempa")).toBeUndefined();
  });
});

describe("claudeConfig", () => {
  it("is ~/.claude when CLAUDE_CONFIG_DIR is not set", () => {
    const ctx = testContext();
    expect(claudeConfig(ctx)).toEqual({ dir: join(ctx.home, ".claude"), source: "default" });
  });

  it("follows CLAUDE_CONFIG_DIR", () => {
    const ctx = testContext();
    const dir = join(ctx.home, ".claude-work");
    ctx.env.CLAUDE_CONFIG_DIR = dir;
    expect(claudeConfig(ctx)).toEqual({ dir, source: "env", raw: dir });
  });

  it("follows a Windows CLAUDE_CONFIG_DIR, and finds settings.json in it", () => {
    const ctx = testContext({ platform: "win32", home: "C:\\Users\\dev", cwd: "C:\\Users\\dev" });
    ctx.env.CLAUDE_CONFIG_DIR = "C:\\Users\\dev\\.claude-work";
    expect(claudeSettingsFile(ctx)).toBe("C:\\Users\\dev\\.claude-work\\settings.json");
    delete ctx.env.CLAUDE_CONFIG_DIR;
    expect(claudeSettingsFile(ctx)).toBe("C:\\Users\\dev\\.claude\\settings.json");
  });
});

/** A logged-in device whose profile has telemetry on, and a repo. */
function setup() {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  cp.extra["POST /v1/telemetry/token"] = () => ({ json: telemetryTokenBody(ctx.clock.now) });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  ctx.cwd = repo;
  const work = join(ctx.home, ".claude-work");
  return { ctx, cp, repo, work, defaultSettings: join(ctx.home, ".claude", "settings.json") };
}

function sessionStart(repo: string): HookPayload {
  const raw = JSON.parse(
    readFileSync(new URL("./fixtures/claude-code/session-start.json", import.meta.url), "utf8"),
  ) as HookPayload;
  return { ...raw, cwd: repo };
}

describe("telemetry settings under CLAUDE_CONFIG_DIR", () => {
  it("are written to $CLAUDE_CONFIG_DIR/settings.json, not ~/.claude/settings.json", async () => {
    const { ctx, work, defaultSettings } = setup();
    ctx.env.CLAUDE_CONFIG_DIR = work;
    expect(await run(["sync"], ctx)).toBe(0);
    expect(readJson(join(work, "settings.json"))).toMatchObject({
      otelHeadersHelper: "tempa otel-headers",
      env: { CLAUDE_CODE_ENABLE_TELEMETRY: "1" },
    });
    expect(existsSync(defaultSettings)).toBe(false);
  });

  it("are written by the SessionStart hook into the folder Claude Code runs with", async () => {
    const { ctx, repo, work, defaultSettings } = setup();
    ctx.env.CLAUDE_CONFIG_DIR = work;
    await handleClaudeCodeHook(ctx, sessionStart(repo));
    expect(readJson(join(work, "settings.json")).otelHeadersHelper).toBe("tempa otel-headers");
    expect(existsSync(defaultSettings)).toBe(false);
  });

  it("follow the plugin's folder when Claude Code scrubbed CLAUDE_CONFIG_DIR from the hook", async () => {
    const { ctx, repo, work, defaultSettings } = setup();
    ctx.env.CLAUDE_PLUGIN_ROOT = join(work, "plugins", "cache", "devleaps", "tempa", "0.1.7");
    await handleClaudeCodeHook(ctx, sessionStart(repo));
    expect(readJson(join(work, "settings.json")).otelHeadersHelper).toBe("tempa otel-headers");
    expect(existsSync(defaultSettings)).toBe(false);
  });

  it("go back to ~/.claude once Claude Code runs without CLAUDE_CONFIG_DIR", async () => {
    const { ctx, repo, work, defaultSettings } = setup();
    ctx.env.CLAUDE_CONFIG_DIR = work;
    await handleClaudeCodeHook(ctx, sessionStart(repo));
    delete ctx.env.CLAUDE_CONFIG_DIR;
    await handleClaudeCodeHook(ctx, sessionStart(repo));
    expect(claudeConfig(ctx).source).toBe("default");
    expect(readJson(defaultSettings).otelHeadersHelper).toBe("tempa otel-headers");
  });

  it("are found by tempa sync and logout in a terminal without the variable, after the hook ran", async () => {
    const { ctx, repo, work, defaultSettings } = setup();
    ctx.env.CLAUDE_CONFIG_DIR = work;
    await handleClaudeCodeHook(ctx, sessionStart(repo));
    delete ctx.env.CLAUDE_CONFIG_DIR;
    expect(claudeConfig(ctx)).toEqual({ dir: work, source: "hook" });
    expect(await run(["sync"], ctx)).toBe(0);
    expect(existsSync(defaultSettings)).toBe(false);
    expect(await run(["logout"], ctx)).toBe(0);
    expect(readJson(join(work, "settings.json"))).toEqual({});
    expect(ctx.out.join("\n")).toContain(
      `Removed Tempa's telemetry settings from ${join(work, "settings.json")}`,
    );
  });

  it("are removed by logout from every folder Tempa wrote them to", async () => {
    const { ctx, work, defaultSettings } = setup();
    expect(await run(["sync"], ctx)).toBe(0);
    ctx.env.CLAUDE_CONFIG_DIR = work;
    expect(await run(["sync"], ctx)).toBe(0);
    delete ctx.env.CLAUDE_CONFIG_DIR;
    expect(await run(["logout"], ctx)).toBe(0);
    expect(readJson(defaultSettings)).toEqual({});
    expect(readJson(join(work, "settings.json"))).toEqual({});
  });

  it("are cleaned with their backup by tempa clean --all", async () => {
    const { ctx, work } = setup();
    mkdirSync(work, { recursive: true });
    writeFileSync(join(work, "settings.json"), JSON.stringify({ model: "opus" }));
    ctx.env.CLAUDE_CONFIG_DIR = work;
    expect(await run(["sync"], ctx)).toBe(0);
    expect(existsSync(join(work, "settings.json.tempa-backup"))).toBe(true);
    expect(await run(["clean", "--all"], ctx)).toBe(0);
    expect(readJson(join(work, "settings.json"))).toEqual({ model: "opus" });
    expect(existsSync(join(work, "settings.json.tempa-backup"))).toBe(false);
  });
});

describe("tempa doctor with CLAUDE_CONFIG_DIR", () => {
  /** Claude Code's settings, plugin enabled and telemetry configured, in `dir`; `claude plugin list` reads `dir` too. */
  function claudeIn(dir: string): { exec: ExecFn; listedWith: (string | undefined)[] } {
    mkdirSync(join(dir, "plugins", "cache", "devleaps", "tempa", "0.1.7"), { recursive: true });
    writeFileSync(
      join(dir, "settings.json"),
      JSON.stringify({
        enabledPlugins: { "tempa@devleaps": true },
        otelHeadersHelper: "tempa otel-headers",
        env: { CLAUDE_CODE_ENABLE_TELEMETRY: "1", OTEL_EXPORTER_OTLP_ENDPOINT: "https://otel.example.test" },
      }),
    );
    const listedWith: (string | undefined)[] = [];
    const exec: ExecFn = async (command, args, opts) => {
      if (command === "claude" && args[0] === "--version")
        return { code: 0, stdout: "2.1.302\n", stderr: "" };
      if (command === "claude" && args[0] === "plugin") {
        const used = opts?.env?.CLAUDE_CONFIG_DIR;
        listedWith.push(used);
        const plugins = used === dir ? [{ id: "tempa@devleaps", enabled: true }] : [];
        return { code: 0, stdout: JSON.stringify(plugins), stderr: "" };
      }
      return defaultExec(command, args, opts);
    };
    return { exec, listedWith };
  }

  const byName = (results: CheckResult[]) => Object.fromEntries(results.map((r) => [r.name, r]));

  it("checks the folder CLAUDE_CONFIG_DIR names and says so", async () => {
    const { ctx, repo, work } = setup();
    ctx.env.CLAUDE_CONFIG_DIR = work;
    const { exec } = claudeIn(work);
    const checks = byName(await runChecks(ctx, { exec, repoDir: repo }));
    expect(checks["Claude config"]).toMatchObject({ status: "pass" });
    expect(checks["Claude config"]?.detail).toContain(work);
    expect(checks["Claude config"]?.detail).toContain("CLAUDE_CONFIG_DIR");
    expect(checks.Plugin?.status).toBe("pass");
    expect(checks.Telemetry?.status).toBe("pass");
  });

  it("checks the folder Claude Code's hook ran with when the terminal does not set the variable", async () => {
    const { ctx, repo, work } = setup();
    const { exec, listedWith } = claudeIn(work);
    ctx.env.CLAUDE_CONFIG_DIR = work;
    await handleClaudeCodeHook(ctx, sessionStart(repo));
    delete ctx.env.CLAUDE_CONFIG_DIR;
    const checks = byName(await runChecks(ctx, { exec, repoDir: repo }));
    expect(checks["Claude config"]?.status).toBe("pass");
    expect(checks["Claude config"]?.detail).toContain(work);
    expect(checks["Claude config"]?.detail).toContain("not set in this terminal");
    expect(listedWith).toContain(work);
    expect(checks.Plugin?.status).toBe("pass");
    expect(checks.Telemetry?.status).toBe("pass");
  });

  it("finds a plugin installed in another Claude config folder instead of failing", async () => {
    const { ctx, repo, work } = setup();
    const { exec } = claudeIn(work);
    const checks = byName(await runChecks(ctx, { exec, repoDir: repo }));
    expect(checks["Claude config"]?.status).toBe("warn");
    expect(checks["Claude config"]?.detail).toContain(work);
    expect(checks["Claude config"]?.fix).toContain(`CLAUDE_CONFIG_DIR=${work}`);
    expect(checks.Plugin?.status).toBe("pass");
    expect(checks.Telemetry?.status).toBe("pass");
  });

  it("names the settings file it read when the telemetry block is missing", async () => {
    const { ctx, repo, work } = setup();
    ctx.env.CLAUDE_CONFIG_DIR = work;
    const { exec } = claudeIn(work);
    writeFileSync(
      join(work, "settings.json"),
      JSON.stringify({ enabledPlugins: { "tempa@devleaps": true } }),
    );
    const checks = byName(await runChecks(ctx, { exec, repoDir: repo }));
    expect(checks.Telemetry?.status).toBe("fail");
    expect(checks.Telemetry?.detail).toContain(join(work, "settings.json"));
  });

  it("warns when the variable is not an absolute path", async () => {
    const { ctx, repo } = setup();
    ctx.env.CLAUDE_CONFIG_DIR = "~/.claude-work";
    const { exec } = claudeIn(join(ctx.home, ".claude-work"));
    const checks = byName(await runChecks(ctx, { exec, repoDir: repo }));
    expect(checks["Claude config"]?.status).toBe("warn");
    expect(checks["Claude config"]?.fix).toContain("absolute path");
  });
});

describe("tempa setup with CLAUDE_CONFIG_DIR", () => {
  it("looks for Claude Code's config folder where the variable points", async () => {
    const { ctx, work } = setup();
    mkdirSync(work, { recursive: true });
    ctx.env.CLAUDE_CONFIG_DIR = work;
    ctx.env.PATH = "";
    const exec: ExecFn = async () => ({ code: null, stdout: "", stderr: "ENOENT" });
    writeFileSync(
      join(work, "settings.json"),
      JSON.stringify({ enabledPlugins: { "tempa@devleaps": true } }),
    );
    const claude = (await detectHarnesses(ctx, exec)).find((h) => h.descriptor.id === "claude-code");
    expect(claude).toMatchObject({ configDir: work, found: true, plugin: true });
  });
});
