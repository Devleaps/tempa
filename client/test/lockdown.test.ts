// The lock-down pack for GitHub Copilot (TEMPA-166): generated files only, never a machine's managed settings.
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";

import type { JsonSchema } from "../plugins/json-schema.js";
import { validateJson } from "../plugins/json-schema.js";
import { run } from "../src/cli.js";
import { getDiscovery } from "../src/discovery.js";
import type { LockdownOptions } from "../src/lockdown/copilot.js";
import {
  lockdownPack,
  managedSettings,
  mdmValues,
  policyHooks,
  windowsReg,
} from "../src/lockdown/copilot.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";

const OPTIONS: LockdownOptions = {
  tempaPath: "/usr/local/bin/tempa",
  tempaPathWindows: "C:\\Program Files\\Tempa\\tempa.cmd",
  otelEndpoint: "https://tempa.example.com/v1/otlp",
  marketplaceRepo: "Devleaps/tempa",
  marketplace: "devleaps",
  plugin: "tempa",
  strictMarketplaces: true,
  onlyTempaMcp: true,
};

function schema(name: string): JsonSchema {
  return JSON.parse(
    readFileSync(new URL(`../../plugins/schema/${name}`, import.meta.url), "utf8"),
  ) as JsonSchema;
}

function walk(dir: string, root = dir): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path, root) : [relative(root, path).split(sep).join("/")];
  });
}

describe("the managed settings", () => {
  it("keep bypass mode off, the plugin on from Tempa's marketplace, and telemetry Tempa's", () => {
    expect(managedSettings(OPTIONS)).toEqual({
      permissions: { disableBypassPermissionsMode: "disable" },
      enabledPlugins: { "tempa@devleaps": true },
      extraKnownMarketplaces: {
        devleaps: { source: { source: "github", repo: "Devleaps/tempa" }, autoUpdate: true },
      },
      strictKnownMarketplaces: [{ source: "github", repo: "Devleaps/tempa" }],
      allowedMcpServers: [{ serverName: "tempa" }],
      telemetry: {
        enabled: true,
        endpoint: "https://tempa.example.com/v1/otlp",
        protocol: "http/protobuf",
        captureContent: false,
        lockCaptureContent: true,
        headersProvider: { path: "/usr/local/bin/tempa", args: ["otel-headers", "--harness", "copilot"] },
      },
    });
  });

  it("leave out what the administrator did not ask for", () => {
    const loose = managedSettings({
      ...OPTIONS,
      strictMarketplaces: false,
      onlyTempaMcp: false,
      otelEndpoint: undefined,
    } as LockdownOptions);
    expect(Object.keys(loose)).toEqual(["permissions", "enabledPlugins", "extraKnownMarketplaces"]);
  });
});

describe("the policy hooks", () => {
  it("call tempa for every event the plugin hooks, in the hook file format the plugin's hooks pass", () => {
    const hooks = policyHooks(OPTIONS);
    expect(validateJson(hooks, schema("copilot-hooks.schema.json"))).toEqual([]);
    const { hooks: byEvent } = hooks as { hooks: Record<string, Record<string, unknown>[]> };
    expect(Object.keys(byEvent)).toEqual([
      "sessionStart",
      "userPromptSubmitted",
      "preToolUse",
      "postToolUse",
      "agentStop",
      "sessionEnd",
    ]);
    expect(byEvent.preToolUse).toEqual([
      {
        type: "command",
        bash: "/usr/local/bin/tempa hook --harness copilot --event preToolUse",
        powershell:
          "& 'C:\\Program Files\\Tempa\\tempa.cmd' hook --harness copilot --event preToolUse; exit $LASTEXITCODE",
        timeoutSec: 10,
      },
    ]);
    expect(byEvent.sessionStart?.[0]?.timeoutSec).toBe(15);
  });

  it("quote a path with spaces for the shell", () => {
    const hooks = policyHooks({ ...OPTIONS, tempaPath: "/opt/my tools/tempa" }) as {
      hooks: { preToolUse: { bash: string }[] };
    };
    expect(hooks.hooks.preToolUse[0]?.bash).toBe(
      "'/opt/my tools/tempa' hook --harness copilot --event preToolUse",
    );
  });
});

describe("the MDM forms", () => {
  it("are string values: dotted keys for setting groups, JSON text for objects and arrays", () => {
    expect(mdmValues(managedSettings(OPTIONS))).toEqual([
      ["permissions.disableBypassPermissionsMode", "disable"],
      ["enabledPlugins", '{"tempa@devleaps":true}'],
      [
        "extraKnownMarketplaces",
        '{"devleaps":{"source":{"source":"github","repo":"Devleaps/tempa"},"autoUpdate":true}}',
      ],
      ["strictKnownMarketplaces", '[{"source":"github","repo":"Devleaps/tempa"}]'],
      ["allowedMcpServers", '[{"serverName":"tempa"}]'],
      ["telemetry.enabled", "true"],
      ["telemetry.endpoint", "https://tempa.example.com/v1/otlp"],
      ["telemetry.protocol", "http/protobuf"],
      ["telemetry.captureContent", "false"],
      ["telemetry.lockCaptureContent", "true"],
      [
        "telemetry.headersProvider",
        '{"path":"/usr/local/bin/tempa","args":["otel-headers","--harness","copilot"]}',
      ],
    ]);
    const reg = windowsReg(managedSettings(OPTIONS));
    expect(reg.split("\r\n").slice(0, 4)).toEqual([
      "Windows Registry Editor Version 5.00",
      "",
      "[HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies\\GitHubCopilot]",
      '"permissions.disableBypassPermissionsMode"="disable"',
    ]);
    expect(reg).toContain('"enabledPlugins"="{\\"tempa@devleaps\\":true}"');
  });

  it("are recorded as a golden pack", async () => {
    const text = lockdownPack(OPTIONS)
      .map((f) => `=== ${f.path}\n${f.content}`)
      .join("\n");
    await expect(text).toMatchFileSnapshot("golden/copilot-lockdown.txt");
  });
});

describe("tempa lockdown copilot", () => {
  it("writes the pack into the folder, with the endpoint from the cached discovery document", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    await getDiscovery(ctx, cp.endpoint);
    ctx.cwd = tempDir();
    expect(await run(["lockdown", "copilot", "--tempa-path", "/usr/local/bin/tempa"], ctx)).toBe(0);
    const out = join(ctx.cwd, "tempa-copilot-lockdown");
    expect(walk(out).sort()).toEqual([
      "managed-settings.json",
      "mdm/GitHubCopilot.reg",
      "mdm/com.github.copilot.plist",
      "policy.d/50-tempa.json",
    ]);
    const settings = JSON.parse(readFileSync(join(out, "managed-settings.json"), "utf8")) as {
      telemetry: { endpoint: string };
      extraKnownMarketplaces: Record<string, unknown>;
    };
    expect(settings.telemetry.endpoint).toBe(`${cp.endpoint}/otel`);
    // The Copilot plugin's own repository, readable without access to Devleaps/tempa (TEMPA-116).
    expect(settings.extraKnownMarketplaces).toEqual({
      devleaps: { source: { source: "github", repo: "Devleaps/tempa-copilot" }, autoUpdate: true },
    });
    expect(ctx.out.at(-1)).toContain("Tempa wrote nothing outside this folder");
    expect(ctx.out.at(-1)).toContain("https://tempa.devleaps.nl/docs/install#locking-copilot-down");
  });

  it("needs an absolute tempa path, and refuses to write where Copilot reads managed settings", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    expect(await run(["lockdown", "copilot"], ctx)).toBe(2);
    expect(await run(["lockdown", "copilot", "--tempa-path", "tempa"], ctx)).toBe(2);
    for (const out of [
      "/etc/github-copilot",
      "/etc/github-copilot/policy.d",
      "/Library/Application Support/GitHubCopilot",
    ]) {
      expect(
        await run(["lockdown", "copilot", "--tempa-path", "/usr/local/bin/tempa", "--out", out], ctx),
      ).toBe(2);
    }
    expect(ctx.err.join("\n")).toContain("is where Copilot reads managed settings");
    expect(existsSync("/etc/github-copilot/policy.d/50-tempa.json")).toBe(false);
    expect(await run(["lockdown", "gemini-cli", "--tempa-path", "/usr/local/bin/tempa"], ctx)).toBe(2);
  });

  it("leaves telemetry out on request", async () => {
    // (Copilot only; Codex's pack has no telemetry, see below.)
    const ctx = testContext();
    ctx.cwd = tempDir();
    const args = [
      "lockdown",
      "copilot",
      "--tempa-path",
      "/usr/local/bin/tempa",
      "--no-telemetry",
      "--out",
      "pack",
    ];
    expect(await run(args, ctx)).toBe(0);
    const settings = JSON.parse(readFileSync(join(ctx.cwd, "pack/managed-settings.json"), "utf8")) as object;
    expect(settings).not.toHaveProperty("telemetry");
  });
});
