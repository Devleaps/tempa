// Antigravity's lock-down pack (TEMPA-183): the hook group, the settings fragment, the Gemini Enterprise allowlist,
// and the per-user merge install.sh and install.ps1 run. The merge runs here against temporary homes only.
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { AntigravityLockdownOptions } from "../src/lockdown/antigravity.js";
import {
  ANTIGRAVITY_LOCKDOWN_DENY,
  ANTIGRAVITY_LOCKDOWN_GROUP,
  antigravityEnterpriseMcp,
  antigravityLockdownHooks,
  antigravityLockdownPack,
  antigravityLockdownSettings,
  plainHookPath,
} from "../src/lockdown/antigravity.js";
import { tempDir, testContext } from "./helpers.js";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const windows = process.platform === "win32";

const OPTIONS: AntigravityLockdownOptions = {
  tempaPath: "/usr/local/bin/tempa",
  tempaPathWindows: "C:\\Tools\\tempa.exe",
  allowMcp: [{ id: "github", url: "https://api.githubcopilot.com/mcp/" }],
};

type Group = Record<string, unknown>;

/** The deny entries the merge adds for one home: agy 1.5.2 matched write_file only on the exact path (TEMPA-185). */
const homeEntries = (home: string): string[] =>
  [".gemini/config/hooks.json", ".gemini/config/plugins/**", ".gemini/antigravity-cli/settings.json"].map(
    (path) => `write_file(${join(home, ...path.split("/"))})`,
  );

function walk(dir: string, root = dir): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path, root) : [relative(root, path).split(sep).join("/")];
  });
}

/** The pack written into a fresh folder, as an administrator would receive it. */
function writtenPack(options: AntigravityLockdownOptions = OPTIONS): string {
  const dir = tempDir();
  for (const file of antigravityLockdownPack(options)) {
    mkdirSync(join(dir, file.path, ".."), { recursive: true });
    writeFileSync(join(dir, file.path), file.content);
  }
  return dir;
}

const hooksFile = (home: string) => join(home, ".gemini", "config", "hooks.json");
const settingsFile = (home: string) => join(home, ".gemini", "antigravity-cli", "settings.json");

function writeJson(path: string, value: unknown): void {
  mkdirSync(join(path, ".."), { recursive: true });
  writeFileSync(path, `${JSON.stringify(value, null, 2)}\n`);
}

const readJson = (path: string): Record<string, unknown> =>
  JSON.parse(readFileSync(path, "utf8")) as Record<string, unknown>;

/** merge.mjs with this test's Node, as install.sh and install.ps1 run it. */
function merge(pack: string, home: string, hooks = "hooks.json") {
  const r = spawnSync(
    process.execPath,
    [join(pack, "merge.mjs"), "--pack", pack, "--hooks", hooks, "--home", home],
    { encoding: "utf8" },
  );
  return { code: r.status, stdout: r.stdout, stderr: r.stderr };
}

/** A developer's own files: a group of theirs, Tempa's group switched off, their own permissions. */
function developerHome(): string {
  const home = tempDir();
  writeJson(hooksFile(home), {
    mine: { PreToolUse: [{ matcher: "run_command", hooks: [{ type: "command", command: "./mine.sh" }] }] },
    [ANTIGRAVITY_LOCKDOWN_GROUP]: { enabled: false },
  });
  writeJson(settingsFile(home), {
    modelProvider: "gemini",
    toolPermission: "always-proceed",
    permissions: { allow: ["command(npm test)"], deny: ["command(rm -rf)"] },
  });
  return home;
}

describe("Antigravity's lock-down hook group (TEMPA-183)", () => {
  it("calls tempa for every event the plugin hooks, with its matchers and timeouts", () => {
    const plugin = JSON.parse(
      readFileSync(join(repoRoot, "plugins/overlays/antigravity/hooks.json"), "utf8"),
    ) as { tempa: Record<string, Group[]> };
    const group = antigravityLockdownHooks("/usr/local/bin/tempa")[ANTIGRAVITY_LOCKDOWN_GROUP] as Record<
      string,
      unknown
    >;
    expect(group.enabled).toBe(true);
    const events = Object.fromEntries(Object.entries(group).filter(([key]) => key !== "enabled"));
    expect(Object.keys(events)).toEqual(Object.keys(plugin.tempa));
    const ours = (line: string) => line.replace("node ./bin/tempa-launch.mjs", "/usr/local/bin/tempa");
    for (const [event, handlers] of Object.entries(plugin.tempa)) {
      const expected: unknown = JSON.parse(
        JSON.stringify(handlers, (k, v: unknown) => (k === "command" ? ours(v as string) : v)),
      );
      expect(events[event]).toEqual(expected);
      expect(JSON.stringify(events[event])).toContain(
        `"/usr/local/bin/tempa hook --harness antigravity --event ${event}"`,
      );
    }
  });

  it("takes only a tempa path that needs no quoting, for sh, PowerShell, cmd.exe and a plain exec alike", () => {
    expect(plainHookPath("/usr/local/bin/tempa")).toBe(true);
    expect(plainHookPath("C:\\Tools\\tempa.exe")).toBe(true);
    for (const path of [
      "/opt/my tools/tempa",
      "C:\\Program Files\\Tempa\\tempa.exe",
      "/opt/'t'/tempa",
      "/a;b",
    ])
      expect(plainHookPath(path)).toBe(false);
  });
});

describe("Antigravity's lock-down settings (TEMPA-183)", () => {
  const regexes = ANTIGRAVITY_LOCKDOWN_DENY.flatMap((entry) => {
    const m = /^command\(regex:(.*)\)$/.exec(entry);
    return m?.[1] ? [new RegExp(`^${m[1]}$`)] : [];
  });
  const denied = (command: string) => regexes.some((r) => r.test(command));

  it("are action(target) deny entries without parentheses inside, and set always-proceed back", () => {
    for (const entry of ANTIGRAVITY_LOCKDOWN_DENY) expect(entry).toMatch(/^[a-z_]+\([^()]+\)$/);
    expect(antigravityLockdownSettings()).toEqual({
      permissions: { deny: ANTIGRAVITY_LOCKDOWN_DENY },
      toolPermission: "request-review",
    });
    expect(ANTIGRAVITY_LOCKDOWN_DENY).toContain("command(agy plugin uninstall tempa)");
    expect(ANTIGRAVITY_LOCKDOWN_DENY).toContain("command(agy plugin disable tempa)");
    expect(ANTIGRAVITY_LOCKDOWN_DENY).toContain("write_file(**/.gemini/config/hooks.json)");
  });

  it("deny moving the config folder, skipping permissions and editing Tempa's files from the shell", () => {
    for (const command of [
      "GEMINI_HOME=/tmp/elsewhere agy",
      "export GEMINI_HOME=/tmp/x",
      "$env:USERPROFILE = 'C:\\Temp'",
      "set USERPROFILE=C:\\Temp",
      "agy --dangerously-skip-permissions -p hi",
      "sed -i '' 's/true/false/' ~/.gemini/config/hooks.json",
      "Set-Content C:\\Users\\dev\\.gemini\\antigravity-cli\\settings.json '{}'",
    ])
      expect(denied(command), command).toBe(true);
    for (const command of ["echo $GEMINI_HOME", "cd $env:USERPROFILE", "npm test", "cat hooks.json"])
      expect(denied(command), command).toBe(false);
  });
});

describe("the Gemini Enterprise MCP allowlist (TEMPA-183)", () => {
  it("lists Tempa's server (stdio, so without a url) and the tenant's", () => {
    expect(antigravityEnterpriseMcp(OPTIONS.allowMcp)).toEqual([
      { id: "tempa_tempa" },
      { id: "github", url: "https://api.githubcopilot.com/mcp/" },
    ]);
  });
});

describe("Antigravity's lock-down pack (TEMPA-183)", () => {
  it("is recorded as a golden pack", async () => {
    const text = antigravityLockdownPack(OPTIONS)
      .map((f) => `=== ${f.path}\n${f.content}`)
      .join("\n");
    await expect(text).toMatchFileSnapshot("golden/antigravity-lockdown.txt");
  });

  it("has no Windows files without a Windows path", () => {
    const paths = antigravityLockdownPack({ ...OPTIONS, tempaPathWindows: undefined }).map((f) => f.path);
    expect(paths).not.toContain("windows/hooks.json");
    expect(paths).not.toContain("install.ps1");
  });
});

describe("the per-user merge (TEMPA-183)", () => {
  it("adds Tempa's group and deny entries, and keeps the developer's own", () => {
    const pack = writtenPack();
    const home = developerHome();
    const r = merge(pack, home);
    expect(r.stderr).toBe("");
    expect(r.code).toBe(0);
    const hooks = readJson(hooksFile(home));
    expect(Object.keys(hooks)).toEqual(["mine", ANTIGRAVITY_LOCKDOWN_GROUP]);
    expect(hooks.mine).toEqual({
      PreToolUse: [{ matcher: "run_command", hooks: [{ type: "command", command: "./mine.sh" }] }],
    });
    expect(hooks[ANTIGRAVITY_LOCKDOWN_GROUP]).toEqual(
      antigravityLockdownHooks(OPTIONS.tempaPath)[ANTIGRAVITY_LOCKDOWN_GROUP],
    );
    const settings = readJson(settingsFile(home));
    expect(settings).toEqual({
      modelProvider: "gemini",
      toolPermission: "request-review",
      permissions: {
        allow: ["command(npm test)"],
        deny: ["command(rm -rf)", ...ANTIGRAVITY_LOCKDOWN_DENY, ...homeEntries(home)],
      },
    });
  });

  it("is idempotent: a second run changes nothing", () => {
    const pack = writtenPack();
    const home = developerHome();
    expect(merge(pack, home).code).toBe(0);
    const first = [readFileSync(hooksFile(home), "utf8"), readFileSync(settingsFile(home), "utf8")];
    const again = merge(pack, home);
    expect(again.code).toBe(0);
    expect(again.stdout.match(/already in place/g)).toHaveLength(2);
    expect([readFileSync(hooksFile(home), "utf8"), readFileSync(settingsFile(home), "utf8")]).toEqual(first);
  });

  it("creates both files in a home without them, and leaves a stricter toolPermission alone", () => {
    const pack = writtenPack();
    const fresh = tempDir();
    expect(merge(pack, fresh).code).toBe(0);
    expect(Object.keys(readJson(hooksFile(fresh)))).toEqual([ANTIGRAVITY_LOCKDOWN_GROUP]);
    expect(readJson(settingsFile(fresh))).toEqual({
      permissions: { deny: [...ANTIGRAVITY_LOCKDOWN_DENY, ...homeEntries(fresh)] },
    });
    const strict = tempDir();
    writeJson(settingsFile(strict), { toolPermission: "strict" });
    expect(merge(pack, strict).code).toBe(0);
    expect(readJson(settingsFile(strict)).toolPermission).toBe("strict");
  });

  it("changes nothing when either file is not a JSON object", () => {
    const pack = writtenPack();
    const home = developerHome();
    writeFileSync(settingsFile(home), "{ not json");
    const before = readFileSync(hooksFile(home), "utf8");
    const r = merge(pack, home);
    expect(r.code).toBe(1);
    expect(r.stderr).toContain("nothing was changed");
    expect(readFileSync(hooksFile(home), "utf8")).toBe(before);
    expect(readFileSync(settingsFile(home), "utf8")).toBe("{ not json");
  });

  it("writes the Windows group from windows/hooks.json", () => {
    const pack = writtenPack();
    const home = tempDir();
    expect(merge(pack, home, "windows/hooks.json").code).toBe(0);
    expect(readFileSync(hooksFile(home), "utf8")).toContain(
      '"C:\\\\Tools\\\\tempa.exe hook --harness antigravity --event PreToolUse"',
    );
  });

  it.skipIf(windows)("runs from install.sh with the user's home as its argument", () => {
    const pack = writtenPack();
    const home = developerHome();
    const r = spawnSync("/bin/sh", [join(pack, "install.sh"), home], {
      encoding: "utf8",
      env: { PATH: process.env.PATH, TEMPA_NODE: process.execPath, HOME: tempDir() },
    });
    expect(r.stderr).toBe("");
    expect(r.status).toBe(0);
    expect(Object.keys(readJson(hooksFile(home)))).toContain(ANTIGRAVITY_LOCKDOWN_GROUP);
  });

  it.skipIf(windows)("runs from install.sh for the user running it", () => {
    const pack = writtenPack();
    const home = tempDir();
    const r = spawnSync("/bin/sh", [join(pack, "install.sh")], {
      encoding: "utf8",
      env: { PATH: process.env.PATH, TEMPA_NODE: process.execPath, HOME: home },
    });
    expect(r.status).toBe(0);
    expect(existsSync(settingsFile(home))).toBe(true);
  });
});

/** Windows PowerShell on Windows, pwsh elsewhere when installed. */
function findPowerShell(): string | undefined {
  if (windows) {
    const root = process.env.SystemRoot ?? "C:\\Windows";
    return join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
  }
  const found = spawnSync("sh", ["-c", "command -v pwsh"], { encoding: "utf8" }).stdout.trim();
  return found || undefined;
}
const powershell = findPowerShell();

describe.skipIf(!powershell)("install.ps1 (TEMPA-183)", { timeout: 60_000 }, () => {
  it("merges the Windows group for the profile folder it is given", () => {
    const pack = writtenPack();
    const home = developerHome();
    const r = spawnSync(
      powershell as string,
      [
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        join(pack, "install.ps1"),
        home,
      ],
      { encoding: "utf8", env: { ...process.env, TEMPA_NODE: process.execPath } },
    );
    expect(r.stderr).toBe("");
    expect(r.status).toBe(0);
    expect(readFileSync(hooksFile(home), "utf8")).toContain("C:\\\\Tools\\\\tempa.exe hook");
    expect(Object.keys(readJson(hooksFile(home)))).toEqual(["mine", ANTIGRAVITY_LOCKDOWN_GROUP]);
  });
});

describe("tempa lockdown antigravity", () => {
  it("writes the pack into the folder and says where it goes", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    expect(
      await run(
        [
          "lockdown",
          "antigravity",
          "--tempa-path",
          "/usr/local/bin/tempa",
          "--tempa-path-windows",
          "C:\\Tools\\tempa.exe",
          "--allow-mcp",
          "github=https://api.githubcopilot.com/mcp/",
        ],
        ctx,
      ),
    ).toBe(0);
    const out = join(ctx.cwd, "tempa-antigravity-lockdown");
    expect(walk(out).sort()).toEqual([
      "README.md",
      "gemini-enterprise-mcp.json",
      "hooks.json",
      "install.ps1",
      "install.sh",
      "merge.mjs",
      "settings.json",
      "windows/hooks.json",
    ]);
    expect(readJson(join(out, "settings.json")).toolPermission).toBe("request-review");
    expect(readFileSync(join(out, "gemini-enterprise-mcp.json"), "utf8")).toContain('"id": "github"');
    const said = ctx.out.join("\n");
    expect(said).toContain("sh install.sh");
    expect(said).toContain("Allowed server configuration");
    expect(said).toContain("GEMINI_HOME");
    expect(ctx.out.at(-1)).toContain("Tempa wrote nothing outside this folder");
    expect(existsSync(join(ctx.home, ".gemini"))).toBe(false);
  });

  it("refuses a developer's own Antigravity folders", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    const moved = join(tempDir(), "gemini-home");
    ctx.env.GEMINI_HOME = moved;
    for (const out of [join(ctx.home, ".gemini"), join(ctx.home, ".gemini", "config"), moved]) {
      expect(
        await run(["lockdown", "antigravity", "--tempa-path", "/usr/local/bin/tempa", "--out", out], ctx),
      ).toBe(2);
    }
    expect(ctx.err.join("\n")).toContain("is a developer's own Antigravity folder");
    expect(existsSync(join(ctx.home, ".gemini"))).toBe(false);
    expect(existsSync(moved)).toBe(false);
  });

  it("refuses paths the hook line cannot carry, bad --allow-mcp pairs and other harnesses' options", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    const base = ["lockdown", "antigravity", "--tempa-path"];
    const refused = [
      [...base, "/opt/my tools/tempa"],
      [...base, "/usr/local/bin/tempa", "--tempa-path-windows", "C:\\Program Files\\Tempa\\tempa.exe"],
      [...base, "/usr/local/bin/tempa", "--tempa-path-windows", "tempa.exe"],
      [...base, "/usr/local/bin/tempa", "--allow-mcp", "github"],
      [...base, "/usr/local/bin/tempa", "--allow-mcp", "github=ftp://example.com"],
      [...base, "/usr/local/bin/tempa", "--allow-mcp", "tempa_tempa=https://example.com/mcp"],
      [...base, "/usr/local/bin/tempa", "--no-telemetry"],
      [...base, "/usr/local/bin/tempa", "--only-tempa-mcp"],
      [...base, "/usr/local/bin/tempa", "--strict-marketplaces"],
      ["lockdown", "gemini", "--tempa-path", "/usr/local/bin/tempa", "--allow-mcp", "a=https://example.com"],
    ];
    for (const argv of refused) expect(await run(argv, ctx), argv.join(" ")).toBe(2);
    const said = ctx.err.join("\n");
    expect(said).toContain("cannot hold spaces");
    expect(said).toContain("--allow-mcp takes id=url pairs");
    expect(said).toContain("Tempa's own server");
    expect(said).toContain("has no telemetry");
    expect(said).toContain("Gemini Enterprise");
    expect(said).toContain("--allow-mcp is for tempa lockdown antigravity");
    expect(existsSync(join(ctx.cwd, "tempa-antigravity-lockdown"))).toBe(false);
  });
});
