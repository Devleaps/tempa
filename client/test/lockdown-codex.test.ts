// The lock-down pack for Codex (TEMPA-148): a generated requirements.toml, never a machine's managed location.
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import type { CodexLockdownOptions } from "../src/lockdown/codex.js";
import { codexLockdownPack, codexPlist, codexRequirements } from "../src/lockdown/codex.js";
import { tempDir, testContext } from "./helpers.js";

const OPTIONS: CodexLockdownOptions = {
  tempaPath: "/usr/local/bin/tempa",
  tempaPathWindows: "C:\\Program Files\\Tempa\\tempa.cmd",
  marketplaceUrl: "https://github.com/Devleaps/tempa.git",
  marketplace: "devleaps",
  strictMarketplaces: true,
  onlyTempaMcp: true,
};

function walk(dir: string, root = dir): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path, root) : [relative(root, path).split(sep).join("/")];
  });
}

describe("Codex's requirements.toml", () => {
  it("runs only managed hooks: Tempa's, for every event and with the timeouts of the plugin's hooks", () => {
    const toml = codexRequirements(OPTIONS);
    expect(toml.split("\n")[2]).toBe("allow_managed_hooks_only = true");
    expect(toml).toContain("[features]\nhooks = true\n");
    const plugin = JSON.parse(
      readFileSync(new URL("../../plugins/overlays/codex/hooks/hooks.json", import.meta.url), "utf8"),
    ) as { hooks: Record<string, { hooks: { timeout: number }[] }[]> };
    for (const [event, [group]] of Object.entries(plugin.hooks)) {
      expect(toml).toContain(
        [
          `[[hooks.${event}]]`,
          `[[hooks.${event}.hooks]]`,
          'type = "command"',
          "command = '/usr/local/bin/tempa hook --harness codex'",
          "command_windows = \"& 'C:\\\\Program Files\\\\Tempa\\\\tempa.cmd' hook --harness codex; exit $LASTEXITCODE\"",
          `timeout = ${group?.hooks[0]?.timeout}`,
        ].join("\n"),
      );
    }
  });

  it("allows Tempa's MCP server and marketplace only when asked", () => {
    const strict = codexRequirements(OPTIONS);
    expect(strict).toContain("[mcp_servers.tempa]\nidentity = { command = '/usr/local/bin/tempa' }");
    expect(strict).toContain(
      "[marketplaces]\nrestrict_to_allowed_sources = true\n\n[marketplaces.allowed_sources.devleaps]\n" +
        "source = \"git\"\nurl = 'https://github.com/Devleaps/tempa.git'\n",
    );
    const loose = codexRequirements({ ...OPTIONS, strictMarketplaces: false, onlyTempaMcp: false });
    expect(loose).not.toContain("mcp_servers");
    expect(loose).not.toContain("marketplaces");
  });

  it("quotes a tempa path with spaces for the shell", () => {
    const toml = codexRequirements({ ...OPTIONS, tempaPath: "/opt/my tools/tempa" });
    expect(toml).toContain(`command = "'/opt/my tools/tempa' hook --harness codex"`);
  });

  it("goes into the macOS MDM payload as base64 under requirements_toml_base64", () => {
    const plist = codexPlist("allow_managed_hooks_only = true\n");
    expect(plist).toContain("<key>requirements_toml_base64</key>");
    expect(plist).toContain(
      `<string>${Buffer.from("allow_managed_hooks_only = true\n").toString("base64")}</string>`,
    );
  });

  it("is recorded as a golden pack", async () => {
    const text = codexLockdownPack(OPTIONS)
      .map((f) => `=== ${f.path}\n${f.content}`)
      .join("\n");
    await expect(text).toMatchFileSnapshot("golden/codex-lockdown.txt");
  });
});

describe("tempa lockdown codex", () => {
  it("writes the pack into the folder and says where it goes", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    expect(
      await run(["lockdown", "codex", "--tempa-path", "/usr/local/bin/tempa", "--only-tempa-mcp"], ctx),
    ).toBe(0);
    const out = join(ctx.cwd, "tempa-codex-lockdown");
    expect(walk(out).sort()).toEqual(["mdm/com.openai.codex.plist", "requirements.toml"]);
    expect(readFileSync(join(out, "requirements.toml"), "utf8")).toContain("[mcp_servers.tempa]");
    expect(ctx.out.join("\n")).toContain("/etc/codex/requirements.toml");
    expect(ctx.out.at(-1)).toContain("Tempa wrote nothing outside this folder");
  });

  it("refuses Codex's managed locations and telemetry options", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    for (const out of ["/etc/codex", "/etc/codex/managed"]) {
      expect(
        await run(["lockdown", "codex", "--tempa-path", "/usr/local/bin/tempa", "--out", out], ctx),
      ).toBe(2);
    }
    expect(ctx.err.join("\n")).toContain("is where Codex reads managed settings");
    expect(existsSync("/etc/codex/requirements.toml")).toBe(false);
    expect(
      await run(["lockdown", "codex", "--tempa-path", "/usr/local/bin/tempa", "--no-telemetry"], ctx),
    ).toBe(2);
    expect(ctx.err.join("\n")).toContain("Codex's lock-down pack has no telemetry");
  });
});
