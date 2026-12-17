import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { PLUGIN_SPECS, assemblePlugin } from "../plugins/build.js";
import { run } from "../src/cli.js";
import { GEMINI_CLI_TOOLS, parseMcpName } from "../src/harness/tools.js";
import type { GeminiLockdownOptions } from "../src/lockdown/gemini.js";
import {
  GEMINI_LOCKDOWN_HOOK,
  GEMINI_MCP_SERVER,
  geminiAdminPolicies,
  geminiLockdownPack,
  geminiMcpLockdown,
  geminiSystemSettings,
} from "../src/lockdown/gemini.js";
import { tempDir, testContext } from "./helpers.js";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const version = (
  JSON.parse(readFileSync(join(repoRoot, "client/package.json"), "utf8")) as { version: string }
).version;

const OPTIONS: GeminiLockdownOptions = {
  tempaPath: "/usr/local/bin/tempa",
  tempaPathWindows: "C:\\Program Files\\Tempa\\tempa.cmd",
  extensionSource: "https://github.com/Devleaps/tempa",
  onlyTempaMcp: true,
  strictExtensions: true,
};

interface HookGroup {
  matcher?: string;
  hooks: { name: string; type: string; command: string; timeout: number }[];
}
interface SystemSettings {
  hooksConfig: { enabled: boolean };
  hooks: Record<string, HookGroup[]>;
  security: { disableYoloMode: boolean; allowedExtensions?: string[] };
  mcp?: { allowed: string[] };
  telemetry: { logPrompts: boolean };
}

function settings(options: GeminiLockdownOptions, windows = false): SystemSettings {
  return JSON.parse(geminiSystemSettings(options, windows)) as SystemSettings;
}

function walk(dir: string, root = dir): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path, root) : [relative(root, path).split(sep).join("/")];
  });
}

describe("Gemini's MCP lock-down (TEMPA-155)", () => {
  it("allows Tempa's server by name in mcp.allowed, which leaves its stdio connection alone", () => {
    expect(geminiMcpLockdown()).toEqual({ mcp: { allowed: ["tempa"] } });
  });

  it("names the server the extension declares, whose tools the hook reads as Tempa's", () => {
    const files = assemblePlugin(PLUGIN_SPECS["gemini-cli"], { repoRoot, version });
    const manifest = JSON.parse(files.get("gemini-extension.json")?.content.toString("utf8") ?? "{}") as {
      mcpServers: Record<string, unknown>;
    };
    expect(Object.keys(manifest.mcpServers)).toEqual([GEMINI_MCP_SERVER]);
    expect(parseMcpName(GEMINI_CLI_TOOLS, `mcp_${GEMINI_MCP_SERVER}_company-docs__search`)).toEqual({
      server: "tempa",
      endpoint: "company-docs",
      tool: "search",
    });
  });
});

describe("Gemini's system settings (TEMPA-157)", () => {
  it("runs Tempa's hooks for every event the extension hooks, with its matchers and timeouts", () => {
    const extension = JSON.parse(
      readFileSync(join(repoRoot, "plugins/overlays/gemini-cli/hooks/hooks.json"), "utf8"),
    ) as { hooks: Record<string, HookGroup[]> };
    const system = settings(OPTIONS);
    expect(system.hooksConfig).toEqual({ enabled: true });
    expect(Object.keys(system.hooks)).toEqual(Object.keys(extension.hooks));
    for (const [event, [group]] of Object.entries(extension.hooks)) {
      expect(system.hooks[event]).toEqual([
        {
          ...(group?.matcher ? { matcher: group.matcher } : {}),
          hooks: [
            {
              name: GEMINI_LOCKDOWN_HOOK,
              type: "command",
              command: "/usr/local/bin/tempa hook --harness gemini-cli",
              timeout: group?.hooks[0]?.timeout,
            },
          ],
        },
      ]);
    }
  });

  it("gives Windows the hooks in PowerShell's form, keeping a blocking exit 2", () => {
    const hook = settings(OPTIONS, true).hooks.BeforeTool?.[0]?.hooks[0];
    expect(hook?.command).toBe(
      "& 'C:\\Program Files\\Tempa\\tempa.cmd' hook --harness gemini-cli; exit $LASTEXITCODE",
    );
  });

  it("quotes a tempa path with spaces for bash", () => {
    const hook = settings({ ...OPTIONS, tempaPath: "/opt/my tools/tempa" }).hooks.BeforeTool?.[0]?.hooks[0];
    expect(hook?.command).toBe("'/opt/my tools/tempa' hook --harness gemini-cli");
  });

  it("turns yolo mode and prompt logging off, and sets no admin.* (Gemini reads those only remotely)", () => {
    const system = settings({ ...OPTIONS, onlyTempaMcp: false, strictExtensions: false });
    expect(system.security).toEqual({ disableYoloMode: true });
    expect(system.telemetry).toEqual({ logPrompts: false });
    expect(system.mcp).toBeUndefined();
    expect(Object.keys(system)).not.toContain("admin");
  });

  it("allows only Tempa's MCP server and extension source when asked", () => {
    const system = settings(OPTIONS);
    expect(system.mcp).toEqual({ allowed: ["tempa"] });
    const [pattern] = system.security.allowedExtensions ?? [];
    const allowed = new RegExp(pattern ?? "(?!)");
    expect(allowed.test("https://github.com/Devleaps/tempa")).toBe(true);
    expect(allowed.test("https://github.com/Devleaps/tempa.git")).toBe(true);
    expect(allowed.test("https://github.com/Devleaps/tempa-fork")).toBe(false);
    expect(allowed.test("https://github.com/someone/tempa")).toBe(false);
  });
});

describe("Gemini's admin policies (TEMPA-157)", () => {
  const rules = geminiAdminPolicies();

  it("are admin-tier deny rules at the top priority, each with a message", () => {
    const blocks = rules.split("[[rule]]").slice(1);
    expect(blocks.length).toBeGreaterThanOrEqual(3);
    for (const block of blocks) {
      expect(block).toContain('decision = "deny"');
      expect(block).toContain("priority = 999");
      expect(block).toContain("denyMessage = ");
    }
  });

  it("keep the agent from switching Tempa off", () => {
    expect(rules).toContain('"gemini extensions uninstall tempa"');
    expect(rules).toContain('"gemini extensions disable tempa"');
    expect(rules).toContain("GEMINI_CLI_SYSTEM_SETTINGS_PATH");
  });

  it("match edits of a Gemini settings file, on POSIX and in Windows' JSON-escaped paths", () => {
    const pattern = /argsPattern = '([^']+)'/.exec(rules)?.[1];
    const settingsEdit = new RegExp(pattern ?? "(?!)");
    expect(settingsEdit.test(JSON.stringify({ file_path: "/home/dev/.gemini/settings.json" }))).toBe(true);
    expect(settingsEdit.test(JSON.stringify({ file_path: "C:\\Users\\dev\\.gemini\\settings.json" }))).toBe(
      true,
    );
    expect(settingsEdit.test(JSON.stringify({ file_path: "/repo/src/settings.json" }))).toBe(false);
  });
});

describe("Gemini's lock-down pack (TEMPA-157)", () => {
  it("is recorded as a golden pack", async () => {
    const text = geminiLockdownPack(OPTIONS)
      .map((f) => `=== ${f.path}\n${f.content}`)
      .join("\n");
    await expect(text).toMatchFileSnapshot("golden/gemini-lockdown.txt");
  });

  it.skipIf(process.platform === "win32")(
    "installs root-owned files where Gemini looks, refusing to run as another user",
    () => {
      const dir = tempDir();
      for (const file of geminiLockdownPack({ ...OPTIONS, tempaPathWindows: undefined })) {
        mkdirSync(join(dir, file.path, ".."), { recursive: true });
        writeFileSync(join(dir, file.path), file.content);
      }
      const target = join(tempDir(), "gemini-cli");
      const staged = spawnSync("/bin/sh", [join(dir, "install.sh")], {
        encoding: "utf8",
        env: { PATH: process.env.PATH, TEMPA_GEMINI_SYSTEM_DIR: target },
      });
      expect(staged.status).toBe(0);
      expect(readFileSync(join(target, "settings.json"), "utf8")).toBe(
        readFileSync(join(dir, "settings.json"), "utf8"),
      );
      expect(existsSync(join(target, "policies/tempa-lockdown.toml"))).toBe(true);
      expect(statSync(join(target, "policies")).mode & 0o777).toBe(0o755);
      expect(statSync(join(target, "settings.json")).mode & 0o777).toBe(0o644);
      if (process.getuid?.() !== 0) {
        const refused = spawnSync("/bin/sh", [join(dir, "install.sh")], {
          encoding: "utf8",
          env: { PATH: process.env.PATH },
        });
        expect(refused.status).not.toBe(0);
        expect(refused.stderr).toContain("as root");
      }
    },
  );
});

describe("tempa lockdown gemini", () => {
  it("writes the pack into the folder and says where it goes", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    expect(
      await run(
        [
          "lockdown",
          "gemini",
          "--tempa-path",
          "/usr/local/bin/tempa",
          "--tempa-path-windows",
          "C:\\Tools\\tempa.cmd",
          "--only-tempa-mcp",
        ],
        ctx,
      ),
    ).toBe(0);
    const out = join(ctx.cwd, "tempa-gemini-lockdown");
    expect(walk(out).sort()).toEqual([
      "install.sh",
      "policies/tempa-lockdown.toml",
      "settings.json",
      "windows/settings.json",
    ]);
    expect(readFileSync(join(out, "settings.json"), "utf8")).toContain('"allowed": [\n      "tempa"');
    const said = ctx.out.join("\n");
    expect(said).toContain("/etc/gemini-cli/settings.json");
    expect(said).toContain("C:\\ProgramData\\gemini-cli\\policies");
    expect(said).toContain("GEMINI_CLI_SYSTEM_SETTINGS_PATH");
    expect(ctx.out.at(-1)).toContain("Tempa wrote nothing outside this folder");
  });

  it("refuses Gemini's managed locations, the one GEMINI_CLI_SYSTEM_SETTINGS_PATH names, and other harnesses' options", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    const elsewhere = join(tempDir(), "managed");
    ctx.env.GEMINI_CLI_SYSTEM_SETTINGS_PATH = join(elsewhere, "settings.json");
    for (const out of [
      "/etc/gemini-cli",
      "/etc/gemini-cli/policies",
      "/Library/Application Support/GeminiCli",
      "C:\\ProgramData\\gemini-cli",
      elsewhere,
    ]) {
      expect(
        await run(["lockdown", "gemini", "--tempa-path", "/usr/local/bin/tempa", "--out", out], ctx),
      ).toBe(2);
    }
    expect(ctx.err.join("\n")).toContain("is where Gemini CLI reads managed settings");
    expect(existsSync(join(elsewhere, "settings.json"))).toBe(false);
    for (const option of ["--no-telemetry", "--strict-marketplaces"]) {
      expect(await run(["lockdown", "gemini", "--tempa-path", "/usr/local/bin/tempa", option], ctx)).toBe(2);
    }
    expect(ctx.err.join("\n")).toContain("Gemini's lock-down pack has no telemetry");
    expect(ctx.err.join("\n")).toContain("--strict-extensions");
    expect(
      await run(["lockdown", "codex", "--tempa-path", "/usr/local/bin/tempa", "--strict-extensions"], ctx),
    ).toBe(2);
  });
});
