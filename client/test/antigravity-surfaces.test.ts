// Antigravity's App, IDE and editor extensions (TEMPA-184): which surfaces are installed, Tempa's user-level hook
// group in ~/.gemini/config/hooks.json (temporary homes only), one answer per event next to the plugin's hooks, the
// hook lines in sh, without a shell and on Windows, and what tempa setup and tempa doctor say.
import { spawnSync } from "node:child_process";
import { chmodSync, copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { delimiter, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import {
  ANTIGRAVITY_USER_GROUP,
  antigravityAppPaths,
  antigravitySurfaceChecks,
  antigravityUserGroup,
  antigravityUserHooksPath,
  antigravityUserHooksState,
  antigravityUserLauncher,
  detectAntigravitySurfaces,
  needsUserHooks,
  writeAntigravityUserHooks,
} from "../src/antigravity-surfaces.js";
import { run } from "../src/cli.js";
import { setupCommand } from "../src/commands/setup.js";
import type { ExecFn } from "../src/doctor.js";
import type { Decision } from "../src/generated/index.js";
import { antigravityHookRecords, recordAntigravityHook } from "../src/hook/antigravity-hooks.js";
import { antigravityConfigDir, antigravityPluginDir, detectHarnesses } from "../src/setup.js";
import type { TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const windows = process.platform === "win32";
const PLUGIN_HOOKS = join(repoRoot, "plugins/overlays/antigravity/hooks.json");
const pluginHooks = () => JSON.parse(readFileSync(PLUGIN_HOOKS, "utf8")) as Record<string, unknown>;

type Handler = { type: string; command: string; timeout: number };
type Group = Record<string, (Handler | { matcher: string; hooks: Handler[] })[]>;

/** Every command line of a group, by event. */
function lines(group: unknown): Record<string, string> {
  return Object.fromEntries(
    Object.entries(group as Group).flatMap(([event, entries]) =>
      Array.isArray(entries)
        ? entries.flatMap((e) => ("hooks" in e ? e.hooks : [e])).map((h) => [event, h.command])
        : [],
    ),
  );
}

/** The plugin installed where Antigravity puts it: its hooks.json (and a stub launcher, when asked). */
function installPlugin(ctx: TestContext): string {
  const dir = antigravityPluginDir(ctx);
  mkdirSync(join(dir, "bin"), { recursive: true });
  copyFileSync(PLUGIN_HOOKS, join(dir, "hooks.json"));
  writeFileSync(join(dir, "plugin.json"), "{}");
  return dir;
}

function writeJson(path: string, value: unknown): void {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, `${JSON.stringify(value, null, 2)}\n`);
}

const readJson = (path: string) => JSON.parse(readFileSync(path, "utf8")) as Record<string, unknown>;

const noExec: ExecFn = async () => ({ code: 0, stdout: "", stderr: "" });

describe("Tempa's user-level group (TEMPA-184)", () => {
  it("has the plugin's events, matchers, timeouts and arguments, with the installed launcher", () => {
    const launcher = "/home/dev/.gemini/config/plugins/tempa/bin/tempa-launch.mjs";
    const plugin = pluginHooks()[ANTIGRAVITY_USER_GROUP];
    const group = antigravityUserGroup(pluginHooks(), launcher);
    expect(Object.keys(group ?? {})).toEqual(Object.keys(plugin as object));
    const ours = lines(group);
    for (const [event, line] of Object.entries(lines(plugin))) {
      expect(line).toBe(`node ./bin/tempa-launch.mjs hook --harness antigravity --event ${event}`);
      expect(ours[event]).toBe(`node ${launcher} hook --harness antigravity --event ${event}`);
    }
    // Only the command changes.
    const strip = (g: unknown) => JSON.stringify(g, (k, v: unknown) => (k === "command" ? "" : v));
    expect(strip(group)).toBe(strip(plugin));
  });

  it("is not made from hooks that are not Tempa's shape", () => {
    expect(antigravityUserGroup(undefined, "/x")).toBeUndefined();
    expect(antigravityUserGroup({ other: {} }, "/x")).toBeUndefined();
    expect(
      antigravityUserGroup(
        { tempa: { Stop: [{ type: "command", command: "sh ./x.sh", timeout: 5 }] } },
        "/x",
      ),
    ).toBeUndefined();
  });

  it("uses the launcher's absolute path, or a path relative to ~/.gemini/config where it would need quotes", () => {
    const ctx = testContext();
    expect(antigravityUserLauncher(ctx)).toBe(join(antigravityPluginDir(ctx), "bin", "tempa-launch.mjs"));
    ctx.env.GEMINI_HOME = join(tempDir(), "John Smith", ".gemini");
    expect(antigravityUserLauncher(ctx)).toBe("./plugins/tempa/bin/tempa-launch.mjs");
  });

  it("is written next to the developer's own groups, idempotently, and only with a plugin to point at", () => {
    const ctx = testContext();
    const path = antigravityUserHooksPath(ctx);
    expect(path).toBe(join(ctx.home, ".gemini", "config", "hooks.json"));
    expect(writeAntigravityUserHooks(ctx)).toBe("no-plugin");
    installPlugin(ctx);
    const mine = { Stop: [{ type: "command", command: "./notify.sh", timeout: 5 }] };
    writeJson(path, { mine });
    expect(writeAntigravityUserHooks(ctx)).toBe("missing");
    const written = readJson(path);
    expect(Object.keys(written)).toEqual(["mine", ANTIGRAVITY_USER_GROUP]);
    expect(written.mine).toEqual(mine);
    expect(lines(written[ANTIGRAVITY_USER_GROUP]).PreToolUse).toBe(
      `node ${antigravityUserLauncher(ctx)} hook --harness antigravity --event PreToolUse`,
    );
    const bytes = readFileSync(path, "utf8");
    expect(writeAntigravityUserHooks(ctx)).toBe("current");
    expect(readFileSync(path, "utf8")).toBe(bytes);
  });

  it("updates a stale group, keeps a developer's enabled: false, and leaves a file it cannot read alone", () => {
    const ctx = testContext();
    installPlugin(ctx);
    const path = antigravityUserHooksPath(ctx);
    writeJson(path, { [ANTIGRAVITY_USER_GROUP]: { enabled: false, Stop: [] } });
    expect(antigravityUserHooksState(ctx)).toBe("stale");
    expect(writeAntigravityUserHooks(ctx)).toBe("stale");
    const group = readJson(path)[ANTIGRAVITY_USER_GROUP] as Record<string, unknown>;
    expect(group.enabled).toBe(false);
    expect(Object.keys(group)).toContain("PreToolUse");
    expect(writeAntigravityUserHooks(ctx)).toBe("current");
    writeFileSync(path, "{ broken");
    expect(writeAntigravityUserHooks(ctx)).toBe("invalid");
    expect(readFileSync(path, "utf8")).toBe("{ broken");
  });
});

describe("Antigravity's surfaces (TEMPA-184)", () => {
  it("finds the CLI on the PATH, the App where it is installed and the IDE by its data folder", () => {
    const ctx = testContext();
    const bin = tempDir();
    writeFileSync(join(bin, "agy"), "#!/bin/sh\n");
    chmodSync(join(bin, "agy"), 0o755);
    ctx.env.PATH = bin;
    // Never this machine's own App.
    ctx.env.TEMPA_ANTIGRAVITY_APP = "";
    expect(detectAntigravitySurfaces(ctx, "linux")).toEqual({ cli: join(bin, "agy") });
    expect(needsUserHooks(detectAntigravitySurfaces(ctx, "linux"))).toBe(false);
    const app = join(tempDir(), "Antigravity.app");
    ctx.env.TEMPA_ANTIGRAVITY_APP = app;
    expect(detectAntigravitySurfaces(ctx, "darwin").app).toBeUndefined();
    mkdirSync(app);
    expect(detectAntigravitySurfaces(ctx, "darwin").app).toBe(app);
    ctx.env.TEMPA_ANTIGRAVITY_APP = "";
    mkdirSync(join(ctx.home, ".gemini", "antigravity-ide"), { recursive: true });
    const linux = detectAntigravitySurfaces(ctx, "linux");
    expect(linux.ide).toBe(join(ctx.home, ".gemini", "antigravity-ide"));
    expect(needsUserHooks(linux)).toBe(true);
  });

  it("looks for the App in Applications on macOS and under LOCALAPPDATA on Windows", () => {
    const ctx = testContext();
    expect(antigravityAppPaths(ctx, "darwin")).toEqual([
      "/Applications/Antigravity.app",
      join(ctx.home, "Applications", "Antigravity.app"),
    ]);
    ctx.env.LOCALAPPDATA = tempDir();
    expect(antigravityAppPaths(ctx, "win32")).toEqual([
      join(ctx.env.LOCALAPPDATA, "Programs", "Antigravity", "Antigravity.exe"),
    ]);
    // On Linux the App is a tarball: found by `antigravity` on the PATH.
    expect(antigravityAppPaths(ctx, "linux")).toEqual([]);
    const bin = tempDir();
    writeFileSync(join(bin, "antigravity"), "#!/bin/sh\n");
    chmodSync(join(bin, "antigravity"), 0o755);
    ctx.env.PATH = bin;
    expect(detectAntigravitySurfaces(ctx, "linux").app).toBe(join(bin, "antigravity"));
  });
});

/** A machine with Antigravity's config folder, optionally `agy`, the plugin and the IDE. */
function machine(options: { agy?: boolean; plugin?: boolean; ide?: boolean } = {}): TestContext {
  const ctx = testContext();
  const bin = tempDir();
  if (options.agy) {
    writeFileSync(join(bin, "agy"), "#!/bin/sh\n");
    chmodSync(join(bin, "agy"), 0o755);
  }
  ctx.env.PATH = bin;
  ctx.env.TEMPA_ANTIGRAVITY_APP = "";
  mkdirSync(antigravityConfigDir(ctx), { recursive: true });
  if (options.plugin) installPlugin(ctx);
  if (options.ide) mkdirSync(join(ctx.home, ".gemini", "antigravity-ide"), { recursive: true });
  return ctx;
}

const setup = (ctx: TestContext, options: Record<string, string | true>) =>
  setupCommand({ exec: noExec })(ctx, { positionals: [], options });

describe("tempa setup --harness antigravity (TEMPA-184)", () => {
  it("clones the released plugin into the plugins folder when there is no agy", async () => {
    const found = (await detectHarnesses(machine(), noExec)).find((h) => h.descriptor.id === "antigravity");
    expect(found?.install.map((argv) => argv.slice(0, 7).join(" "))).toEqual([
      "git clone --branch plugin-release-antigravity --depth 1 https://github.com/Devleaps/tempa.git",
    ]);
    expect(found?.install[0]?.[7]).toMatch(/[\\/]\.gemini[\\/]config[\\/]plugins[\\/]tempa$/);
  });

  it("writes the user-level group with --yes where the IDE is, keeping the developer's hooks", async () => {
    const ctx = machine({ agy: true, plugin: true, ide: true });
    writeJson(antigravityUserHooksPath(ctx), { mine: { Stop: [] } });
    expect(await setup(ctx, { harness: "antigravity" })).toBe(0);
    const said = ctx.out.join("\n");
    expect(said).toContain("Antigravity (antigravity): found");
    expect(said).not.toContain("Claude Code");
    expect(said).toContain("User-level hooks: to add");
    expect(said).toContain("Run tempa setup --yes to write it");
    expect(Object.keys(readJson(antigravityUserHooksPath(ctx)))).toEqual(["mine"]);
    expect(await setup(ctx, { harness: "antigravity", yes: true })).toBe(0);
    expect(Object.keys(readJson(antigravityUserHooksPath(ctx)))).toEqual(["mine", ANTIGRAVITY_USER_GROUP]);
    expect(ctx.out.join("\n")).toContain("Tempa's group written to ~/.gemini/config/hooks.json");
    ctx.out.length = 0;
    expect(await setup(ctx, { harness: "antigravity", yes: true })).toBe(0);
    expect(ctx.out.join("\n")).toContain("User-level hooks: in place");
  });

  it("writes no user-level group where only the CLI is, and refuses an unknown harness", async () => {
    const ctx = machine({ agy: true, plugin: true });
    expect(await setup(ctx, { harness: "antigravity", yes: true })).toBe(0);
    expect(ctx.out.join("\n")).toContain("User-level hooks: not needed");
    expect(antigravityUserHooksState(ctx)).toBe("missing");
    await expect(setup(ctx, { harness: "vim" })).rejects.toThrow("Unknown harness: vim");
    expect(await run(["setup", "--harness", "vim"], ctx)).toBe(2);
  });
});

const forcePush: Decision = {
  decision: "deny",
  reason: "force pushes are blocked",
  guidance: null,
  policy_ids: ["universal/git"],
  bundle_version: "v1",
};

describe("one answer per event from the plugin's and the user-level hooks (TEMPA-184)", () => {
  it("runs the same tempa arguments from both lines, and only the first decides", async () => {
    const ctx = testContext();
    installPlugin(ctx);
    writeAntigravityUserHooks(ctx);
    const plugin = lines(pluginHooks()[ANTIGRAVITY_USER_GROUP]).PreToolUse ?? "";
    const user = lines(readJson(antigravityUserHooksPath(ctx))[ANTIGRAVITY_USER_GROUP]).PreToolUse ?? "";
    const args = (line: string) => line.split(" ").slice(2);
    expect(args(user)).toEqual(args(plugin));

    ctx.env.TEMPA_SKIP_HARNESS_VERSION = "1";
    const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
    const decided: unknown[] = [];
    cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
    cp.extra["POST /v1/decide"] = (req) => {
      decided.push(req);
      return { json: forcePush };
    };
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    const payload = JSON.stringify({
      conversationId: "c-184",
      workspacePaths: [repo],
      stepIdx: 3,
      toolCall: { name: "run_command", args: { CommandLine: "git push --force origin main", Cwd: repo } },
    });
    ctx.readStdin = async () => payload;
    const answers: unknown[] = [];
    for (const line of [plugin, user]) {
      ctx.out.length = 0;
      expect(await run(args(line), ctx)).toBe(0);
      answers.push(JSON.parse(ctx.out[0] ?? "{}"));
    }
    // The second repeats the first one's deny, never an allow (#593).
    const deny = { decision: "deny", reason: expect.stringContaining("force pushes") };
    expect(answers).toEqual([deny, deny]);
    expect(decided).toHaveLength(1);
  });
});

describe("the user-level hook line, run as Antigravity runs it (TEMPA-184)", { timeout: 60_000 }, () => {
  /** A plugin whose platform launcher only echoes its arguments and stdin, so the line itself is what is tested. */
  function stubbed(): { ctx: TestContext; line: string; env: Record<string, string> } {
    const ctx = testContext();
    const dir = installPlugin(ctx);
    copyFileSync(join(repoRoot, "plugins/core/bin/tempa-launch.mjs"), join(dir, "bin/tempa-launch.mjs"));
    writeFileSync(
      join(dir, "bin/tempa-launch"),
      '#!/bin/sh\necho "{\\"args\\": \\"$*\\", \\"in\\": $(cat)}"\n',
    );
    writeFileSync(
      join(dir, "bin/tempa-launch.ps1"),
      [
        "$in = [Console]::In.ReadToEnd()",
        "if (-not $in.Trim()) { $in = 'null' }",
        "Write-Output ('{\"args\": \"' + ($args -join ' ') + '\", \"in\": ' + $in + '}')",
        "",
      ].join("\n"),
    );
    writeAntigravityUserHooks(ctx);
    const line = lines(readJson(antigravityUserHooksPath(ctx))[ANTIGRAVITY_USER_GROUP]).PreToolUse ?? "";
    const env: Record<string, string> = {
      ...(windows ? (process.env as Record<string, string>) : {}),
      PATH: [dirname(process.execPath), windows ? (process.env.PATH ?? "") : "/usr/bin:/bin"].join(delimiter),
      HOME: ctx.home,
    };
    return { ctx, line, env };
  }
  const input = JSON.stringify({ conversationId: "c-1", toolCall: { name: "run_command", args: {} } });
  const expectEcho = (r: { status: number | null; stdout: string; stderr: string }) => {
    expect(r.stderr).toBe("");
    expect(r.status).toBe(0);
    expect(JSON.parse(r.stdout.trim())).toEqual({
      args: "hook --harness antigravity --event PreToolUse",
      in: JSON.parse(input),
    });
  };

  it("has no shell syntax or quotes, and runs split on spaces without a shell (the ACP server)", () => {
    const { ctx, line, env } = stubbed();
    expect(line).not.toMatch(/["'`$&|;<>]/);
    const [command, ...args] = line.split(" ") as [string, ...string[]];
    expectEcho(spawnSync(command, args, { cwd: antigravityConfigDir(ctx), env, input, encoding: "utf8" }));
  });

  it.skipIf(windows)("runs through sh -c (the CLI on macOS and Linux)", () => {
    const { ctx, line, env } = stubbed();
    expectEcho(
      spawnSync("/bin/sh", ["-c", line], { cwd: antigravityConfigDir(ctx), env, input, encoding: "utf8" }),
    );
  });

  it.skipIf(!windows)(
    "runs through cmd.exe and PowerShell with the Windows path (the App on Windows)",
    () => {
      const { ctx, line, env } = stubbed();
      expect(line).toContain("\\bin\\tempa-launch.mjs");
      const cwd = antigravityConfigDir(ctx);
      expectEcho(spawnSync("cmd.exe", ["/d", "/s", "/c", line], { cwd, env, input, encoding: "utf8" }));
      // PowerShell (the CLI's own shell on Windows): the line parses as one native command with its arguments.
      const ps = spawnSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", line], {
        cwd,
        env,
        input,
        encoding: "utf8",
      });
      expect(ps.status).toBe(0);
      expect((JSON.parse(ps.stdout.trim()) as { args: string }).args).toBe(
        "hook --harness antigravity --event PreToolUse",
      );
    },
  );
});

describe("tempa doctor on Antigravity's surfaces (TEMPA-184)", () => {
  const byName = async (ctx: TestContext, exec: ExecFn = noExec) =>
    Object.fromEntries((await antigravitySurfaceChecks(ctx, exec)).map((c) => [c.name, c]));

  it("names each surface, with the CLI's version", async () => {
    const ctx = machine({ agy: true, plugin: true, ide: true });
    const exec: ExecFn = async () => ({ code: 0, stdout: "1.5.1\n", stderr: "" });
    const checks = await byName(ctx, exec);
    expect(checks["Antigravity surfaces"]?.detail).toMatch(/^CLI 1\.5\.1 \(.*agy\); App not found; IDE \(/);
  });

  it("says whether the user-level group is needed and in place", async () => {
    const ctx = machine({ agy: true, plugin: true });
    expect((await byName(ctx))["Antigravity user-level hooks"]).toMatchObject({
      status: "pass",
      detail: "not needed: the CLI runs the plugin's hooks",
    });
    mkdirSync(join(ctx.home, ".gemini", "antigravity-ide"), { recursive: true });
    expect((await byName(ctx))["Antigravity user-level hooks"]).toMatchObject({
      status: "warn",
      fix: "tempa setup --yes --harness antigravity",
    });
    writeAntigravityUserHooks(ctx);
    expect((await byName(ctx))["Antigravity user-level hooks"]?.status).toBe("pass");
  });

  it("tells the plugin's hooks from the user-level group's by their working directory", async () => {
    const ctx = machine({ agy: true, plugin: true });
    expect((await byName(ctx))["Antigravity hooks fired"]?.status).toBe("warn");
    ctx.cwd = antigravityPluginDir(ctx);
    recordAntigravityHook(ctx, "c-1");
    ctx.clock.now += 1000;
    ctx.cwd = antigravityConfigDir(ctx);
    recordAntigravityHook(ctx, "c-1");
    recordAntigravityHook(ctx, "c-1");
    expect(antigravityHookRecords(ctx)).toHaveLength(2);
    const detail = (await byName(ctx))["Antigravity hooks fired"]?.detail ?? "";
    expect(detail).toMatch(/the plugin's hooks: last session start .* \(conversation c-1\)/);
    expect(detail).toMatch(/the user-level group: last session start .* \(conversation c-1\)/);
  });
});
