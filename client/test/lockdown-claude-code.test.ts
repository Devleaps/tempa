// The lock-down pack for Claude Code (TEMPA-287): generated files only, never a machine's managed settings.
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { getDiscovery } from "../src/discovery.js";
import type { ClaudeLockdownOptions } from "../src/lockdown/claude-code.js";
import {
  claudeLockdownPack,
  claudeManagedSettings,
  claudePlist,
  claudeReg,
  helperLine,
} from "../src/lockdown/claude-code.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";

const OPTIONS: ClaudeLockdownOptions = {
  tempaPath: "/usr/local/bin/tempa",
  tempaPathWindows: "C:\\Program Files\\Tempa\\tempa.cmd",
  otelEndpoint: "https://tempa.example.com/v1/otlp",
  marketplaceRepo: "Devleaps/tempa-claude-code",
  marketplace: "devleaps",
  plugin: "tempa",
  managedHooksOnly: true,
  strictMarketplaces: true,
  orgUuids: ["00000000-0000-4000-8000-000000000001"],
};

const ENV = {
  CLAUDE_CODE_ENABLE_TELEMETRY: "1",
  OTEL_METRICS_EXPORTER: "otlp",
  OTEL_LOGS_EXPORTER: "otlp",
  OTEL_EXPORTER_OTLP_PROTOCOL: "http/protobuf",
  OTEL_EXPORTER_OTLP_ENDPOINT: "https://tempa.example.com/v1/otlp",
  OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE: "delta",
};

function walk(dir: string, root = dir): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path, root) : [relative(root, path).split(sep).join("/")];
  });
}

describe("Claude Code's managed settings", () => {
  it("force-enable the plugin from Tempa's marketplace, run only managed hooks and keep bypass mode off", () => {
    expect(claudeManagedSettings(OPTIONS)).toEqual({
      allowManagedHooksOnly: true,
      permissions: { disableBypassPermissionsMode: "disable" },
      enabledPlugins: { "tempa@devleaps": true },
      extraKnownMarketplaces: {
        devleaps: { source: { source: "github", repo: "Devleaps/tempa-claude-code" }, autoUpdate: true },
      },
      strictKnownMarketplaces: [{ source: "github", repo: "Devleaps/tempa-claude-code" }],
      forceLoginOrgUUID: ["00000000-0000-4000-8000-000000000001"],
      env: ENV,
      otelHeadersHelper: "/usr/local/bin/tempa otel-headers",
    });
  });

  it("carry no device id or content capture: those stay with the developer's synced profile", () => {
    const { env } = claudeManagedSettings(OPTIONS) as { env: Record<string, string> };
    expect(env).not.toHaveProperty("OTEL_RESOURCE_ATTRIBUTES");
    expect(env).not.toHaveProperty("OTEL_LOG_USER_PROMPTS");
    expect(env).not.toHaveProperty("OTEL_LOG_TOOL_DETAILS");
  });

  it("leave out what the administrator did not ask for", () => {
    const loose = claudeManagedSettings({
      ...OPTIONS,
      managedHooksOnly: false,
      strictMarketplaces: false,
      orgUuids: [],
      otelEndpoint: undefined,
    });
    expect(Object.keys(loose)).toEqual(["permissions", "enabledPlugins", "extraKnownMarketplaces"]);
  });

  it("use the Windows tempa path for the Windows forms' headers helper, double-quoted for the shell", () => {
    expect(claudeManagedSettings(OPTIONS, true).otelHeadersHelper).toBe(
      '"C:\\Program Files\\Tempa\\tempa.cmd" otel-headers',
    );
    expect(helperLine("/opt/my tools/tempa", false)).toBe("'/opt/my tools/tempa' otel-headers");
  });
});

describe("the MDM forms", () => {
  it("are a plist with native types: nested settings as dictionaries, lists as arrays, booleans as booleans", () => {
    const plist = claudePlist(claudeManagedSettings(OPTIONS));
    expect(plist).toContain("\t<key>allowManagedHooksOnly</key>\n\t<true/>");
    expect(plist).toContain(
      "\t<key>permissions</key>\n\t<dict>\n\t\t<key>disableBypassPermissionsMode</key>\n\t\t<string>disable</string>\n\t</dict>",
    );
    expect(plist).toContain(
      "\t<key>forceLoginOrgUUID</key>\n\t<array>\n\t\t<string>00000000-0000-4000-8000-000000000001</string>\n\t</array>",
    );
  });

  it("are the whole JSON as the Settings value under HKLM\\SOFTWARE\\Policies\\ClaudeCode", () => {
    const settings = claudeManagedSettings(OPTIONS, true);
    const lines = claudeReg(settings).split("\r\n");
    expect(lines.slice(0, 3)).toEqual([
      "Windows Registry Editor Version 5.00",
      "",
      "[HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies\\ClaudeCode]",
    ]);
    const value = /^"Settings"="(.*)"$/.exec(lines[3] ?? "")?.[1];
    expect(value).toBeDefined();
    const json = (value as string).replace(/\\(["\\])/g, "$1");
    expect(JSON.parse(json)).toEqual(settings);
  });

  it("are recorded as a golden pack", async () => {
    const files = claudeLockdownPack(OPTIONS);
    // The .reg file has Windows line endings; the golden file is LF everywhere (.gitattributes).
    expect(files.find((f) => f.path.endsWith(".reg"))?.content).toMatch(
      /^Windows Registry Editor Version 5\.00\r\n/,
    );
    const text = files.map((f) => `=== ${f.path}\n${f.content.replace(/\r\n/g, "\n")}`).join("\n");
    await expect(text).toMatchFileSnapshot("golden/claude-code-lockdown.txt");
  });

  it("have one settings file for every platform when nothing differs on Windows", () => {
    const paths = claudeLockdownPack({ ...OPTIONS, tempaPathWindows: undefined }).map((f) => f.path);
    expect(paths).toEqual([
      "managed-settings.json",
      "mdm/com.anthropic.claudecode.plist",
      "mdm/ClaudeCode.reg",
    ]);
  });
});

describe("tempa lockdown claude-code", () => {
  it("writes the pack into the folder, with the endpoint from the cached discovery document", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    await getDiscovery(ctx, cp.endpoint);
    ctx.cwd = tempDir();
    const args = [
      "lockdown",
      "claude-code",
      "--tempa-path",
      "/usr/local/bin/tempa",
      "--org-uuid",
      "00000000-0000-4000-8000-000000000001,00000000-0000-4000-8000-000000000002",
    ];
    const code = await run(args, ctx);
    expect(ctx.err).toEqual([]);
    expect(code).toBe(0);
    const out = join(ctx.cwd, "tempa-claude-code-lockdown");
    expect(walk(out).sort()).toEqual([
      "managed-settings.json",
      "mdm/ClaudeCode.reg",
      "mdm/com.anthropic.claudecode.plist",
    ]);
    const settings = JSON.parse(readFileSync(join(out, "managed-settings.json"), "utf8")) as {
      allowManagedHooksOnly: boolean;
      enabledPlugins: Record<string, boolean>;
      extraKnownMarketplaces: Record<string, { source: { repo: string } }>;
      forceLoginOrgUUID: string[];
      env: Record<string, string>;
    };
    expect(settings.allowManagedHooksOnly).toBe(true);
    expect(settings.enabledPlugins).toEqual({ "tempa@devleaps": true });
    // The Claude Code plugin's own repository, as `tempa setup` adds it.
    expect(settings.extraKnownMarketplaces.devleaps?.source.repo).toBe("Devleaps/tempa-claude-code");
    expect(settings.forceLoginOrgUUID).toHaveLength(2);
    expect(settings.env.OTEL_EXPORTER_OTLP_ENDPOINT).toBe(`${cp.endpoint}/otel`);
    expect(ctx.out.join("\n")).toContain("/Library/Application Support/ClaudeCode/managed-settings.json");
    expect(ctx.out.at(-1)).toContain("Tempa wrote nothing outside this folder");
    expect(ctx.out.at(-1)).toContain("https://tempa.devleaps.nl/docs/install#locking-claude-code-down");
  });

  it("needs no tempa path without telemetry, and leaves other hooks running on request", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    const args = ["lockdown", "claude-code", "--no-telemetry", "--allow-other-hooks", "--out", "pack"];
    expect(await run(args, ctx)).toBe(0);
    const settings = JSON.parse(readFileSync(join(ctx.cwd, "pack/managed-settings.json"), "utf8")) as object;
    expect(settings).not.toHaveProperty("env");
    expect(settings).not.toHaveProperty("otelHeadersHelper");
    expect(settings).not.toHaveProperty("allowManagedHooksOnly");
    expect(settings).toHaveProperty("enabledPlugins");
  });

  it("refuses Claude Code's managed folders, a relative tempa path and options of other packs", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    const base = [
      "lockdown",
      "claude-code",
      "--tempa-path",
      "/usr/local/bin/tempa",
      "--otel-endpoint",
      "https://t.example.com/otel",
    ];
    for (const out of [
      "/etc/claude-code",
      "/Library/Application Support/ClaudeCode",
      "C:\\Program Files\\ClaudeCode",
    ])
      expect(await run([...base, "--out", out], ctx)).toBe(2);
    expect(ctx.err.join("\n")).toContain("is where Claude Code reads managed settings");
    expect(existsSync("/etc/claude-code/managed-settings.json")).toBe(false);
    expect(await run(["lockdown", "claude-code", "--tempa-path", "tempa"], ctx)).toBe(2);
    expect(await run(["lockdown", "claude-code"], ctx)).toBe(2);
    expect(ctx.err.join("\n")).toContain("needs --tempa-path");
    expect(await run([...base, "--only-tempa-mcp"], ctx)).toBe(2);
    expect(await run([...base, "--org-uuid", "not-a-uuid"], ctx)).toBe(2);
    expect(await run([...base, "--tempa-path-windows", "tempa.exe"], ctx)).toBe(2);
    expect(await run([...base, "--tempa-path-windows", 'C:\\Tools\\"tempa".exe'], ctx)).toBe(2);
    expect(
      await run(
        [
          "lockdown",
          "codex",
          "--tempa-path",
          "/usr/local/bin/tempa",
          "--org-uuid",
          OPTIONS.orgUuids[0] as string,
        ],
        ctx,
      ),
    ).toBe(2);
    expect(
      await run(["lockdown", "copilot", "--tempa-path", "/usr/local/bin/tempa", "--allow-other-hooks"], ctx),
    ).toBe(2);
  });
});
