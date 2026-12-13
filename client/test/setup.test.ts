import { chmodSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { setupCommand } from "../src/commands/setup.js";
import type { CheckResult, ExecFn, ExecResult } from "../src/doctor.js";
import { runChecks } from "../src/doctor.js";
import { COPILOT } from "../src/harness/matrices.js";
import { PLUGIN_SPECS } from "../plugins/build.js";
import {
  CLAUDE_CODE_PLUGIN_REPO,
  COPILOT_PLUGIN_REPO,
  INSTALLS,
  antigravityPluginDir,
  codexPluginDir,
  copilotPluginDir,
  detectHarnesses,
  geminiExtensionDir,
  setupCommandsJson,
  shellLine,
  supportLine,
} from "../src/setup.js";
import type { TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";

interface Recorder {
  exec: ExecFn;
  calls: string[];
}

/** Records every command; `claude plugin list` answers `plugins`, anything in `fail` exits 1. */
function recorder(options: { claude?: boolean; plugins?: unknown[]; fail?: string[] } = {}): Recorder {
  const calls: string[] = [];
  const exec: ExecFn = async (command, args): Promise<ExecResult> => {
    const line = [command, ...args].join(" ");
    calls.push(line);
    if (options.fail?.includes(line)) return { code: 1, stdout: "", stderr: "no access to Devleaps/tempa" };
    if (line === "claude --version") {
      return options.claude
        ? { code: 0, stdout: "2.1.302 (Claude Code)\n", stderr: "" }
        : { code: null, stdout: "", stderr: "ENOENT" };
    }
    if (line === "claude plugin list --json") {
      return { code: 0, stdout: JSON.stringify(options.plugins ?? []), stderr: "" };
    }
    if (command === "/bin/sh") return { code: 0, stdout: "0.1.4\n", stderr: "" };
    return { code: 0, stdout: "", stderr: "" };
  };
  return { exec, calls };
}

/** A machine: binaries on the PATH (empty executables) and harness config folders in the home directory. */
function machine(options: { binaries?: string[]; dirs?: string[] } = {}): TestContext {
  const ctx = testContext();
  const bin = tempDir();
  for (const name of options.binaries ?? []) {
    writeFileSync(join(bin, name), "#!/bin/sh\n");
    chmodSync(join(bin, name), 0o755);
  }
  ctx.env.PATH = bin;
  for (const dir of options.dirs ?? []) mkdirSync(join(ctx.home, dir), { recursive: true });
  return ctx;
}

function installCopilotPlugin(ctx: TestContext): void {
  const dir = join(copilotPluginDir(ctx), "bin");
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, "tempa-launch"), "#!/bin/sh\n");
}

/** Codex keeps one folder per installed version of the plugin. */
function installCodexPlugin(ctx: TestContext, version = "0.1.4"): string {
  const root = join(ctx.home, ".codex/plugins/cache/devleaps/tempa", version);
  mkdirSync(join(root, "bin"), { recursive: true });
  writeFileSync(join(root, "bin/tempa-launch"), "#!/bin/sh\n");
  return root;
}

// `codex plugin add` installs from the command line (Codex CLI 0.157, TEMPA-149).
const INSTALL_CODEX = ["codex plugin marketplace add Devleaps/tempa", "codex plugin add tempa@devleaps"];

// From the Copilot plugin's own repository, not Devleaps/tempa (TEMPA-171, TEMPA-116).
const INSTALL_COPILOT = [
  "copilot plugin marketplace add Devleaps/tempa-copilot",
  "copilot plugin install tempa@devleaps",
];

describe("harness detection", () => {
  it("finds a harness by its binary on the PATH or its config folder, and only looks", async () => {
    const ctx = machine({ binaries: ["claude"], dirs: [".copilot", ".codex"] });
    const before = readdirSync(ctx.home, { recursive: true });
    const { exec, calls } = recorder({ claude: true });
    const found = Object.fromEntries((await detectHarnesses(ctx, exec)).map((h) => [h.descriptor.id, h]));
    expect(found["claude-code"]).toMatchObject({ found: true, plugin: false });
    expect(found["claude-code"]?.binary).toMatch(/claude$/);
    expect(found.copilot).toMatchObject({
      found: true,
      plugin: false,
      configDir: join(ctx.home, ".copilot"),
    });
    expect(found.codex).toMatchObject({ found: true, plugin: false });
    expect(found.codex?.install.map((argv) => argv.join(" "))).toEqual(INSTALL_CODEX);
    expect(found["gemini-cli"]?.found).toBe(false);
    expect(readdirSync(ctx.home, { recursive: true })).toEqual(before);
    expect(calls).toEqual(["claude plugin list --json"]);
  });

  it("offers the Gemini extension from its release branch, and sees it once installed (TEMPA-151)", async () => {
    const ctx = machine({ binaries: ["gemini"] });
    const gemini = async () =>
      (await detectHarnesses(ctx, recorder().exec)).find((h) => h.descriptor.id === "gemini-cli");
    const before = await gemini();
    expect(before).toMatchObject({ found: true, plugin: false });
    expect(before?.install.map((argv) => argv.join(" "))).toEqual([
      "gemini extensions install https://github.com/Devleaps/tempa --ref plugin-release-gemini-cli --consent",
    ]);
    mkdirSync(geminiExtensionDir(ctx), { recursive: true });
    writeFileSync(join(geminiExtensionDir(ctx), "gemini-extension.json"), "{}");
    expect(await gemini()).toMatchObject({ found: true, plugin: true });
  });

  it("knows Antigravity's plugin: install from the release branch, installed in ~/.gemini/config (TEMPA-177)", async () => {
    const ctx = machine({ binaries: ["agy"] });
    const antigravity = async () =>
      (await detectHarnesses(ctx, recorder().exec)).find((h) => h.descriptor.id === "antigravity");
    // Offered since the hook adapter made the harness supported (TEMPA-178).
    const before = await antigravity();
    expect(before).toMatchObject({ found: true, plugin: false });
    expect(before?.install.map((argv) => argv.join(" "))).toEqual([
      "agy plugin install https://github.com/Devleaps/tempa/tree/plugin-release-antigravity",
    ]);
    expect(antigravityPluginDir(ctx)).toBe(join(ctx.home, ".gemini", "config", "plugins", "tempa"));
    mkdirSync(antigravityPluginDir(ctx), { recursive: true });
    writeFileSync(join(antigravityPluginDir(ctx), "plugin.json"), "{}");
    expect(await antigravity()).toMatchObject({ found: true, plugin: true });
    expect(await INSTALLS.antigravity.pluginInstalled(ctx, recorder().exec)).toBe(true);
    ctx.env.GEMINI_HOME = join(tempDir(), "gemini-home");
    expect(antigravityPluginDir(ctx)).toBe(join(ctx.env.GEMINI_HOME, "config", "plugins", "tempa"));
  });

  it("follows COPILOT_HOME and sees an installed Copilot plugin", async () => {
    const ctx = machine();
    ctx.env.COPILOT_HOME = join(tempDir(), "copilot-home");
    installCopilotPlugin(ctx);
    const copilot = (await detectHarnesses(ctx, recorder().exec)).find((h) => h.descriptor.id === "copilot");
    expect(copilot).toMatchObject({ found: true, plugin: true, configDir: ctx.env.COPILOT_HOME });
  });

  it("follows CODEX_HOME and finds the newest installed version of the Codex plugin", async () => {
    const ctx = machine();
    expect(codexPluginDir(ctx)).toBeUndefined();
    installCodexPlugin(ctx, "0.1.9");
    const newest = installCodexPlugin(ctx, "0.1.10");
    expect(codexPluginDir(ctx)).toBe(newest);
    const codex = (await detectHarnesses(ctx, recorder().exec)).find((h) => h.descriptor.id === "codex");
    expect(codex).toMatchObject({ found: true, plugin: true });
    ctx.env.CODEX_HOME = join(tempDir(), "codex-home");
    expect(codexPluginDir(ctx)).toBeUndefined();
  });

  it("says what Tempa supports per harness, from the capability matrix", () => {
    expect(supportLine(COPILOT)).toBe(
      "supported: 7 of 9 capabilities native, commands degraded (commands-as-skills), " +
        "telemetry degraded (decisions-from-hook); hooks fail open on a timeout",
    );
  });
});

describe("tempa setup", () => {
  it("shows every harness and prints the install commands without running them", async () => {
    const ctx = machine({ binaries: ["claude", "copilot"], dirs: [".codex"] });
    const { exec, calls } = recorder({ claude: true, plugins: [{ id: "tempa@devleaps", enabled: true }] });
    expect(await setupCommand({ exec })(ctx, { positionals: [], options: {} })).toBe(0);
    const text = ctx.out.join("\n");
    expect(text).toContain("Claude Code (claude-code): found (");
    expect(text).toContain("  Tempa: supported: 9 of 9 capabilities native; hooks fail closed");
    expect(text).toContain("  Plugin: tempa@devleaps installed");
    expect(text).toContain("GitHub Copilot (copilot): found (");
    expect(text).toContain(`  Plugin: not installed; to install it:\n    ${INSTALL_COPILOT.join("\n    ")}`);
    expect(text).toContain("Codex (codex): found (");
    expect(text).toContain(
      `  Plugin: not installed; to install it:\n    ${INSTALL_CODEX.join("\n    ")}\n    then trust Tempa's hooks in Codex: /hooks`,
    );
    expect(text).toContain("Gemini CLI (gemini-cli): not found");
    expect(text).toContain("Run tempa setup --yes to run the install commands above.");
    expect(text).toContain("Login: not logged in. Run tempa login once; every harness uses that login.");
    expect(calls.filter((c) => c.includes("install") || c.includes("marketplace"))).toEqual([]);
  });

  it("runs the install commands with --yes, in order", async () => {
    const ctx = machine({ binaries: ["copilot"] });
    const { exec, calls } = recorder();
    expect(await setupCommand({ exec })(ctx, { positionals: [], options: { yes: true } })).toBe(0);
    expect(calls.filter((c) => c.startsWith("copilot"))).toEqual(INSTALL_COPILOT);
    expect(ctx.out).toContain(`$ ${INSTALL_COPILOT[0]}`);
    expect(ctx.out.join("\n")).not.toContain("Run tempa setup --yes");
  });

  it("adds Codex's marketplace and installs the plugin with --yes, and says to trust its hooks", async () => {
    const ctx = machine({ binaries: ["codex"] });
    const { exec, calls } = recorder();
    expect(await setupCommand({ exec })(ctx, { positionals: [], options: { yes: true } })).toBe(0);
    expect(calls.filter((c) => c.startsWith("codex"))).toEqual(INSTALL_CODEX);
    expect(ctx.out).toContain("Codex: then trust Tempa's hooks in Codex: /hooks");
  });

  it("stops a harness's install at the first failing command and exits 1", async () => {
    const ctx = machine({ binaries: ["copilot"] });
    const { exec, calls } = recorder({ fail: [INSTALL_COPILOT[0] as string] });
    expect(await setupCommand({ exec })(ctx, { positionals: [], options: { yes: true } })).toBe(1);
    expect(calls.filter((c) => c.startsWith("copilot"))).toEqual([INSTALL_COPILOT[0]]);
    expect(ctx.err.join("\n")).toContain("no access to Devleaps/tempa");
  });

  it("has nothing to install when every found harness has the plugin, and shows the shared login", async () => {
    const ctx = machine({ dirs: [".copilot"] });
    installCopilotPlugin(ctx);
    const cp = new FakeControlPlane(ctx.clock);
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    expect(await setupCommand({ exec: recorder().exec })(ctx, { positionals: [], options: {} })).toBe(0);
    const text = ctx.out.join("\n");
    expect(text).not.toContain("tempa setup --yes");
    expect(text).toMatch(/Login: .+ on https:\/\/tempa\.example\.test; every harness uses this login\./);
  });

  it("says so when no harness is on the machine", async () => {
    const ctx = machine();
    expect(await setupCommand({ exec: recorder().exec })(ctx, { positionals: [], options: {} })).toBe(0);
    expect(ctx.out.join("\n")).toContain("No coding harness found.");
  });

  it("is a registered command that rejects unknown options", async () => {
    expect(await run(["setup", "--bogus"], testContext())).toBe(2);
  });
});

describe("tempa doctor per harness", () => {
  const byName = (results: CheckResult[]) => Object.fromEntries(results.map((r) => [r.name, r]));

  it("checks Codex's plugin and starts its launcher", async () => {
    const ctx = machine({ binaries: ["codex"] });
    const root = installCodexPlugin(ctx);
    const { exec, calls } = recorder();
    const results = byName(await runChecks(ctx, { exec, repoDir: tempDir() }));
    expect(results.Codex).toMatchObject({ status: "pass" });
    expect(results["Codex launch"]).toMatchObject({ status: "pass" });
    expect(calls).toContain(`/bin/sh ${join(root, "bin", "tempa-launch")} --version`);
    // TEMPA-145: the IDE extension needs the user-level hooks, and the developer's own hooks.json stays theirs.
    expect(results["Codex hooks (IDE extension)"]).toMatchObject({ status: "warn" });
    expect(results["Codex hooks (IDE extension)"]?.fix).toContain("tempa sync --harness codex");
    writeFileSync(join(ctx.home, ".codex/hooks.json"), '{"hooks":{}}\n');
    const own = byName(await runChecks(ctx, { exec, repoDir: tempDir() }));
    expect(own["Codex hooks (IDE extension)"]?.detail).toContain("is your own");
    writeFileSync(join(ctx.home, ".codex/hooks.json"), '{"description":"tempa: managed by Tempa"}\n');
    const ours = byName(await runChecks(ctx, { exec, repoDir: tempDir() }));
    expect(ours["Codex hooks (IDE extension)"]).toMatchObject({ status: "pass" });
  });

  it("checks Copilot instead of Claude Code on a Copilot-only machine, and fails a Codex without the plugin", async () => {
    const ctx = machine({ binaries: ["copilot"], dirs: [".codex"] });
    installCopilotPlugin(ctx);
    const { exec, calls } = recorder();
    const results = byName(await runChecks(ctx, { exec, repoDir: tempDir() }));
    expect(results.Harnesses).toMatchObject({ status: "pass", detail: "found: Codex, GitHub Copilot" });
    expect(results["Claude Code"]).toMatchObject({
      status: "pass",
      detail: "not installed; nothing to check",
    });
    expect(results.Plugin).toBeUndefined();
    expect(results["GitHub Copilot"]).toMatchObject({ status: "pass" });
    expect(results["GitHub Copilot launch"]).toMatchObject({ status: "pass" });
    expect(calls).toContain(`/bin/sh ${join(copilotPluginDir(ctx), "bin", "tempa-launch")} --version`);
    expect(results.Codex).toMatchObject({ status: "fail" });
    for (const command of INSTALL_CODEX) expect(results.Codex?.fix).toContain(command);
    expect(results.Codex?.fix).toContain("/hooks");
    expect(results.Telemetry?.status).toBe("pass");
  });

  it("checks Antigravity's plugin and starts its launcher (TEMPA-177, TEMPA-178)", async () => {
    const ctx = machine({ binaries: ["agy"] });
    const missing = byName(await runChecks(ctx, { exec: recorder().exec, repoDir: tempDir() }));
    expect(missing.Antigravity).toMatchObject({ status: "fail" });
    expect(missing.Antigravity?.fix).toContain(
      "agy plugin install https://github.com/Devleaps/tempa/tree/plugin-release-antigravity",
    );
    mkdirSync(join(antigravityPluginDir(ctx), "bin"), { recursive: true });
    writeFileSync(join(antigravityPluginDir(ctx), "plugin.json"), "{}");
    writeFileSync(join(antigravityPluginDir(ctx), "bin/tempa-launch"), "#!/bin/sh\n");
    const { exec, calls } = recorder();
    const results = byName(await runChecks(ctx, { exec, repoDir: tempDir() }));
    expect(results.Antigravity).toMatchObject({ status: "pass" });
    expect(results["Antigravity launch"]).toMatchObject({ status: "pass" });
    expect(calls).toContain(`/bin/sh ${join(antigravityPluginDir(ctx), "bin", "tempa-launch")} --version`);
  });

  it("fails a found Copilot without the plugin, with tempa setup as the fix", async () => {
    const ctx = machine({ binaries: ["copilot"] });
    const results = byName(await runChecks(ctx, { exec: recorder().exec, repoDir: tempDir() }));
    expect(results["GitHub Copilot"]).toMatchObject({ status: "fail" });
    expect(results["GitHub Copilot"]?.fix).toContain("tempa setup --yes");
    expect(results["GitHub Copilot"]?.fix).toContain(INSTALL_COPILOT[1]);
  });

  it("still fails Claude Code when no supported harness is installed", async () => {
    const ctx = machine();
    const results = byName(await runChecks(ctx, { exec: recorder().exec, repoDir: tempDir() }));
    expect(results.Harnesses?.status).toBe("warn");
    expect(results["Claude Code"]?.status).toBe("fail");
  });
});

describe("the install commands for the control plane (TEMPA-106)", () => {
  it("reach api/tempa_api/harness_setup.json, generated from tempa setup's own commands", () => {
    const file = new URL("../../api/tempa_api/harness_setup.json", import.meta.url);
    if (process.env.TEMPA_WRITE_HARNESSES) writeFileSync(file, setupCommandsJson());
    const committed = readFileSync(file, "utf8");
    expect(committed, "run TEMPA_WRITE_HARNESSES=1 pnpm --filter @devleaps/tempa test setup").toBe(
      setupCommandsJson(),
    );
    const parsed = JSON.parse(committed) as {
      install_path: string;
      harnesses: { id: string; commands: string[]; next: string | null }[];
    };
    expect(parsed.install_path).toBe("public");
    expect(parsed.harnesses.find((h) => h.id === "claude-code")?.commands).toEqual([
      "claude plugin marketplace add Devleaps/tempa-claude-code",
      "claude plugin install tempa@devleaps",
    ]);
    expect(parsed.harnesses.find((h) => h.id === "codex")?.next).toContain("/hooks");
  });
});

describe("no Devleaps-only assumptions (TEMPA-116)", () => {
  const srcDir = new URL("../src/", import.meta.url);
  const files = readdirSync(srcDir, { recursive: true, encoding: "utf8" })
    .filter((f) => f.endsWith(".ts") && !f.startsWith("generated"))
    .map((f) => ({ path: f, text: readFileSync(new URL(f, srcDir), "utf8") }));

  it("sends nobody to a file in the private repository, to GitHub Packages or to Atlas", () => {
    for (const pattern of [
      /github\.com\/Devleaps\/tempa\/blob/,
      /npm i -g @devleaps/,
      /npm\.pkg\.github\.com/,
      /\batlas\b/i,
    ]) {
      expect(
        files.filter((f) => pattern.test(f.text)).map((f) => f.path),
        String(pattern),
      ).toEqual([]);
    }
  });

  it("installs Claude Code and Copilot from their plugin repositories", () => {
    expect(CLAUDE_CODE_PLUGIN_REPO).toBe(PLUGIN_SPECS["claude-code"].repo?.name);
    expect(COPILOT_PLUGIN_REPO).toBe(PLUGIN_SPECS.copilot.repo?.name);
    for (const id of ["claude-code", "copilot"] as const) {
      const lines = INSTALLS[id].install.map(shellLine).join("\n");
      expect(lines).not.toMatch(/Devleaps\/tempa(?![-\w])/);
    }
    expect(INSTALLS["claude-code"].install[0]).toEqual([
      "claude",
      "plugin",
      "marketplace",
      "add",
      CLAUDE_CODE_PLUGIN_REPO,
    ]);
    expect(INSTALLS.copilot.install[0]).toEqual([
      "copilot",
      "plugin",
      "marketplace",
      "add",
      COPILOT_PLUGIN_REPO,
    ]);
  });

  it("links the public docs, not docs/*.md, in doctor's fixes for Claude Code and Copilot", async () => {
    const ctx = machine({ binaries: ["claude", "copilot"] });
    const results = await runChecks(ctx, { exec: recorder({ claude: true }).exec, repoDir: tempDir() });
    const fixes = results.map((r) => r.fix ?? "").join("\n");
    expect(fixes).toContain(`claude plugin marketplace add ${CLAUDE_CODE_PLUGIN_REPO}`);
    expect(fixes).toContain(`copilot plugin marketplace add ${COPILOT_PLUGIN_REPO}`);
    expect(fixes).not.toMatch(/docs\/[\w-]+\.md|Devleaps\/tempa(?![-\w])|@devleaps\/tempa/);
  });
});
