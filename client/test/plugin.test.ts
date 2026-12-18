import { spawnSync } from "node:child_process";
import {
  chmodSync,
  copyFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  rmSync,
  statSync,
  symlinkSync,
  utimesSync,
  writeFileSync,
} from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { hostTarget } from "../sea/build.js";
import { tempDir } from "./helpers.js";

const posix = process.platform !== "win32";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const plugin = join(repoRoot, "plugins/overlays/claude-code");
const core = join(repoRoot, "plugins/core");
const launcher = join(core, "bin/tempa-launch");
const json = <T>(path: string) => JSON.parse(readFileSync(path, "utf8")) as T;

interface Handler {
  type: string;
  command: string;
  args: string[];
  timeout?: number;
  onFailure?: string;
}

describe("plugin files", () => {
  it("has a manifest named tempa and a marketplace entry for it", () => {
    expect(json<{ name: string }>(join(plugin, ".claude-plugin/plugin.json")).name).toBe("tempa");
    const market = json<{ name: string; plugins: { name: string; source: unknown; version?: string }[] }>(
      join(repoRoot, ".claude-plugin/marketplace.json"),
    );
    expect(market.name).toBe("devleaps");
    // Installed from the plugin's own repository, which the release fills with the plugin and the built CLI
    // (TEMPA-044, TEMPA-171), so existing developers follow it without doing anything.
    const entry = market.plugins.find((p) => p.name === "tempa");
    expect(entry?.source).toEqual({ source: "github", repo: "Devleaps/tempa-claude-code", ref: "main" });
    expect(entry?.version).toBeUndefined();
  });

  it("releases the plugin with the CLI version", () => {
    const manifest = json<{ version: string; description: string }>(
      join(plugin, ".claude-plugin/plugin.json"),
    );
    expect(manifest.version).toBe(json<{ version: string }>(join(repoRoot, "client/package.json")).version);
    expect(manifest.description).not.toContain("npm");
  });

  // Devleaps' release workflow; the public tree leaves it out (scripts/public-exclude.txt, TEMPA-327).
  const releaseCli = join(repoRoot, ".github/workflows/release-cli.yml");
  it.skipIf(!existsSync(releaseCli))("releases every harness's plugin from one build", () => {
    const workflow = readFileSync(releaseCli, "utf8");
    expect(workflow).toContain("contents: write");
    // One build for every harness (TEMPA-140); each released plugin goes to its own branch (TEMPA-159), and
    // the Claude Code plugin must be among them.
    expect(workflow).toContain("node client/build-plugins.mjs --cli client/dist/tempa.js");
    expect(workflow).toContain("node client/build-plugins.mjs --released");
    expect(workflow).toContain('cp -R "dist/plugins/$harness/." "$dir/"');
    expect(workflow).toContain('push -q origin "$branch"');
    expect(workflow).toContain("grep -q '^claude-code plugin-release$'");
    expect(workflow.indexOf("build-plugins.mjs")).toBeLessThan(workflow.indexOf("publish --no-git-checks"));
  });

  it("has /tempa:login and /tempa:install-cli, both through the launcher", () => {
    for (const name of ["login", "install-cli"]) {
      const text = readFileSync(join(plugin, "commands", `${name}.md`), "utf8");
      expect(text).toMatch(/^---\ndescription: /);
      expect(text).toContain('"${CLAUDE_PLUGIN_ROOT}/bin/tempa-launch"');
    }
    expect(readFileSync(join(plugin, "commands/login.md"), "utf8")).toContain("run_in_background");
    // The developer's arguments never reach a shell line as they are (TEMPA-237): checked first, then quoted.
    for (const name of ["login", "install-cli"]) {
      const text = readFileSync(join(plugin, "commands", `${name}.md`), "utf8");
      const shellBlocks = [...text.matchAll(/```sh\n([\s\S]*?)```/g)].map((m) => m[1] ?? "");
      for (const block of shellBlocks) expect(block, name).not.toContain("$ARGUMENTS");
    }
    const login = readFileSync(join(plugin, "commands/login.md"), "utf8");
    expect(login).toContain("Check the arguments before running anything");
    expect(login).toContain("login --endpoint '<URL>' --tenant '<ID>'");
    expect(readFileSync(join(plugin, "commands/install-cli.md"), "utf8")).toContain(
      '"${CLAUDE_PLUGIN_ROOT}/scripts/tempa" ~/.local/bin/tempa',
    );
    if (posix) expect(statSync(join(core, "scripts/tempa")).mode & 0o111).not.toBe(0);
  });

  it("calls the launcher for every event, failing closed where it can block", () => {
    const { hooks } = json<{ hooks: Record<string, { hooks: Handler[] }[]> }>(
      join(plugin, "hooks/hooks.json"),
    );
    expect(Object.keys(hooks).sort()).toEqual(
      ["PostToolUse", "PreToolUse", "SessionEnd", "SessionStart", "Stop", "UserPromptSubmit"].sort(),
    );
    for (const [event, groups] of Object.entries(hooks)) {
      const handler = groups[0]?.hooks[0] as Handler;
      // Shell form: Claude Code on Windows runs it through Git Bash; exec form cannot start the extensionless
      // launcher there (ENOENT).
      expect(handler).toEqual({
        type: "command",
        command: '"${CLAUDE_PLUGIN_ROOT}/bin/tempa-launch" hook --harness claude-code',
        ...(handler.timeout === undefined ? {} : { timeout: handler.timeout }),
        ...(handler.onFailure === undefined ? {} : { onFailure: handler.onFailure }),
      });
      const blocking = event === "PreToolUse" || event === "UserPromptSubmit";
      expect(handler.onFailure).toBe(blocking ? "block" : undefined);
      if (blocking) expect(handler.timeout).toBe(event === "PreToolUse" ? 10 : 5);
      if (event === "SessionEnd") expect(handler.timeout).toBeUndefined();
    }
  });

  it("declares one MCP server, tempa, running tempa mcp", () => {
    const { mcpServers } = json<{ mcpServers: Record<string, { command: string; args: string[] }> }>(
      join(plugin, ".mcp.json"),
    );
    expect(mcpServers).toEqual({
      tempa: { command: "${CLAUDE_PLUGIN_ROOT}/bin/tempa-launch", args: ["mcp"] },
    });
  });

  // Windows has no executable bit; the plugin build takes the mode from the shebang there (TEMPA-115).
  it.skipIf(!posix)("ships an executable launcher", () => {
    expect(statSync(launcher).mode & 0o111).not.toBe(0);
  });
});

function fakeBin(dir: string, name: string, script: string): string {
  mkdirSync(dir, { recursive: true });
  const path = join(dir, name);
  writeFileSync(path, script);
  chmodSync(path, 0o755);
  return path;
}

/** A PATH with only the tools the launcher needs, so a node in /usr/bin on CI cannot leak in. */
const minimalPath = (() => {
  const dir = tempDir();
  if (!posix) return dir; // the shell launcher's tests are POSIX only
  for (const tool of ["sed", "head", "dirname", "basename", "mkdir", "mv", "ls", "sort", "cat", "uname"]) {
    const found = spawnSync("sh", ["-c", `command -v ${tool}`], { encoding: "utf8" }).stdout.trim();
    symlinkSync(found, join(dir, tool));
  }
  return dir;
})();

function launch(args: string[], env: Record<string, string>, input = "", script = launcher) {
  const home = tempDir();
  const r = spawnSync("/bin/sh", [script, ...args], {
    input,
    encoding: "utf8",
    env: {
      PATH: minimalPath,
      HOME: home,
      TEMPA_HOME: join(home, ".tempa"),
      TEMPA_LAUNCH_PATH_ONLY: "1",
      ...env,
    },
  });
  return { code: r.status, stdout: r.stdout, stderr: r.stderr };
}

const pre = JSON.stringify({ hook_event_name: "PreToolUse", session_id: "s", cwd: "/", tool_name: "Bash" });

// The shell launcher runs under a POSIX shell; Windows has tempa-launch.cmd (launcher-windows.test.ts).
describe.skipIf(!posix)("tempa-launch", () => {
  it("runs the CLI with Node and passes the arguments through", () => {
    const cli = fakeBin(tempDir(), "tempa.js", "console.log(JSON.stringify(process.argv.slice(2)))\n");
    const r = launch(["hook", "--harness", "claude-code"], { TEMPA_NODE: process.execPath, TEMPA_CLI: cli });
    expect(r.code).toBe(0);
    expect(JSON.parse(r.stdout)).toEqual(["hook", "--harness", "claude-code"]);
  });

  it("fails closed when the CLI crashes during a hook", () => {
    const cli = fakeBin(tempDir(), "tempa.js", "this is not javascript\n");
    const r = launch(
      ["hook", "--harness", "claude-code"],
      { TEMPA_NODE: process.execPath, TEMPA_CLI: cli },
      pre,
    );
    expect(r.code).toBe(2);
    expect(r.stderr).toContain("blocking (fail closed)");
    const outside = launch(["status"], { TEMPA_NODE: process.execPath, TEMPA_CLI: cli });
    expect(outside.code).toBe(1);
  });

  it("finds node and tempa from the paths tempa remembered, with a minimal PATH", () => {
    const home = tempDir();
    const cli = fakeBin(tempDir(), "tempa.js", "console.log('ran')\n");
    mkdirSync(join(home, ".tempa"), { recursive: true });
    writeFileSync(join(home, ".tempa/node-path"), `${process.execPath}\n`);
    writeFileSync(join(home, ".tempa/cli-path"), `${cli}\n`);
    const r = spawnSync("/bin/sh", [launcher, "--version"], {
      encoding: "utf8",
      env: { PATH: minimalPath, HOME: home, TEMPA_LAUNCH_PATH_ONLY: "1" },
    });
    expect(r.stdout.trim()).toBe("ran");
  });

  it("asks node its version once, and again only when the binary is replaced", () => {
    const home = tempDir();
    const asked = join(home, "asked");
    const cli = fakeBin(tempDir(), "tempa.js", "console.log('ran')\n");
    const node = (version: string) =>
      fakeBin(
        join(home, "bin"),
        "node",
        `#!/bin/sh\nif [ "$1" = -v ]; then echo . >>"${asked}"; echo ${version}; exit 0; fi\nexec "${process.execPath}" "$@"\n`,
      );
    const run = () =>
      spawnSync("/bin/sh", [launcher, "--version"], {
        encoding: "utf8",
        env: {
          PATH: minimalPath,
          HOME: home,
          TEMPA_LAUNCH_PATH_ONLY: "1",
          TEMPA_NODE: node22,
          TEMPA_CLI: cli,
        },
      });
    const node22 = node("v22.4.0");
    const times = () => readFileSync(asked, "utf8").split("\n").filter(Boolean).length;
    expect(run().stdout.trim()).toBe("ran");
    expect(run().stdout.trim()).toBe("ran");
    expect(times()).toBe(1);
    // Replaced by an older node: a new file, so the launcher asks again and refuses it
    rmSync(node22);
    node("v18.20.0");
    const r = run();
    expect(r.stdout).not.toContain("ran");
    expect(r.stderr).toContain("it needs Node.js 20 or newer");
  });

  it("keeps Node's compile cache in ~/.tempa, unless the developer set one", () => {
    const home = tempDir();
    const cli = fakeBin(tempDir(), "tempa.js", "console.log(process.env.NODE_COMPILE_CACHE ?? 'none')\n");
    const run = (env: Record<string, string> = {}) =>
      spawnSync("/bin/sh", [launcher, "--version"], {
        encoding: "utf8",
        env: {
          PATH: minimalPath,
          HOME: home,
          TEMPA_LAUNCH_PATH_ONLY: "1",
          TEMPA_NODE: process.execPath,
          TEMPA_CLI: cli,
          ...env,
        },
      }).stdout.trim();
    expect(run()).toBe(join(home, ".tempa", "compile-cache"));
    expect(run({ NODE_COMPILE_CACHE: "/elsewhere" })).toBe("/elsewhere");
    expect(run({ NODE_DISABLE_COMPILE_CACHE: "1" })).toBe("none");
  });

  it("denies the tool call with the fix when Node is missing", () => {
    const r = launch(["hook", "--harness", "claude-code"], {}, pre);
    expect(r.code).toBe(0);
    const out = JSON.parse(r.stdout);
    expect(out.hookSpecificOutput.permissionDecision).toBe("deny");
    expect(out.hookSpecificOutput.permissionDecisionReason).toContain(
      "Tempa is not running: it needs Node.js 20 or newer and none was found.",
    );
    expect(out.hookSpecificOutput.permissionDecisionReason).toContain("claude plugin install tempa@devleaps");
  });

  it("names the old Node it found", () => {
    const bin = tempDir();
    fakeBin(bin, "node", "#!/bin/sh\necho v18.19.0\n");
    const r = launch(["hook", "--harness", "claude-code"], { PATH: `${bin}:${minimalPath}` }, pre);
    expect(JSON.parse(r.stdout).hookSpecificOutput.permissionDecisionReason).toContain(
      "node on PATH is v18.19.0",
    );
  });

  it("explains a missing CLI at session start and blocks prompts", () => {
    const env = { TEMPA_NODE: process.execPath };
    const start = launch(
      ["hook"],
      env,
      JSON.stringify({ hook_event_name: "SessionStart", session_id: "s", cwd: "/" }),
    );
    const out = JSON.parse(start.stdout);
    expect(out.systemMessage).toContain("the tempa CLI was not found");
    expect(out.hookSpecificOutput.hookEventName).toBe("SessionStart");
    const prompt = launch(
      ["hook"],
      env,
      JSON.stringify({ hook_event_name: "UserPromptSubmit", session_id: "s", cwd: "/" }),
    );
    expect(JSON.parse(prompt.stdout)).toMatchObject({ decision: "block" });
    const stop = launch(
      ["hook"],
      env,
      JSON.stringify({ hook_event_name: "Stop", session_id: "s", cwd: "/" }),
    );
    expect(stop.stdout).toBe("");
    expect(stop.code).toBe(0);
  });

  it("fails closed with exit 2 for Copilot when Node is missing, since it does not read Claude Code's format", () => {
    const payload = JSON.stringify({
      sessionId: "s",
      cwd: "/",
      toolName: "bash",
      toolArgs: '{"command":"ls"}',
    });
    const r = launch(["hook", "--harness", "copilot"], {}, payload);
    expect(r.code).toBe(2);
    expect(r.stdout).toBe("");
    expect(r.stderr).toContain("Tempa is not running: it needs Node.js 20 or newer and none was found.");
    expect(r.stderr).toContain("copilot plugin install tempa@devleaps");
    expect(r.stderr).toContain("blocking (fail closed)");
  });

  it("fails closed with exit 2 for any other harness when the CLI is missing, reading all of stdin", () => {
    const big = JSON.stringify({
      hook_event_name: "PreToolUse",
      tool_input: { content: "x".repeat(1 << 20) },
    });
    for (const args of [
      ["hook", "--harness", "copilot"],
      ["hook", "--harness=codex"],
    ]) {
      const r = spawnSync("/bin/sh", [launcher, ...args], {
        input: big,
        encoding: "utf8",
        env: {
          PATH: minimalPath,
          HOME: tempDir(),
          TEMPA_NODE: process.execPath,
          TEMPA_LAUNCH_PATH_ONLY: "1",
        },
      });
      expect(r.error).toBeUndefined();
      expect(r.status).toBe(2);
      expect(r.stdout).toBe("");
      expect(r.stderr).toContain("the tempa CLI was not found");
      if (args.includes("--harness=codex"))
        expect(r.stderr).toContain(
          "codex plugin marketplace add Devleaps/tempa-codex, then Tempa from /plugins",
        );
    }
  });

  it("still answers Claude Code in its own format when it names its harness", () => {
    const r = launch(["hook", "--harness", "claude-code"], { TEMPA_NODE: process.execPath }, pre);
    expect(r.code).toBe(0);
    expect(JSON.parse(r.stdout).hookSpecificOutput.permissionDecision).toBe("deny");
  });

  it("exits 127 with the fix outside hooks", () => {
    const r = launch(["mcp"], {});
    expect(r.code).toBe(127);
    expect(r.stderr).toContain("tempa-launch: it needs Node.js 20 or newer");
  });
});

/** A released plugin: the launcher with a CLI bundled next to it, as the release workflow builds it. */
function releasedPlugin(cli = "console.log('bundled ' + JSON.stringify(process.argv.slice(2)))\n"): string {
  const bin = join(tempDir(), "bin");
  mkdirSync(bin, { recursive: true });
  const script = join(bin, "tempa-launch");
  copyFileSync(launcher, script);
  chmodSync(script, 0o755);
  writeFileSync(join(bin, "tempa.mjs"), cli);
  return script;
}

describe.skipIf(!posix)("tempa-launch with the bundled CLI", () => {
  it("prefers the bundled CLI over the paths tempa remembered, and TEMPA_CLI over both", () => {
    const script = releasedPlugin();
    const tempaHome = join(tempDir(), ".tempa");
    const other = fakeBin(tempDir(), "tempa.js", "console.log('remembered')\n");
    mkdirSync(tempaHome, { recursive: true });
    writeFileSync(join(tempaHome, "cli-path"), `${other}\n`);
    const env = { TEMPA_NODE: process.execPath, TEMPA_HOME: tempaHome };
    expect(launch(["status"], env, "", script).stdout.trim()).toBe('bundled ["status"]');
    const forced = fakeBin(tempDir(), "tempa.js", "console.log('forced')\n");
    expect(launch(["status"], { ...env, TEMPA_CLI: forced }, "", script).stdout.trim()).toBe("forced");
  });

  it("records its own path in launcher-path, writing only when it changed", () => {
    const script = releasedPlugin();
    const tempaHome = join(tempDir(), "new", ".tempa");
    const env = { TEMPA_NODE: process.execPath, TEMPA_HOME: tempaHome };
    const file = join(tempaHome, "launcher-path");
    launch(["--version"], env, "", script);
    expect(readFileSync(file, "utf8")).toBe(`${script}\n`);
    expect(statSync(tempaHome).mode & 0o777).toBe(0o700);
    const old = new Date("2026-01-01T00:00:00Z");
    utimesSync(file, old, old);
    launch(["hook"], env, pre, script);
    expect(statSync(file).mtime.getTime()).toBe(old.getTime());
    writeFileSync(file, "/an/old/plugin/version/bin/tempa-launch\n");
    launch(["--version"], env, "", script);
    expect(readFileSync(file, "utf8")).toBe(`${script}\n`);
  });

  it("does not record itself when another CLI runs", () => {
    const tempaHome = join(tempDir(), ".tempa");
    const cli = fakeBin(tempDir(), "tempa.js", "console.log('ran')\n");
    launch(["--version"], { TEMPA_NODE: process.execPath, TEMPA_CLI: cli, TEMPA_HOME: tempaHome });
    expect(existsSync(join(tempaHome, "launcher-path"))).toBe(false);
  });

  it("never takes the install-cli wrapper for the CLI", () => {
    const bin = tempDir();
    copyFileSync(join(core, "scripts/tempa"), join(bin, "tempa"));
    chmodSync(join(bin, "tempa"), 0o755);
    const r = launch(
      ["hook"],
      { TEMPA_NODE: process.execPath, PATH: `${bin}:${minimalPath}` },
      JSON.stringify({ hook_event_name: "SessionStart", session_id: "s", cwd: "/" }),
    );
    expect(JSON.parse(r.stdout).systemMessage).toContain("the tempa CLI was not found");
  });
});

/** This machine's binary name, as the launcher derives it from uname (TEMPA-112). */
const hostBinary = `tempa-${hostTarget(process.platform, process.arch)}`;

/** A plugin with a standalone binary for this machine next to the launcher (and the bundled CLI). */
function pluginWithBinary(binary: string): string {
  const script = releasedPlugin();
  fakeBin(dirname(script), hostBinary, binary);
  return script;
}

// The shell launcher's binary lookup; tempa-launch.ps1 has its own (launcher-windows.test.ts).
describe.skipIf(!posix)("tempa-launch with a standalone binary (TEMPA-112)", () => {
  const echo = '#!/bin/sh\necho "binary $*"\n';

  it("runs the binary for this machine without any Node", () => {
    const r = launch(["status", "--offline"], {}, "", pluginWithBinary(echo));
    expect(r).toMatchObject({ code: 0, stdout: "binary status --offline\n", stderr: "" });
  });

  it("prefers the binary over Node and the bundled CLI, and records itself", () => {
    const script = pluginWithBinary(echo);
    const tempaHome = join(tempDir(), ".tempa");
    const r = launch(["--version"], { TEMPA_NODE: process.execPath, TEMPA_HOME: tempaHome }, "", script);
    expect(r.stdout).toBe("binary --version\n");
    expect(readFileSync(join(tempaHome, "launcher-path"), "utf8")).toBe(`${script}\n`);
  });

  it("gives a hook its stdin and fails closed when the binary fails", () => {
    const passthrough = pluginWithBinary("#!/bin/sh\ncat\n");
    expect(launch(["hook"], {}, pre, passthrough).stdout).toBe(pre);
    const crash = launch(["hook"], {}, pre, pluginWithBinary("#!/bin/sh\ncat >/dev/null\nexit 1\n"));
    expect(crash.code).toBe(2);
    expect(crash.stderr).toContain("blocking (fail closed)");
  });

  it("falls back to Node when the binary cannot be executed, and the hook still gets its stdin", () => {
    // A binary for another machine fails to execute; so does one whose interpreter is missing (exit 127).
    const broken = pluginWithBinary("#!/nonexistent/interpreter\n");
    writeFileSync(join(dirname(broken), "tempa.mjs"), "process.stdin.pipe(process.stdout)\n");
    const r = launch(["hook"], { TEMPA_NODE: process.execPath }, pre, broken);
    expect(r.code).toBe(0);
    expect(r.stdout).toBe(pre);
    expect(r.stderr).toContain("cannot run on this machine");
  });

  it("fails closed with the fix when neither the binary nor Node can run", () => {
    const r = launch(["hook", "--harness", "claude-code"], {}, pre, pluginWithBinary("#!/nonexistent/x\n"));
    expect(JSON.parse(r.stdout).hookSpecificOutput.permissionDecision).toBe("deny");
  });

  it("takes TEMPA_BINARY over the plugin's, and TEMPA_CLI over any binary", () => {
    const script = pluginWithBinary(echo);
    const other = fakeBin(tempDir(), "tempa", '#!/bin/sh\necho "other $*"\n');
    expect(launch(["status"], { TEMPA_BINARY: other }, "", script).stdout).toBe("other status\n");
    const cli = fakeBin(tempDir(), "tempa.js", "console.log('cli')\n");
    const env = { TEMPA_CLI: cli, TEMPA_NODE: process.execPath };
    expect(launch(["status"], env, "", script).stdout.trim()).toBe("cli");
  });

  it("ignores a binary for another machine and one that is not executable", () => {
    const script = releasedPlugin();
    const other = hostBinary.endsWith("arm64") ? "tempa-linux-x64-not-this" : "tempa-darwin-arm64-not-this";
    fakeBin(dirname(script), other, echo);
    writeFileSync(join(dirname(script), hostBinary), echo); // mode 644
    const r = launch(["status"], { TEMPA_NODE: process.execPath }, "", script);
    expect(r.stdout.trim()).toBe('bundled ["status"]');
  });
});

describe.skipIf(!posix)("the install-cli wrapper", () => {
  const wrapper = join(core, "scripts/tempa");

  it("runs the launcher in launcher-path with the arguments", () => {
    const script = releasedPlugin();
    const tempaHome = join(tempDir(), ".tempa");
    mkdirSync(tempaHome, { recursive: true });
    writeFileSync(join(tempaHome, "launcher-path"), `${script}\n`);
    const env = { TEMPA_NODE: process.execPath, TEMPA_HOME: tempaHome };
    const r = launch(["sync", "--offline"], env, "", wrapper);
    expect(r.code).toBe(0);
    expect(r.stdout.trim()).toBe('bundled ["sync","--offline"]');
  });

  it("explains itself when the plugin never ran", () => {
    const r = launch(["status"], {}, "", wrapper);
    expect(r.code).toBe(127);
    expect(r.stderr).toContain("/tempa:install-cli");
  });
});
