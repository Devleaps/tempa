// The Windows launcher (TEMPA-115): tempa-launch.ps1, through tempa-launch.cmd on Windows. The PowerShell tests run
// wherever PowerShell is (Windows PowerShell on Windows, pwsh elsewhere when installed); the .cmd tests on Windows.
import { spawnSync } from "node:child_process";
import { chmodSync, copyFileSync, mkdirSync, writeFileSync } from "node:fs";
import { delimiter, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { tempDir } from "./helpers.js";

const core = fileURLToPath(new URL("../../plugins/core/bin/", import.meta.url));
const windows = process.platform === "win32";

/** Its full path: the tests run it with a PATH that has no node, and so maybe no PowerShell either. */
function findPowerShell(): string | undefined {
  if (windows) {
    const root = process.env.SystemRoot ?? "C:\\Windows";
    return join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
  }
  const found = spawnSync("sh", ["-c", "command -v pwsh"], { encoding: "utf8" }).stdout.trim();
  return found || undefined;
}
const powershell = findPowerShell();

/** A PATH without node: only the system's own tools. */
const systemPath = windows
  ? [
      join(process.env.SystemRoot ?? "C:\\Windows", "System32"),
      join(process.env.SystemRoot ?? "C:\\Windows", "System32", "WindowsPowerShell", "v1.0"),
    ].join(delimiter)
  : "/usr/bin:/bin";

/** On Windows, the environment minus PATH and TEMPA_*; elsewhere nothing. */
const inherited: Record<string, string> = windows
  ? Object.fromEntries(
      Object.entries(process.env).flatMap(([k, v]) =>
        v === undefined || k.toUpperCase() === "PATH" || k.toUpperCase().startsWith("TEMPA_") ? [] : [[k, v]],
      ),
    )
  : {};

/** A copy of the launcher in its own plugin bin/, optionally with a bundled CLI next to it. */
function plugin(cli?: string): string {
  const bin = join(tempDir(), "bin");
  mkdirSync(bin, { recursive: true });
  for (const f of ["tempa-launch.ps1", "tempa-launch.cmd"]) copyFileSync(join(core, f), join(bin, f));
  if (cli !== undefined) writeFileSync(join(bin, "tempa.mjs"), cli);
  return bin;
}

function script(dir: string, name: string, content: string): string {
  mkdirSync(dir, { recursive: true });
  const path = join(dir, name);
  writeFileSync(path, content);
  chmodSync(path, 0o755);
  return path;
}

function ps(bin: string, args: string[], env: Record<string, string> = {}, input = "") {
  const home = tempDir();
  const r = spawnSync(
    powershell as string,
    [
      "-NoLogo",
      "-NoProfile",
      "-NonInteractive",
      "-ExecutionPolicy",
      "Bypass",
      "-File",
      join(bin, "tempa-launch.ps1"),
      ...args,
    ],
    {
      input,
      encoding: "utf8",
      env: {
        // Windows PowerShell needs the session's other variables (it takes half a minute to start without
        // them); only PATH and Tempa's own are the test's.
        ...inherited,
        PATH: systemPath,
        HOME: home,
        USERPROFILE: home,
        SystemRoot: process.env.SystemRoot ?? "",
        TEMPA_HOME: join(home, ".tempa"),
        TEMPA_LAUNCH_PATH_ONLY: "1",
        ...env,
      },
    },
  );
  return { code: r.status, stdout: r.stdout.trim(), stderr: r.stderr };
}

const pre = JSON.stringify({ hook_event_name: "PreToolUse", session_id: "s", cwd: "/", tool_name: "Bash" });
const echoArgs = "console.log(JSON.stringify(process.argv.slice(2)))\n";

/** PowerShell takes about a second to start, more on a CI runner. */
const SLOW = { timeout: 60_000 };

describe.skipIf(!powershell)("tempa-launch.ps1 (TEMPA-115)", SLOW, () => {
  it("runs the bundled CLI with Node and passes the arguments through", () => {
    const r = ps(plugin(echoArgs), ["hook", "--harness", "claude-code"], { TEMPA_NODE: process.execPath });
    expect(r.code).toBe(0);
    expect(JSON.parse(r.stdout)).toEqual(["hook", "--harness", "claude-code"]);
  });

  it("gives a hook its stdin", () => {
    const r = ps(
      plugin("process.stdin.pipe(process.stdout)\n"),
      ["hook"],
      { TEMPA_NODE: process.execPath },
      pre,
    );
    expect(r.stdout).toBe(pre);
  });

  it("takes TEMPA_CLI over the bundled CLI, and the remembered cli-path when there is none", () => {
    const forced = script(tempDir(), "tempa.js", "console.log('forced')\n");
    expect(ps(plugin(echoArgs), ["status"], { TEMPA_NODE: process.execPath, TEMPA_CLI: forced }).stdout).toBe(
      "forced",
    );
    const home = join(tempDir(), ".tempa");
    const remembered = script(tempDir(), "tempa.js", "console.log('remembered')\n");
    mkdirSync(home, { recursive: true });
    writeFileSync(join(home, "cli-path"), `${remembered}\n`);
    writeFileSync(join(home, "node-path"), `${process.execPath}\n`);
    expect(ps(plugin(), ["status"], { TEMPA_HOME: home }).stdout).toBe("remembered");
  });

  it("fails closed when the CLI crashes during a hook", () => {
    const r = ps(
      plugin("this is not javascript\n"),
      ["hook", "--harness", "claude-code"],
      { TEMPA_NODE: process.execPath },
      pre,
    );
    expect(r.code).toBe(2);
    expect(r.stderr).toContain("blocking (fail closed)");
  });

  it("denies the tool call with the fix when Node is missing", () => {
    const r = ps(plugin(echoArgs), ["hook", "--harness", "claude-code"], {}, pre);
    expect(r.code).toBe(0);
    const out = JSON.parse(r.stdout);
    expect(out.hookSpecificOutput.permissionDecision).toBe("deny");
    expect(out.hookSpecificOutput.permissionDecisionReason).toContain(
      "Tempa is not running: it needs Node.js 20 or newer and none was found.",
    );
  });

  it("explains a missing CLI at session start and blocks prompts", () => {
    const env = { TEMPA_NODE: process.execPath };
    const start = JSON.parse(
      ps(plugin(), ["hook"], env, JSON.stringify({ hook_event_name: "SessionStart" })).stdout,
    );
    expect(start.systemMessage).toContain("the tempa CLI was not found");
    expect(start.hookSpecificOutput.hookEventName).toBe("SessionStart");
    const prompt = ps(plugin(), ["hook"], env, JSON.stringify({ hook_event_name: "UserPromptSubmit" }));
    expect(JSON.parse(prompt.stdout)).toMatchObject({ decision: "block" });
  });

  it("fails closed with exit 2 for Copilot and Codex, and exits 127 outside hooks", () => {
    for (const args of [
      ["hook", "--harness", "copilot"],
      ["hook", "--harness=codex"],
    ]) {
      const r = ps(plugin(), args, {}, pre);
      expect(r.code).toBe(2);
      expect(r.stdout).toBe("");
      expect(r.stderr).toContain("blocking (fail closed)");
    }
    const outside = ps(plugin(), ["mcp"]);
    expect(outside.code).toBe(127);
    expect(outside.stderr).toContain("tempa-launch: it needs Node.js 20 or newer");
  });

  it("runs a standalone binary first, with no Node at all", () => {
    const binary = windows
      ? script(tempDir(), "tempa.cmd", "@echo binary %*\r\n")
      : script(tempDir(), "tempa", '#!/bin/sh\necho "binary $*"\n');
    const r = ps(plugin(echoArgs), ["status", "--offline"], { TEMPA_BINARY: binary });
    expect(r).toMatchObject({ code: 0, stdout: "binary status --offline" });
    // TEMPA_CLI means the JavaScript CLI, whatever binary there is.
    const cli = script(tempDir(), "tempa.js", "console.log('cli')\n");
    expect(
      ps(plugin(), ["status"], { TEMPA_BINARY: binary, TEMPA_CLI: cli, TEMPA_NODE: process.execPath }).stdout,
    ).toBe("cli");
  });
});

describe.skipIf(!windows)("tempa-launch.cmd (TEMPA-115)", SLOW, () => {
  function cmd(bin: string, args: string[], env: Record<string, string>, input = "") {
    const home = tempDir();
    const r = spawnSync("cmd.exe", ["/d", "/c", join(bin, "tempa-launch.cmd"), ...args], {
      input,
      encoding: "utf8",
      env: {
        ...inherited,
        PATH: systemPath,
        USERPROFILE: home,
        TEMPA_HOME: join(home, ".tempa"),
        TEMPA_LAUNCH_PATH_ONLY: "1",
        ...env,
      },
    });
    return { code: r.status, stdout: r.stdout.trim(), stderr: r.stderr };
  }

  it("runs the PowerShell launcher with the arguments, and passes its exit code on", () => {
    const r = cmd(plugin(echoArgs), ["hook", "--harness", "copilot"], { TEMPA_NODE: process.execPath });
    expect(r.code).toBe(0);
    expect(JSON.parse(r.stdout)).toEqual(["hook", "--harness", "copilot"]);
    expect(cmd(plugin(), ["hook", "--harness", "copilot"], {}, pre).code).toBe(2);
  });

  it("runs Gemini's hook line as Gemini does on Windows: PowerShell, node and tempa-launch.mjs (TEMPA-151)", () => {
    const bin = plugin("process.stdin.pipe(process.stdout)\n");
    copyFileSync(join(core, "tempa-launch.mjs"), join(bin, "tempa-launch.mjs"));
    // The extension's command with ${extensionPath}${/} filled in and Gemini's own exit-code suffix; node by its full
    // path (the test's PATH has none), hence the `&`.
    const line =
      `& "${process.execPath}" "${join(bin, "tempa-launch.mjs")}" hook --harness gemini-cli; ` +
      "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }";
    const home = tempDir();
    const run = (env: Record<string, string>) =>
      spawnSync(powershell as string, ["-NoProfile", "-Command", line], {
        input: pre,
        encoding: "utf8",
        env: {
          ...inherited,
          PATH: systemPath,
          USERPROFILE: home,
          TEMPA_HOME: join(home, ".tempa"),
          TEMPA_LAUNCH_PATH_ONLY: "1",
          ...env,
        },
      });
    const answered = run({ TEMPA_NODE: process.execPath });
    expect(answered.status).toBe(0);
    expect(answered.stdout.trim()).toBe(pre);
    // No Node for the CLI: the launcher explains it on stderr and exits 2, which Gemini reads as a deny.
    const blocked = run({});
    expect(blocked.status).toBe(2);
    expect(blocked.stderr).toContain("blocking (fail closed)");
  });

  it("answers Antigravity's hook line with a JSON deny and exit 0 when Tempa cannot start (TEMPA-177)", () => {
    const bin = plugin("process.stdin.pipe(process.stdout)\n");
    copyFileSync(join(core, "tempa-launch.mjs"), join(bin, "tempa-launch.mjs"));
    const pluginRoot = join(bin, "..");
    // The hook's command, `node ./bin/tempa-launch.mjs hook --harness antigravity --event PreToolUse`, split on
    // whitespace and run without a shell from the plugin root, as Antigravity's ACP server runs it; node by its full
    // path (the test's PATH has none).
    const run = (env: Record<string, string>) =>
      spawnSync(
        process.execPath,
        ["./bin/tempa-launch.mjs", "hook", "--harness", "antigravity", "--event", "PreToolUse"],
        {
          cwd: pluginRoot,
          input: pre,
          encoding: "utf8",
          env: {
            ...inherited,
            PATH: systemPath,
            USERPROFILE: tempDir(),
            TEMPA_HOME: join(tempDir(), ".tempa"),
            TEMPA_LAUNCH_PATH_ONLY: "1",
            ...env,
          },
        },
      );
    const answered = run({ TEMPA_NODE: process.execPath });
    expect(answered.status).toBe(0);
    expect(answered.stdout.trim()).toBe(pre);
    // No Node for the CLI: Antigravity ignores a non-zero exit, so the deny is in the answer itself.
    const blocked = run({});
    expect(blocked.status).toBe(0);
    const deny = JSON.parse(blocked.stdout) as { decision: string; reason: string };
    expect(deny.decision).toBe("deny");
    expect(deny.reason).toContain("agy plugin install");
  });

  it("runs the plugin's own tempa-win-x64.exe", () => {
    const bin = plugin(echoArgs);
    // Node itself stands in for the binary: it answers --version.
    copyFileSync(process.execPath, join(bin, "tempa-win-x64.exe"));
    const r = cmd(bin, ["--version"], { PROCESSOR_ARCHITECTURE: "AMD64" });
    expect(r.stdout).toBe(process.version);
  });
});
