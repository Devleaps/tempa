import { spawnSync } from "node:child_process";
import {
  chmodSync,
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import type { HarnessDescriptor } from "../src/harness/adapter.js";
import { ANTIGRAVITY, CLAUDE_CODE, CODEX, COPILOT, GEMINI_CLI } from "../src/harness/matrices.js";
import { HARNESSES } from "../src/harness/registry.js";
import {
  MARKETPLACE,
  PLUGIN_SPECS,
  PRIVATE_REFERENCE,
  PUBLIC_DOCS_URL,
  publicText,
  assemblePlugin,
  assembleRepo,
  buildPlugins,
  checkPlugin,
  checkRepo,
  gitBlobHash,
  listing,
  loadSchemas,
  pluginRepos,
  releases,
  writePlugin,
} from "../plugins/build.js";
import { ANTIGRAVITY_EVENTS } from "../src/harness/antigravity.js";
import { GEMINI_EVENTS } from "../src/harness/gemini.js";
import type { PluginFiles } from "../plugins/build.js";
import { validateJson } from "../plugins/json-schema.js";
import { expectMode, tempDir } from "./helpers.js";

/** The real bundled CLI, when `pnpm build` ran (CI builds it before the tests). */
const DIST_CLI = fileURLToPath(new URL("../dist/tempa.js", import.meta.url));

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
/** Devleaps' release workflows; the public tree leaves them out (scripts/public-exclude.txt, TEMPA-327). */
const releaseWorkflows = existsSync(join(repoRoot, ".github/workflows/publish-plugin-repos.yml"));
const version = (
  JSON.parse(readFileSync(join(repoRoot, "client/package.json"), "utf8")) as { version: string }
).version;
const schemas = loadSchemas(repoRoot);
const DESCRIPTORS = {
  "claude-code": CLAUDE_CODE,
  codex: CODEX,
  copilot: COPILOT,
  "gemini-cli": GEMINI_CLI,
  antigravity: ANTIGRAVITY,
};
const json = (files: PluginFiles, path: string) =>
  JSON.parse(files.get(path)?.content.toString("utf8") ?? "null");
const text = (files: PluginFiles, path: string) => files.get(path)?.content.toString("utf8") ?? "";
/** A bundled CLI with the notices client/build.mjs writes next to it. */
const fakeCli = (): string => {
  const dir = tempDir();
  writeFileSync(join(dir, "tempa.js"), "#!/usr/bin/env node\nconsole.log('cli')\n");
  writeFileSync(join(dir, "THIRD_PARTY_NOTICES.md"), "# Third-party notices\n");
  return join(dir, "tempa.js");
};

describe("the claude-code plugin", () => {
  it("is byte for byte the plugin that plugins/claude-code held before TEMPA-140 (golden)", () => {
    const golden = readFileSync(join(repoRoot, "client/test/golden/claude-code-plugin.txt"), "utf8")
      .split("\n")
      .filter((line) => line && !line.startsWith("#"));
    const files = assemblePlugin(PLUGIN_SPECS["claude-code"], { repoRoot, version });
    expect(listing(files)).toEqual(golden);
  });

  it("adds the bundled CLI as an executable bin/tempa.mjs, as the release did", () => {
    const cli = fakeCli();
    const files = assemblePlugin(PLUGIN_SPECS["claude-code"], { repoRoot, version, cli });
    expect(files.get("bin/tempa.mjs")).toEqual({ content: readFileSync(cli), mode: 0o755 });
  });

  it("ships the CLI's third-party notices at the plugin root, and refuses a CLI without them (TEMPA-110)", () => {
    const cli = fakeCli();
    for (const spec of Object.values(PLUGIN_SPECS)) {
      const files = assemblePlugin(spec, { repoRoot, version, cli });
      expect(files.get("THIRD_PARTY_NOTICES.md"), spec.harness).toEqual({
        content: readFileSync(join(dirname(cli), "THIRD_PARTY_NOTICES.md")),
        mode: 0o644,
      });
    }
    const bare = join(tempDir(), "tempa.js");
    writeFileSync(bare, "#!/usr/bin/env node\n");
    expect(() => assemblePlugin(PLUGIN_SPECS["claude-code"], { repoRoot, version, cli: bare })).toThrow(
      /THIRD_PARTY_NOTICES\.md does not exist: build the CLI with client\/build\.mjs/,
    );
  });

  it("is released to plugin-release, the other harnesses' plugins to their own branches", () => {
    expect(releases()).toEqual([
      "claude-code plugin-release",
      "codex plugin-release-codex",
      "copilot plugin-release-copilot",
      "gemini-cli plugin-release-gemini-cli",
      "antigravity plugin-release-antigravity",
    ]);
  });
});

describe("release branches and marketplaces", () => {
  const marketplace = (path: string) =>
    JSON.parse(readFileSync(join(repoRoot, path), "utf8")) as {
      name: string;
      plugins: { name: string; source: { ref?: string } }[];
    };

  it("gives every harness its own release branch", () => {
    const branches = Object.values(PLUGIN_SPECS).map((s) => s.releaseBranch);
    expect(new Set(branches).size).toBe(branches.length);
    expect(PLUGIN_SPECS.copilot.releaseBranch).toBe("plugin-release-copilot");
  });

  it("installs Claude Code's and Copilot's tempa from their own repositories (TEMPA-171)", () => {
    const claude = marketplace(".claude-plugin/marketplace.json");
    const copilot = marketplace(".github/plugin/marketplace.json");
    expect(claude.plugins.find((p) => p.name === "tempa")?.source).toEqual({
      source: "github",
      repo: PLUGIN_SPECS["claude-code"].repo?.name,
      ref: "main",
    });
    expect(copilot.plugins.find((p) => p.name === "tempa")?.source).toEqual({
      source: "github",
      repo: PLUGIN_SPECS.copilot.repo?.name,
      ref: "main",
    });
    // The same name in both harnesses, so `enabledPlugins: {"tempa@devleaps": true}` means the right plugin
    // in each: Copilot reads .github/plugin/marketplace.json before .claude-plugin/marketplace.json.
    expect(copilot.name).toBe(claude.name);
  });

  it("installs Codex's tempa from its own repository, under the same marketplace name (TEMPA-141)", () => {
    const codex = JSON.parse(readFileSync(join(repoRoot, ".agents/plugins/marketplace.json"), "utf8")) as {
      name: string;
      plugins: { name: string; source: { source: string; url: string; ref?: string } }[];
    };
    const tempa = codex.plugins.find((p) => p.name === "tempa");
    expect(tempa?.source).toEqual({
      source: "url",
      url: `https://github.com/${PLUGIN_SPECS.codex.repo?.name}.git`,
      ref: "main",
    });
    expect(codex.name).toBe(marketplace(".claude-plugin/marketplace.json").name);
    const schema = schemas.get("codex-marketplace.schema.json");
    if (!schema) throw new Error("no codex-marketplace schema");
    expect(validateJson(codex, schema, (ref) => schemas.get(ref))).toEqual([]);
    expect(validateJson({ name: "x", plugins: [{ name: "tempa", source: "./p" }] }, schema)).toEqual([
      "/plugins/0: policy is required",
      "/plugins/0: category is required",
    ]);
  });

  it("checks Copilot's marketplace against its schema", () => {
    const schema = schemas.get("copilot-marketplace.schema.json");
    if (!schema) throw new Error("no copilot-marketplace schema");
    expect(validateJson(marketplace(".github/plugin/marketplace.json"), schema)).toEqual([]);
    expect(validateJson({ name: "x", owner: {}, plugins: [{ name: "tempa" }] }, schema)).toEqual([
      "/owner: name is required",
      "/plugins/0: source is required",
    ]);
  });
});

describe("the copilot plugin", () => {
  const files = assemblePlugin(PLUGIN_SPECS.copilot, { repoRoot, version });
  const hooks = json(files, "com.github.copilot/hooks/hooks.json") as {
    hooks: Record<
      string,
      { type: string; bash: string; powershell: string; command: string; timeoutSec: number }[]
    >;
  };

  it("runs the Windows launcher from the CLI on Windows (powershell), keeping its exit code (TEMPA-115)", () => {
    for (const [event, [handler]] of Object.entries(hooks.hooks)) {
      expect(handler?.powershell).toMatch(/^& "\$\(if \(\$env:PLUGIN_ROOT\) \{ \$env:PLUGIN_ROOT \} elseif/);
      expect(handler?.powershell).toContain("'installed-plugins\\devleaps\\tempa'");
      // -Command would turn exit 2 (block) into 1: the line hands the launcher's own code back.
      expect(handler?.powershell).toMatch(
        new RegExp(
          `\\\\bin\\\\tempa-launch\\.cmd" hook --harness copilot --event ${event}; exit \\$LASTEXITCODE$`,
        ),
      );
    }
  });

  it("hooks the events the adapter handles, with a preToolUse budget well inside Copilot's 30 s", () => {
    expect(Object.keys(hooks.hooks)).toEqual([
      "sessionStart",
      "userPromptSubmitted",
      "preToolUse",
      "postToolUse",
      "agentStop",
      "sessionEnd",
    ]);
    expect(hooks.hooks.preToolUse?.[0]?.timeoutSec).toBe(10);
    for (const [handler] of Object.values(hooks.hooks)) {
      expect(handler?.type).toBe("command");
      expect(handler?.timeoutSec).toBeLessThanOrEqual(15);
    }
  });

  it("runs the launcher from PLUGIN_ROOT in VS Code (command) and the CLI (bash, with the install path)", () => {
    for (const [event, [handler]] of Object.entries(hooks.hooks)) {
      // camelCase payloads do not name their event, so each hook passes it (TEMPA-160).
      const args = `hook --harness copilot --event ${event}`;
      expect(handler?.command).toBe(`"\${PLUGIN_ROOT}/bin/tempa-launch" ${args}`);
      expect(handler?.bash).toBe(
        '"${PLUGIN_ROOT:-${COPILOT_PLUGIN_ROOT:-${COPILOT_HOME:-$HOME/.copilot}/installed-plugins/devleaps/tempa}}' +
          `/bin/tempa-launch" ${args}`,
      );
    }
  });

  // A POSIX shell script: Windows has its own (TEMPA-115).
  it.skipIf(process.platform === "win32")(
    "finds the launcher through PLUGIN_ROOT, COPILOT_PLUGIN_ROOT, COPILOT_HOME or the default install path",
    () => {
      const bash = hooks.hooks.preToolUse?.[0]?.bash ?? "";
      const plugin = (root: string) => {
        mkdirSync(join(root, "bin"), { recursive: true });
        writeFileSync(join(root, "bin/tempa-launch"), `#!/bin/sh\necho "${root} $*"\n`);
        chmodSync(join(root, "bin/tempa-launch"), 0o755);
        return root;
      };
      const run = (env: Record<string, string>) =>
        spawnSync("/bin/sh", ["-c", bash], { encoding: "utf8", env: { PATH: "/usr/bin:/bin", ...env } })
          .stdout;
      const args = "hook --harness copilot --event preToolUse";
      const home = tempDir();
      const installed = plugin(join(home, ".copilot/installed-plugins/devleaps/tempa"));
      expect(run({ HOME: home })).toBe(`${installed} ${args}\n`);
      const copilotHome = tempDir();
      const moved = plugin(join(copilotHome, "installed-plugins/devleaps/tempa"));
      expect(run({ HOME: home, COPILOT_HOME: copilotHome })).toBe(`${moved} ${args}\n`);
      const alias = plugin(tempDir());
      expect(run({ HOME: home, COPILOT_PLUGIN_ROOT: alias })).toBe(`${alias} ${args}\n`);
      const root = plugin(tempDir());
      expect(run({ HOME: home, PLUGIN_ROOT: root, COPILOT_PLUGIN_ROOT: alias })).toBe(`${root} ${args}\n`);
    },
  );

  it("declares tempa mcp --harness copilot in its own mcp.json and ships no commands or agents", () => {
    // The Copilot CLI starts the server in the plugin's folder: the session's directory comes as TEMPA_PROJECT_DIR
    // (TEMPA-167).
    expect(json(files, "mcp.json").mcpServers).toEqual({
      tempa: {
        type: "stdio",
        command: "./bin/tempa-launch",
        args: ["mcp", "--harness", "copilot"],
        env: { TEMPA_PROJECT_DIR: "${PWD}" },
      },
    });
    expect([...files.keys()].filter((f) => /^com\.github\.copilot\/(commands|agents)\//.test(f))).toEqual([]);
    expect(files.has(".claude-plugin/plugin.json")).toBe(false);
  });
});

describe("the codex plugin (TEMPA-141)", () => {
  const files = assemblePlugin(PLUGIN_SPECS.codex, { repoRoot, version });
  const hooks = json(files, "hooks/hooks.json") as {
    hooks: Record<
      string,
      { hooks: { type: string; command: string; commandWindows: string; timeout: number }[] }[]
    >;
  };
  const manifest = json(files, ".codex-plugin/plugin.json") as {
    hooks: string;
    skills: string;
    extensions: { "com.openai": Record<string, unknown> };
  };

  it("hooks the events the adapter handles, with PreToolUse well above the 2 s decide budget", () => {
    expect(Object.keys(hooks.hooks)).toEqual([
      "SessionStart",
      "UserPromptSubmit",
      "PreToolUse",
      "PostToolUse",
      "Stop",
      "SessionEnd",
    ]);
    expect(hooks.hooks.PreToolUse?.[0]?.hooks[0]?.timeout).toBe(10);
    // Codex allows SessionEnd at most 3 s.
    expect(hooks.hooks.SessionEnd?.[0]?.hooks[0]?.timeout).toBeLessThanOrEqual(3);
    for (const [group] of Object.values(hooks.hooks)) {
      expect(group?.hooks[0]?.command).toBe('"$PLUGIN_ROOT/bin/tempa-launch" hook --harness codex');
      // Windows (TEMPA-115): the .cmd launcher, its exit code (2 blocks) kept.
      expect(group?.hooks[0]?.commandWindows).toBe(
        '& "$env:PLUGIN_ROOT\\bin\\tempa-launch.cmd" hook --harness codex; exit $LASTEXITCODE',
      );
    }
  });

  it("points Codex at its hooks and an onboarding skill that logs in through the launcher", () => {
    expect(manifest).toMatchObject({ hooks: "./hooks/hooks.json", skills: "./skills/" });
    expect(manifest.extensions["com.openai"]).toEqual({ onboardingSkill: "./skills/login/SKILL.md" });
    expect(text(files, "skills/login/SKILL.md")).toContain('bin/tempa-launch" login');
  });

  // TEMPA-149: Codex 0.157 reads a root plugin.json with an Agent Plugins $schema first, and runs no hooks of
  // such a plugin; with .codex-plugin/plugin.json alone it lists and runs them.
  it("ships Codex's own manifest and no Agent Plugins plugin.json, which would switch its hooks off", () => {
    expect(files.has("plugin.json")).toBe(false);
    expect(manifest).not.toHaveProperty("$schema");
    const f = new Map(files);
    f.set("plugin.json", { content: Buffer.from('{"$schema":"x","name":"tempa"}'), mode: 0o644 });
    expect(checkPlugin(PLUGIN_SPECS.codex, f, { descriptor: CODEX, version, schemas })).toContainEqual(
      expect.stringMatching(
        /^plugin\.json: must not be in the plugin \(Codex reads a root plugin\.json first/,
      ),
    );
  });

  it("ships no commands and no agents (commands become skills, TEMPA-144)", () => {
    expect([...files.keys()].filter((f) => /^(commands|agents)\//.test(f))).toEqual([]);
    expect(files.has(".claude-plugin/plugin.json")).toBe(false);
  });
});

describe("the gemini-cli extension (TEMPA-151)", () => {
  const files = assemblePlugin(PLUGIN_SPECS["gemini-cli"], { repoRoot, version });
  const hooks = json(files, "hooks/hooks.json") as {
    hooks: Record<string, { matcher?: string; hooks: { command: string; timeout: number }[] }[]>;
  };
  const LINE = 'node "${extensionPath}${/}bin${/}tempa-launch.mjs" hook --harness gemini-cli';

  it("hooks every event the adapter handles, BeforeTool well above the 2 s decide budget", () => {
    expect(Object.keys(hooks.hooks).sort()).toEqual(Object.keys(GEMINI_EVENTS).sort());
    expect(hooks.hooks.BeforeTool?.[0]?.hooks[0]?.timeout).toBe(10_000);
    expect(hooks.hooks.BeforeTool?.[0]?.matcher).toBe("*");
  });

  it("runs one command line that both bash and PowerShell run: node with the launcher, ${/} as separator", () => {
    for (const [group] of Object.values(hooks.hooks)) expect(group?.hooks[0]?.command).toBe(LINE);
    expect(files.get("bin/tempa-launch.mjs")).toBeDefined();
  });

  it("carries a login skill and no commands or agents of its own", () => {
    expect(text(files, "skills/tempa-login/SKILL.md")).toContain("tempa-launch.mjs login");
    expect([...files.keys()].filter((f) => /^(commands|agents)\//.test(f))).toEqual([]);
  });

  // The Node launcher hands over to the POSIX launcher; Windows' is tested in launcher-windows.test.ts.
  it.skipIf(process.platform === "win32")(
    "hands the hook's stdin, arguments and exit code to tempa-launch, and fails closed without it",
    () => {
      const dir = tempDir();
      writePlugin(dir, files);
      writeFileSync(join(dir, "bin/tempa-launch"), '#!/bin/sh\necho "args: $*"\ncat\nexit 2\n');
      const line = LINE.replaceAll("${extensionPath}", dir).replaceAll("${/}", "/");
      const run = () =>
        spawnSync("/bin/sh", ["-c", line], { encoding: "utf8", input: '{"hook_event_name":"BeforeTool"}' });
      const blocked = run();
      expect(blocked.status).toBe(2);
      expect(blocked.stdout).toBe('args: hook --harness gemini-cli\n{"hook_event_name":"BeforeTool"}');
      writeFileSync(join(dir, "bin/tempa-launch"), "#!/bin/sh\nexit 1\n");
      expect(run().status).toBe(2);
      rmSync(join(dir, "bin/tempa-launch"));
      // dash exits 2 itself ("cannot open"), bash 127, which the launcher turns into 2: a deny with a reason either way.
      const missing = run();
      expect(missing.status).toBe(2);
      expect(missing.stderr).toMatch(/tempa-launch/);
    },
  );
});

describe("the antigravity plugin (TEMPA-177)", () => {
  const files = assemblePlugin(PLUGIN_SPECS.antigravity, { repoRoot, version });
  type Handler = { type: string; command: string; timeout: number };
  const hooks = json(files, "hooks.json") as Record<
    string,
    Record<string, (Handler | { matcher: string; hooks: Handler[] })[]>
  >;
  const EVENTS = ["SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "PostInvocation", "Stop"];
  const handlers = (event: string): Handler[] =>
    (hooks.tempa?.[event] ?? []).flatMap((h) => ("hooks" in h ? h.hooks : [h]));
  const line = (event: string) => `node ./bin/tempa-launch.mjs hook --harness antigravity --event ${event}`;

  it("builds Antigravity's plugin.json from the core, with only keys Antigravity's schema knows", () => {
    const manifest = json(files, "plugin.json");
    expect(manifest).toMatchObject({
      $schema: "https://antigravity.google/schemas/v1/plugin.json",
      name: "tempa",
      version,
      displayName: "Tempa",
    });
    const schema = schemas.get("antigravity-plugin.schema.json");
    if (!schema) throw new Error("no antigravity-plugin schema");
    expect(validateJson(manifest, schema)).toEqual([]);
    // A recognized key of the wrong type stops the plugin loading; an unknown one is reported.
    expect(validateJson({ name: "tempa", keywords: "x", interface: {} }, schema)).toEqual([
      "/keywords: must be array",
      "/interface: is not allowed",
    ]);
  });

  it("hooks every event in one group, from a root hooks.json, PreToolUse well above the 2 s decide budget", () => {
    expect(Object.keys(hooks)).toEqual(["tempa"]);
    expect(Object.keys(hooks.tempa ?? {})).toEqual(EVENTS);
    expect(hooks.tempa?.PreToolUse).toEqual([
      { matcher: "*", hooks: [expect.objectContaining({ timeout: 10 })] },
    ]);
    expect(hooks.tempa?.PostToolUse?.[0]).toMatchObject({ matcher: "*" });
    expect(files.has("hooks/hooks.json")).toBe(false);
  });

  it("runs one command line per event, relative to the plugin root, with no shell syntax and no quotes", () => {
    for (const event of EVENTS) {
      const [handler, ...more] = handlers(event);
      expect(more).toEqual([]);
      expect(handler).toMatchObject({ type: "command", command: line(event) });
      expect(handler?.command).not.toMatch(/["'$;&|<>`\\]/);
      // Seconds, not milliseconds.
      expect(handler?.timeout).toBeLessThanOrEqual(15);
    }
  });

  it("declares tempa mcp --harness antigravity through the Node launcher, and ships no commands or agents", () => {
    expect(json(files, "mcp_config.json")).toEqual({
      mcpServers: {
        tempa: {
          command: "node",
          args: ["${PLUGIN_ROOT}/bin/tempa-launch.mjs", "mcp", "--harness", "antigravity"],
        },
      },
    });
    expect(text(files, "skills/tempa-login/SKILL.md")).toMatch(/^---\nname: tempa-login\n/);
    expect(text(files, "skills/tempa-login/SKILL.md")).toContain(
      "node ~/.gemini/config/plugins/tempa/bin/tempa-launch.mjs login",
    );
    expect([...files.keys()].filter((f) => /^(commands|agents|hooks)\//.test(f))).toEqual([]);
    expect(
      files
        .get("bin/tempa-launch.mjs")
        ?.content.equals(readFileSync(join(repoRoot, "plugins/core/bin/tempa-launch.mjs"))),
    ).toBe(true);
  });

  it("is released once the harness is supported (TEMPA-178): before, its hooks would block every tool call", () => {
    expect(PLUGIN_SPECS.antigravity.releaseBranch).toBe("plugin-release-antigravity");
    expect(PLUGIN_SPECS.antigravity.released).toBe(HARNESSES.antigravity.descriptor.support === "supported");
    expect(PLUGIN_SPECS.antigravity.released).toBe(true);
  });

  it("hooks exactly the events the adapter handles", () => {
    expect([...EVENTS].sort()).toEqual(Object.keys(ANTIGRAVITY_EVENTS).sort());
  });

  // The Node launcher hands over to the POSIX launcher; Windows' is tested in launcher-windows.test.ts.
  describe.skipIf(process.platform === "win32")("its hook line, run as Antigravity runs it", () => {
    const pre = JSON.stringify({ conversationId: "c-1", toolCall: { name: "run_command", args: {} } });
    const install = () => {
      const dir = tempDir();
      writePlugin(dir, files);
      return dir;
    };
    const home = tempDir();
    // node on the PATH, and nothing else that could be a tempa CLI.
    const nodeDir = tempDir();
    symlinkSync(process.execPath, join(nodeDir, "node"));
    // `sh -c` from the plugin root (the CLI), or split on spaces and exec'd without a shell (the ACP server).
    const run = (dir: string, event: string, shell: boolean) => {
      const options = {
        cwd: dir,
        encoding: "utf8" as const,
        input: pre,
        env: {
          PATH: `${nodeDir}:/usr/bin:/bin`,
          HOME: home,
          TEMPA_HOME: join(home, ".tempa"),
          TEMPA_LAUNCH_PATH_ONLY: "1",
        },
      };
      const [command, ...args] = line(event).split(" ") as [string, ...string[]];
      return shell ? spawnSync("/bin/sh", ["-c", line(event)], options) : spawnSync(command, args, options);
    };

    it("hands stdin, the arguments and the answer to tempa-launch", () => {
      const dir = install();
      writeFileSync(
        join(dir, "bin/tempa-launch"),
        '#!/bin/sh\necho "{\\"args\\": \\"$*\\", \\"in\\": $(cat)}"\n',
      );
      for (const shell of [true, false]) {
        const r = run(dir, "PreToolUse", shell);
        expect(r.status).toBe(0);
        expect(JSON.parse(r.stdout)).toEqual({
          args: "hook --harness antigravity --event PreToolUse",
          in: JSON.parse(pre),
        });
      }
    });

    it("denies with exit 0 and the fix when Tempa cannot start, in sh and without a shell", () => {
      const dir = install();
      for (const shell of [true, false]) {
        const r = run(dir, "PreToolUse", shell);
        expect(r.status).toBe(0);
        const answer = JSON.parse(r.stdout) as { decision: string; reason: string };
        expect(answer.decision).toBe("deny");
        expect(answer.reason).toMatch(/^Tempa is not running: the tempa CLI was not found\./);
        expect(answer.reason).toContain("agy plugin install https://github.com/Devleaps/tempa-antigravity");
        expect(r.stderr).toContain("fail closed");
      }
    });

    it("stops the turn at PreInvocation, warns at SessionStart, and answers {} after the fact", () => {
      const dir = install();
      const answer = (event: string) => JSON.parse(run(dir, event, false).stdout) as Record<string, unknown>;
      expect(answer("PreInvocation")).toEqual({
        injectSteps: [{ errorMessage: { userMessage: expect.stringMatching(/^Tempa is not running/) } }],
        terminationBehavior: "terminate",
      });
      expect(answer("SessionStart")).toEqual({
        injectSteps: [
          { systemMessage: { systemMessage: expect.stringContaining("Tool calls and prompts are blocked") } },
        ],
      });
      for (const event of ["PostToolUse", "PostInvocation", "Stop"]) expect(answer(event)).toEqual({});
    });

    it("denies when tempa itself fails, with tempa's reason", () => {
      const dir = install();
      writeFileSync(
        join(dir, "bin/tempa-launch"),
        "#!/bin/sh\ncat >/dev/null\necho 'tempa: hook failed (boom); blocking (fail closed)' >&2\nexit 2\n",
      );
      const r = run(dir, "PreToolUse", true);
      expect(r.status).toBe(0);
      expect(JSON.parse(r.stdout)).toEqual({
        decision: "deny",
        reason: "Tempa: hook failed (boom); blocking (fail closed)",
      });
      rmSync(join(dir, "bin/tempa-launch"));
      const missing = JSON.parse(run(dir, "PreToolUse", false).stdout) as { decision: string };
      expect(missing.decision).toBe("deny");
    });
  });
});

describe("every harness's plugin", () => {
  it("has a plugin spec for each harness in the registry", () => {
    expect(Object.keys(PLUGIN_SPECS).sort()).toEqual(Object.keys(HARNESSES).sort());
  });

  it("builds, and every manifest passes its schema and the capability matrix", () => {
    const out = tempDir();
    const results = buildPlugins({ repoRoot, out, version });
    expect(results.map((r) => [r.harness, r.errors])).toEqual([
      ["claude-code", []],
      ["codex", []],
      ["copilot", []],
      ["gemini-cli", []],
      ["antigravity", []],
    ]);
    for (const r of results) {
      expectMode(join(out, r.harness, "bin/tempa-launch"), 0o755);
      for (const path of Object.keys(PLUGIN_SPECS[r.harness].schemas)) expect(r.files.has(path)).toBe(true);
    }
  });

  it("shares one launcher, one install-cli wrapper and one MCP server from the core", () => {
    const launcher = readFileSync(join(repoRoot, "plugins/core/bin/tempa-launch"));
    for (const spec of Object.values(PLUGIN_SPECS)) {
      const files = assemblePlugin(spec, { repoRoot, version });
      expect(files.get("bin/tempa-launch")?.content.equals(launcher)).toBe(true);
      expect(files.has("scripts/tempa")).toBe(true);
    }
    // Codex's MCP server is in ~/.codex/config.toml, written by the CLI (TEMPA-146).
    expect(assemblePlugin(PLUGIN_SPECS.codex, { repoRoot, version }).has("mcp.json")).toBe(false);
  });

  it("refuses an MCP declaration in a plugin whose CLI writes the server into the harness's config", () => {
    const f = assemblePlugin(PLUGIN_SPECS.codex, { repoRoot, version });
    f.set("mcp.json", {
      content: Buffer.from(JSON.stringify({ mcpServers: { tempa: { command: "./bin/tempa-launch" } } })),
      mode: 0o644,
    });
    expect(checkPlugin(PLUGIN_SPECS.codex, f, { descriptor: CODEX, version, schemas })).toContain(
      `mcp.json: the CLI writes Codex's MCP server (${PLUGIN_SPECS.codex.mcpFromCli})`,
    );
  });

  it("builds Copilot's Agent Plugins manifest and Codex's own from the core, with the CLI version", () => {
    const core = JSON.parse(readFileSync(join(repoRoot, "plugins/core/plugin.json"), "utf8"));
    const codex = json(
      assemblePlugin(PLUGIN_SPECS.codex, { repoRoot, version }),
      ".codex-plugin/plugin.json",
    );
    const copilot = json(assemblePlugin(PLUGIN_SPECS.copilot, { repoRoot, version }), "plugin.json");
    expect(Object.keys(codex).slice(0, 2)).toEqual(["name", "version"]);
    // With its own repository from plugin.overlay.json (TEMPA-116).
    expect(copilot).toEqual({ ...core, version, repository: "https://github.com/Devleaps/tempa-copilot" });
    const fields = { ...(core as Record<string, unknown>) };
    delete fields.$schema;
    expect(codex).toMatchObject({
      ...fields,
      version,
      hooks: "./hooks/hooks.json",
      repository: "https://github.com/Devleaps/tempa-codex",
    });
  });

  it("builds the Gemini CLI extension manifest from the core", () => {
    const files = assemblePlugin(PLUGIN_SPECS["gemini-cli"], { repoRoot, version });
    const manifest = json(files, "gemini-extension.json");
    expect(manifest).toMatchObject({ name: "tempa", version });
    // TEMPA-155: the proxy for Gemini's profile, through the Node launcher, in the session's workspace.
    expect(manifest.mcpServers).toEqual({
      tempa: {
        command: "node",
        args: ["${extensionPath}${/}bin${/}tempa-launch.mjs", "mcp", "--harness", "gemini-cli"],
        cwd: "${workspacePath}",
      },
    });
    expect(files.has("plugin.json")).toBe(false);
    expect(files.has("gemini-extension.overlay.json")).toBe(false);
  });

  it("calls tempa hook with the plugin's own harness from every hooks file", () => {
    const hooks = { codex: "hooks/hooks.json", copilot: "com.github.copilot/hooks/hooks.json" } as const;
    for (const [harness, path] of Object.entries(hooks)) {
      const files = assemblePlugin(PLUGIN_SPECS[harness as keyof typeof hooks], { repoRoot, version });
      expect(text(files, path)).toContain(`/bin/tempa-launch\\" hook --harness ${harness}`);
    }
  });
});

describe("checkPlugin", () => {
  const files = (harness: keyof typeof PLUGIN_SPECS) =>
    assemblePlugin(PLUGIN_SPECS[harness], { repoRoot, version });
  const check = (harness: keyof typeof PLUGIN_SPECS, f: PluginFiles, descriptor?: HarnessDescriptor) =>
    checkPlugin(PLUGIN_SPECS[harness], f, {
      descriptor: descriptor ?? DESCRIPTORS[harness],
      version,
      schemas,
    });
  const put = (f: PluginFiles, path: string, value: unknown) =>
    f.set(path, { content: Buffer.from(JSON.stringify(value)), mode: 0o644 });

  it("refuses hooks for a harness whose deny is none, and wants them where it is not", () => {
    const noDeny: HarnessDescriptor = {
      ...CODEX,
      capabilities: { ...CODEX.capabilities, deny: { level: "none", how: "no hooks" } },
    };
    expect(check("codex", files("codex"), noDeny)).toContain(
      "hooks/hooks.json: Codex's deny is none, so the plugin must not ship hooks",
    );
    const f = files("codex");
    f.delete("hooks/hooks.json");
    expect(check("codex", f)).toContain(
      "hooks/hooks.json: Codex supports deny, so the plugin must ship hooks",
    );
  });

  it("refuses commands for a harness that renders commands as skills", () => {
    const f = files("codex");
    f.set("commands/login.md", { content: Buffer.from("---\n---\n"), mode: 0o644 });
    expect(check("codex", f)).toContain(
      "commands/: Codex's commands is degraded (commands-as-skills), so the plugin must not ship commands",
    );
  });

  it("refuses an MCP declaration for a harness without the MCP proxy", () => {
    const noMcp: HarnessDescriptor = {
      ...COPILOT,
      capabilities: { ...COPILOT.capabilities, mcp_proxy: { level: "none", how: "-" } },
    };
    expect(check("copilot", files("copilot"), noMcp)).toContain(
      "mcp.json: GitHub Copilot's mcp_proxy is none, so the plugin must not ship mcp",
    );
  });

  it("reports a manifest that breaks its schema", () => {
    const f = files("copilot");
    put(f, "com.github.copilot/hooks/hooks.json", { version: 1, hooks: { PreToolUse: [] } });
    expect(check("copilot", f)).toContain(
      "com.github.copilot/hooks/hooks.json: /hooks/PreToolUse: property name must be one of sessionStart, sessionEnd, " +
        "userPromptSubmitted, userPromptTransformed, preToolUse, postToolUse, postToolUseFailure, agentStop, " +
        "subagentStart, subagentStop, errorOccurred, preCompact, permissionRequest, notification",
    );
  });

  it("reports a hook that names another harness, or none", () => {
    const f = files("codex");
    put(f, "hooks/hooks.json", {
      hooks: {
        PreToolUse: [{ hooks: [{ type: "command", command: "tempa-launch hook --harness claude-code" }] }],
      },
    });
    expect(check("codex", f)).toContain(
      "hooks/hooks.json: hooks must call tempa-launch with --harness codex, found claude-code",
    );
  });

  it("reports an MCP declaration that names another harness", () => {
    const f = files("copilot");
    put(f, "mcp.json", {
      mcpServers: {
        tempa: { type: "stdio", command: "./bin/tempa-launch", args: ["mcp", "--harness", "claude-code"] },
      },
    });
    expect(check("copilot", f)).toContain(
      "mcp.json: the tempa MCP server must run with --harness copilot, found claude-code",
    );
  });

  it("reports an MCP declaration inside a file (mcp_config.json, gemini-extension.json) that names another harness or none (TEMPA-181)", () => {
    const f = files("antigravity");
    const args = (harness?: string) => [
      "${PLUGIN_ROOT}/bin/tempa-launch.mjs",
      "mcp",
      ...(harness ? ["--harness", harness] : []),
    ];
    put(f, "mcp_config.json", { mcpServers: { tempa: { command: "node", args: args("gemini-cli") } } });
    expect(check("antigravity", f)).toContain(
      "mcp_config.json: the tempa MCP server must run with --harness antigravity, found gemini-cli",
    );
    put(f, "mcp_config.json", { mcpServers: { tempa: { command: "node", args: args() } } });
    expect(check("antigravity", f)).toContain(
      "mcp_config.json: the tempa MCP server must run with --harness antigravity, found none",
    );
    const g = files("gemini-cli");
    const manifest = json(g, "gemini-extension.json") as { mcpServers: { tempa: { args: string[] } } };
    manifest.mcpServers.tempa.args = manifest.mcpServers.tempa.args.map((a) =>
      a === "gemini-cli" ? "claude-code" : a,
    );
    put(g, "gemini-extension.json", manifest);
    expect(check("gemini-cli", g)).toContain(
      "gemini-extension.json: the tempa MCP server must run with --harness gemini-cli, found claude-code",
    );
  });

  it("checks Copilot's bash and command lines separately", () => {
    const f = files("copilot");
    put(f, "com.github.copilot/hooks/hooks.json", {
      version: 1,
      hooks: {
        preToolUse: [
          {
            type: "command",
            bash: "tempa-launch hook --harness copilot",
            command: "tempa-launch hook --harness claude-code",
          },
        ],
      },
    });
    expect(check("copilot", f)).toContain(
      "com.github.copilot/hooks/hooks.json: hooks must call tempa-launch with --harness copilot, found claude-code",
    );
  });

  it("reports a version or name that differs from the CLI's", () => {
    const f = files("claude-code");
    const manifest = json(f, ".claude-plugin/plugin.json");
    put(f, ".claude-plugin/plugin.json", { ...manifest, version: "0.0.1", name: "other" });
    expect(check("claude-code", f)).toEqual([
      `.claude-plugin/plugin.json: version is 0.0.1, the CLI is ${version}`,
      ".claude-plugin/plugin.json: name is other, not tempa",
    ]);
  });

  it("reports a ./ path in a manifest that the plugin does not contain", () => {
    const f = files("copilot");
    f.delete("bin/tempa-launch");
    expect(check("copilot", f)).toEqual(
      expect.arrayContaining(["mcp.json: ./bin/tempa-launch is not in the plugin"]),
    );
  });
});

describe("assemblePlugin", () => {
  it("refuses an overlay that shadows a core file", () => {
    const root = tempDir();
    cpSync(join(repoRoot, "plugins"), join(root, "plugins"), { recursive: true });
    mkdirSync(join(root, "plugins/overlays/codex/bin"), { recursive: true });
    writeFileSync(join(root, "plugins/overlays/codex/bin/tempa-launch"), "#!/bin/sh\n");
    expect(() => assemblePlugin(PLUGIN_SPECS.codex, { repoRoot: root, version })).toThrow(
      "plugins/overlays/codex/bin/tempa-launch shadows plugins/core/bin/tempa-launch",
    );
  });

  it("hashes like git", () => {
    expect(gitBlobHash(Buffer.from(""))).toBe("e69de29bb2d1d6434b8b29ae775ad8c2e48c5391");
  });
});

describe("CI", () => {
  it("builds every plugin as an artifact in a dry run of the release build, publishing nothing", () => {
    const ci = readFileSync(join(repoRoot, ".github/workflows/ci.yml"), "utf8");
    const job = ci.slice(ci.indexOf("\n  plugins:"), ci.indexOf("\n  client-node20:"));
    expect(job).toContain("node client/build-plugins.mjs --cli client/dist/tempa.js");
    expect(job).toContain('"${plugin}bin/tempa-launch" --version');
    expect(job).toContain("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2");
    expect(job).not.toMatch(/pnpm .*publish|git push|contents: write/);
  });
});

describe("build-plugins.mjs", () => {
  it("builds every harness into the output directory and fails on a broken overlay", () => {
    const out = tempDir();
    const script = join(repoRoot, "client/build-plugins.mjs");
    const ok = spawnSync(process.execPath, [script, "--out", out], { encoding: "utf8" });
    expect(ok.stderr).toBe("");
    expect(ok.status).toBe(0);
    expect(ok.stdout).toContain("claude-code: 10 files (released to plugin-release)");
    expect(ok.stdout).toMatch(/copilot: \d+ files \(released to plugin-release-copilot\)/);
    expect(ok.stdout).toMatch(/codex: \d+ files \(released to plugin-release-codex\)/);
    expect(ok.stdout).toContain("copilot: ");
    expect(statSync(join(out, "gemini-cli/gemini-extension.json")).isFile()).toBe(true);

    const root = tempDir();
    cpSync(join(repoRoot, "plugins"), join(root, "plugins"), { recursive: true });
    mkdirSync(join(root, "client"));
    cpSync(join(repoRoot, "client/package.json"), join(root, "client/package.json"));
    writeFileSync(join(root, "plugins/overlays/copilot/com.github.copilot/hooks/hooks.json"), "{}");
    const bad = spawnSync(process.execPath, [script, "--root", root, "--out", tempDir()], {
      encoding: "utf8",
    });
    expect(bad.status).toBe(1);
    expect(bad.stderr).toContain("copilot: com.github.copilot/hooks/hooks.json: /: version is required");
  });

  it("only builds the harnesses asked for", () => {
    const out = tempDir();
    const r = spawnSync(
      process.execPath,
      [join(repoRoot, "client/build-plugins.mjs"), "--out", out, "--harness", "gemini-cli"],
      { encoding: "utf8" },
    );
    expect(r.status).toBe(0);
    expect(r.stdout.trim().split("\n")).toHaveLength(1);
    expect(r.stdout).toMatch(/^gemini-cli: \d+ files \(released to plugin-release-gemini-cli\)/);
  });

  it("lists the released plugins and their branches for the release workflow, building nothing", () => {
    const out = tempDir();
    const r = spawnSync(
      process.execPath,
      [join(repoRoot, "client/build-plugins.mjs"), "--released", "--out", out],
      { encoding: "utf8" },
    );
    expect(r.status).toBe(0);
    expect(r.stdout).toBe(
      "claude-code plugin-release\ncodex plugin-release-codex\ncopilot plugin-release-copilot\n" +
        "gemini-cli plugin-release-gemini-cli\nantigravity plugin-release-antigravity\n",
    );
  });

  it("lists the plugin repositories for the release workflow, building nothing (TEMPA-171)", () => {
    const r = spawnSync(process.execPath, [join(repoRoot, "client/build-plugins.mjs"), "--repos"], {
      encoding: "utf8",
    });
    expect(r.status).toBe(0);
    expect(r.stdout).toBe(
      "claude-code Devleaps/tempa-claude-code\ncodex Devleaps/tempa-codex\ncopilot Devleaps/tempa-copilot\n" +
        "gemini-cli Devleaps/tempa-gemini-cli\nantigravity Devleaps/tempa-antigravity\n",
    );
  });

  it("writes each plugin repository's tree with --repos-out", () => {
    const reposOut = tempDir();
    const script = join(repoRoot, "client/build-plugins.mjs");
    const r = spawnSync(
      process.execPath,
      [script, "--out", tempDir(), "--cli", fakeCli(), "--repos-out", reposOut],
      { encoding: "utf8" },
    );
    expect(r.stderr).toBe("");
    expect(r.status).toBe(0);
    expect(statSync(join(reposOut, "claude-code/THIRD_PARTY_NOTICES.md")).isFile()).toBe(true);
    // Without the CLI a repository has no notices, so it may not be pushed.
    const bare = spawnSync(process.execPath, [script, "--out", tempDir(), "--repos-out", tempDir()], {
      encoding: "utf8",
    });
    expect(bare.status).toBe(1);
    expect(bare.stderr).toContain(
      "claude-code: repo Devleaps/tempa-claude-code: THIRD_PARTY_NOTICES.md: missing",
    );
    expect(r.stdout).toMatch(/claude-code: repository Devleaps\/tempa-claude-code, \d+ files/);
    expect(r.stdout).toMatch(/copilot: repository Devleaps\/tempa-copilot, \d+ files/);
    expect(statSync(join(reposOut, "claude-code/.claude-plugin/marketplace.json")).isFile()).toBe(true);
    expect(statSync(join(reposOut, "claude-code/.claude-plugin/plugin.json")).isFile()).toBe(true);
    expect(statSync(join(reposOut, "copilot/.github/plugin/marketplace.json")).isFile()).toBe(true);
    expectMode(join(reposOut, "copilot/bin/tempa-launch"), 0o755);
  });
});

describe("plugin repositories (TEMPA-171)", () => {
  const withRepo = Object.values(PLUGIN_SPECS).filter((spec) => spec.repo);
  const cli = fakeCli();

  it("gives every released plugin its own repository", () => {
    expect(pluginRepos()).toEqual([
      "claude-code Devleaps/tempa-claude-code",
      "codex Devleaps/tempa-codex",
      "copilot Devleaps/tempa-copilot",
      "gemini-cli Devleaps/tempa-gemini-cli",
      "antigravity Devleaps/tempa-antigravity",
    ]);
  });

  it("puts Gemini CLI's and Antigravity's plugin at the root, with no marketplace: the harness installs the root", () => {
    for (const harness of ["gemini-cli", "antigravity"] as const) {
      const spec = PLUGIN_SPECS[harness];
      const files = assembleRepo(spec, { repoRoot, version, cli });
      expect(spec.repo?.marketplace).toBeUndefined();
      expect(checkRepo(spec, files, schemas)).toEqual([]);
      const broken = new Map(files);
      broken.delete(spec.manifest ?? "");
      expect(checkRepo(spec, broken, schemas)).toEqual([
        `${spec.manifest}: missing at the repository root, which the harness installs`,
      ]);
    }
  });

  it("puts the plugin at the root with a marketplace devleaps that installs it from there", () => {
    for (const spec of withRepo.filter((s) => s.repo?.marketplace)) {
      const files = assembleRepo(spec, { repoRoot, version, cli });
      expect(checkRepo(spec, files, schemas)).toEqual([]);
      const market = json(files, spec.repo?.marketplace ?? "") as {
        name: string;
        plugins: { name: string; source: unknown }[];
      };
      expect(market.name).toBe(MARKETPLACE);
      expect(market.plugins).toMatchObject([{ name: "tempa", source: "./" }]);
      // Every plugin file is in the tree, made public (TEMPA-240).
      const plugin = assemblePlugin(spec, { repoRoot, version, cli });
      for (const [path, file] of plugin)
        expect(files.get(path)?.content.toString()).toBe(publicText(file.content.toString()));
    }
  });

  it("refuses a repository whose marketplace is renamed, points elsewhere or is missing a README", () => {
    const spec = PLUGIN_SPECS["claude-code"];
    const files = assembleRepo(spec, { repoRoot, version, cli });
    const broken = new Map(files);
    broken.set(".claude-plugin/marketplace.json", {
      content: Buffer.from(
        JSON.stringify({ name: "acme", plugins: [{ name: "tempa", source: { source: "github" } }] }),
      ),
      mode: 0o644,
    });
    broken.delete("README.md");
    expect(checkRepo(spec, broken, schemas)).toEqual([
      "README.md: missing",
      ".claude-plugin/marketplace.json: name is acme, not devleaps",
      '.claude-plugin/marketplace.json: must list one plugin, tempa, with source "./" (the repository root)',
    ]);
    const none = new Map(files);
    none.delete(".claude-plugin/marketplace.json");
    expect(checkRepo(spec, none, schemas)).toEqual([
      ".claude-plugin/marketplace.json: missing or not a JSON object",
    ]);
  });

  it("refuses a repository without its licence, security policy or third-party notices, or with an internal document (TEMPA-110)", () => {
    const spec = PLUGIN_SPECS.copilot;
    const files = new Map(assembleRepo(spec, { repoRoot, version, cli }));
    files.delete("LICENSE");
    files.delete("SECURITY.md");
    files.delete("THIRD_PARTY_NOTICES.md");
    const doc = { content: Buffer.from("# internal\n"), mode: 0o644 as const };
    files.set("docs/install.md", doc);
    files.set("CLAUDE.md", doc);
    expect(checkRepo(spec, files, schemas)).toEqual([
      "LICENSE: missing",
      "SECURITY.md: missing",
      "THIRD_PARTY_NOTICES.md: missing",
      "docs/install.md: not for a public repository (only the README, SECURITY.md, commands and skills)",
      "CLAUDE.md: not for a public repository (only the README, SECURITY.md, commands and skills)",
    ]);
  });

  describe("no private references in a public repository (TEMPA-240)", () => {
    it("drops story ids and points monorepo docs at the public docs", () => {
      expect(publicText("// The hook (TEMPA-160) runs; see docs/hooks.md#pretooluse.")).toBe(
        "// The hook runs; see https://tempa.devleaps.nl/docs/hooks#pretooluse.",
      );
      expect(publicText("(TEMPA-195: `tool.kind` before TEMPA-125)")).toBe("(`tool.kind` before)");
      expect(publicText("The repo's login (tenant TEMPA-066, control plane TEMPA-113): x")).not.toMatch(
        PRIVATE_REFERENCE,
      );
      expect(publicText("see docs/binaries.md")).toBe(`see ${PUBLIC_DOCS_URL}`);
      // URLs and other projects' paths stay.
      for (const kept of [
        "https://modelcontextprotocol.io/docs/specification/draft/basic/index.mdx#general-fields",
        "https://github.com/acme/x/blob/main/docs/guide.md",
        "./docs/readme.md",
      ])
        expect(publicText(kept)).toBe(kept);
    });

    it("leaves none in either repository's tree, the hooks, launchers and manifests included", () => {
      for (const spec of withRepo) {
        const files = assembleRepo(spec, { repoRoot, version, cli });
        for (const [path, file] of files)
          if (!file.content.includes(0)) expect(file.content.toString(), path).not.toMatch(PRIVATE_REFERENCE);
      }
    });

    it.skipIf(!existsSync(DIST_CLI))("leaves none in the real bundled CLI", () => {
      const files = assembleRepo(PLUGIN_SPECS["claude-code"], { repoRoot, version, cli: DIST_CLI });
      expect(files.get("bin/tempa.mjs")?.content.toString()).not.toMatch(PRIVATE_REFERENCE);
    });

    it("fails the publish when a file still has one", () => {
      const spec = PLUGIN_SPECS["claude-code"];
      const files = new Map(assembleRepo(spec, { repoRoot, version, cli }));
      files.set("bin/extra.sh", { content: Buffer.from("# see TEMPA-123\n"), mode: 0o755 });
      files.set("hooks/notes.json", {
        content: Buffer.from('{"$comment":"docs/telemetry.md"}\n'),
        mode: 0o644,
      });
      expect(checkRepo(spec, files, schemas)).toEqual([
        "bin/extra.sh: refers to TEMPA-123, which a reader of the public repository cannot follow",
        "hooks/notes.json: refers to docs/telemetry.md, which a reader of the public repository cannot follow",
      ]);
    });
  });

  it("carries the core's EUPL-1.2 and the same security policy in every repository, with a README for outsiders", () => {
    const trees = withRepo.map((spec) => assembleRepo(spec, { repoRoot, version, cli }));
    const [first, ...rest] = trees.map((files) => [text(files, "LICENSE"), text(files, "SECURITY.md")]);
    for (const other of rest) expect(other).toEqual(first);
    const [licence = "", security = ""] = first ?? [];
    // The plugins and the CLI are part of the core (TEMPA-315): the same licence text as its LICENSE.
    expect(licence).toBe(readFileSync(join(repoRoot, "LICENSE"), "utf8"));
    expect(licence).toContain("EUROPEAN UNION PUBLIC LICENCE v. 1.2");
    expect(security).toContain("https://tempa.devleaps.nl/.well-known/security.txt");
    expect(security).toContain("mailto:security@devleaps.nl");
    expect(security).not.toContain("TODO");
    for (const [i, spec] of withRepo.entries()) {
      const readme = text(trees[i] ?? new Map(), "README.md");
      // Installed from its marketplace, or (Gemini CLI, Antigravity) from the repository itself.
      if (spec.repo?.marketplace) {
        expect(readme).toContain(`plugin marketplace add ${spec.repo.name}`);
        expect(readme).toContain("tempa@devleaps");
      } else expect(readme).toContain(`install https://github.com/${spec.repo?.name}`);
      expect(readme).toMatch(/sign-in link Tempa sends to your e-mail address/);
      expect(readme).toContain("https://tempa.devleaps.nl/contact");
      expect(readme).not.toMatch(/Devleaps\/tempa(?![-\w])|docs\/[\w-]+\.md/);
      // What it does on a developer's machine, before they install it.
      expect(readme).toMatch(/## What the (plugin|extension) does on your machine/);
      for (const word of [".git/info/exclude", "fail closed", "https://tempa.devleaps.nl/docs"])
        expect(readme, `${spec.harness}: ${word}`).toContain(word);
      // Only Claude Code's and Copilot's sync write Claude Code's settings.
      if (spec.harness === "claude-code" || spec.harness === "copilot")
        expect(readme, spec.harness).toContain("~/.claude/settings.json");
      // The harnesses with less use say so up front (alpha).
      if (!["claude-code", "copilot"].includes(spec.harness))
        expect(readme.split("\n")[0], spec.harness).toMatch(/\(alpha\)$/);
      expect(readme).toContain("[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)");
      // Logging out works without a tempa on the PATH.
      expect(readme).toMatch(/tempa-launch(\.mjs)?(" logout|` logout| logout)/);
    }
    const readmes = new Map(
      withRepo.map((spec, i) => [spec.harness, text(trees[i] ?? new Map(), "README.md")]),
    );
    const claude = readmes.get("claude-code") ?? "";
    const copilot = readmes.get("copilot") ?? "";
    expect(claude).toContain("/tempa:login");
    for (const event of [
      "SessionStart",
      "UserPromptSubmit",
      "PreToolUse",
      "PostToolUse",
      "Stop",
      "SessionEnd",
    ])
      expect(claude).toContain(`\`${event}\``);
    expect(claude).toContain('"$(cat ~/.tempa/launcher-path)" logout');
    for (const event of [
      "sessionStart",
      "userPromptSubmitted",
      "preToolUse",
      "postToolUse",
      "agentStop",
      "sessionEnd",
    ])
      expect(copilot).toContain(`\`${event}\``);
  });

  it("names in each README exactly the hook events its plugin registers", () => {
    for (const spec of withRepo) {
      const files = assembleRepo(spec, { repoRoot, version, cli });
      // Antigravity's hooks.json keys its events under the group name, `tempa`.
      const hooks = json(files, spec.surfaces.hooks ?? "") as Record<string, Record<string, unknown>>;
      const events = Object.keys(hooks.hooks ?? hooks.tempa ?? {});
      expect(events.length, spec.harness).toBeGreaterThan(0);
      const readme = text(files, "README.md");
      for (const event of events) expect(readme, spec.harness).toContain(`\`${event}\``);
    }
  });

  it("checks Copilot's repository marketplace against its schema", () => {
    const spec = PLUGIN_SPECS.copilot;
    const files = new Map(assembleRepo(spec, { repoRoot, version, cli }));
    files.set(".github/plugin/marketplace.json", {
      content: Buffer.from(JSON.stringify({ name: "devleaps", plugins: [{ name: "tempa", source: "./" }] })),
      mode: 0o644,
    });
    expect(checkRepo(spec, files, schemas)).toEqual([
      ".github/plugin/marketplace.json: /: owner is required",
    ]);
  });

  it("lets Copilot read Claude Code's repository too, as the monorepo did, for a shared .claude/settings.json", () => {
    const files = assembleRepo(PLUGIN_SPECS["claude-code"], { repoRoot, version });
    const copilot = json(files, ".github/plugin/marketplace.json") as {
      name: string;
      plugins: { name: string; source: unknown }[];
    };
    const schema = schemas.get("copilot-marketplace.schema.json");
    if (!schema) throw new Error("no copilot-marketplace schema");
    expect(validateJson(copilot, schema)).toEqual([]);
    expect(copilot.name).toBe(MARKETPLACE);
    expect(copilot.plugins).toEqual([
      expect.objectContaining({
        name: "tempa",
        source: { source: "github", repo: PLUGIN_SPECS.copilot.repo?.name, ref: "main" },
      }),
    ]);
  });

  it("carries no Devleaps-only assumptions in any plugin repository (TEMPA-116)", () => {
    for (const spec of withRepo) {
      for (const [path, file] of assembleRepo(spec, { repoRoot, version, cli })) {
        const content = file.content.toString("utf8");
        for (const pattern of [
          /github\.com\/Devleaps\/tempa\/blob/,
          /npm i -g @devleaps/,
          /\batlas\b/i,
          /Devleaps (standards|account)/,
        ])
          expect(pattern.test(content), `${spec.harness}: ${path} matches ${pattern}`).toBe(false);
        // Every plugin installs from its own repository, so none names the monorepo.
        const lines = content.split("\n").filter((l) => /Devleaps\/tempa(?![-\w])/.test(l));
        expect(lines, `${spec.harness}: ${path}`).toEqual([]);
      }
    }
  });

  it("refuses a repository file that shadows a plugin file", () => {
    const root = tempDir();
    cpSync(join(repoRoot, "plugins"), join(root, "plugins"), { recursive: true });
    writeFileSync(join(root, "plugins/repos/claude-code/.mcp.json"), "{}");
    expect(() => assembleRepo(PLUGIN_SPECS["claude-code"], { repoRoot: root, version })).toThrow(
      "plugins/repos/claude-code/.mcp.json shadows the plugin's .mcp.json",
    );
  });

  it.skipIf(!releaseWorkflows)(
    "is pushed by publish-plugin-repos.yml on every release, as one commit in a history of its own",
    () => {
      const workflow = readFileSync(join(repoRoot, ".github/workflows/publish-plugin-repos.yml"), "utf8");
      expect(workflow).toContain("node client/build-plugins.mjs --cli client/dist/tempa.js --repos-out");
      expect(workflow).toContain("node client/build-plugins.mjs --repos");
      // A fresh repository on top of the plugin repository's own main: never this repository's history.
      expect(workflow).toContain('git init -q -b main "$dir"');
      expect(workflow).not.toMatch(/git push[^\n]*\$GITHUB_WORKSPACE|fetch-depth: 0/);
      expect(workflow).toContain("persist-credentials: false");
      expect(workflow).toContain('git -C "$dir" push -q origin "v$version"');
      // No secret reaches a repository that goes public (TEMPA-110): gitleaks, pinned and checked, before any push.
      expect(workflow).toContain('gitleaks" dir --no-banner --redact --exit-code 1 dist/plugin-repos');
      expect(workflow).toContain("sha256sum -c -");
      expect(workflow.indexOf('gitleaks" dir')).toBeLessThan(workflow.indexOf("push -q origin main"));
      const release = readFileSync(join(repoRoot, ".github/workflows/release-cli.yml"), "utf8");
      expect(release).toContain("uses: ./.github/workflows/publish-plugin-repos.yml");
      expect(release).toContain("tag: ${{ github.ref_name }}");
    },
  );

  it.skipIf(!releaseWorkflows)(
    "publishes with the token in its own steps only, no install scripts (TEMPA-110)",
    () => {
      const workflow = readFileSync(join(repoRoot, ".github/workflows/publish-plugin-repos.yml"), "utf8");
      // The secrets: the check that chooses the token, the App token step and the push. Not the job's env, which every
      // step (and every action) would see.
      expect(workflow.match(/\$\{\{ secrets\.TEMPA_PLUGIN_REPOS_TOKEN \}\}/g)).toHaveLength(1);
      expect(workflow.match(/\$\{\{ secrets\.TEMPA_PLUGIN_APP_KEY \}\}/g)).toHaveLength(2);
      const job = workflow.slice(workflow.indexOf("\njobs:"), workflow.indexOf("    steps:"));
      expect(job).not.toContain("TOKEN");
      expect(job).not.toContain("secrets.");
      const push = workflow.slice(workflow.indexOf("- name: Push each plugin repository"));
      expect(push).toContain("TOKEN: ${{ steps.app.outputs.token || secrets.TEMPA_PLUGIN_REPOS_TOKEN }}");
      expect(workflow).toContain("if: steps.token.outputs.set == 'true'");
      expect(workflow).toContain("pnpm install --frozen-lockfile --ignore-scripts --filter @devleaps/tempa");
    },
  );

  it("pins every action of the workflows by commit (TEMPA-110)", () => {
    const names = [
      "publish-plugin-repos.yml",
      "release-cli.yml",
      "ci.yml",
      "e2e.yml",
      "release.yml",
      "build-binaries.yml",
    ];
    const present = names.filter((name) => existsSync(join(repoRoot, ".github/workflows", name)));
    expect(present).toEqual(expect.arrayContaining(["ci.yml", "e2e.yml", "build-binaries.yml"]));
    const workflows = present.map(
      (name) => [name, readFileSync(join(repoRoot, ".github/workflows", name), "utf8")] as const,
    );
    for (const [name, text] of [
      ...workflows,
      [
        "validate-config action",
        readFileSync(join(repoRoot, ".github/actions/validate-config/action.yml"), "utf8"),
      ],
    ] as const) {
      const uses = [...text.matchAll(/uses: (\S+)(.*)/g)].filter(([, action]) => !action?.startsWith("./"));
      expect(uses.length, name).toBeGreaterThan(0);
      for (const [line, action, comment] of uses) {
        expect(action, `${name}: ${line}`).toMatch(/^[\w-]+\/[\w-]+@[0-9a-f]{40}$/);
        expect(comment, `${name}: ${line}`).toMatch(/^ # v\d+\.\d+\.\d+$/);
      }
    }
  });

  it.skipIf(!releaseWorkflows)(
    "publishes with a GitHub App token, after a person's approval, with a checksummed release (TEMPA-239)",
    () => {
      const workflow = readFileSync(join(repoRoot, ".github/workflows/publish-plugin-repos.yml"), "utf8");
      // A reviewer approves every publish: the job runs in the environment that has one.
      expect(workflow).toMatch(/\n {4}environment: plugin-release\n/);
      // A short-lived App token for exactly the two plugin repositories, Contents write; the personal token only as
      // a fallback, with a warning.
      const app = workflow.slice(
        workflow.indexOf("- name: GitHub App token"),
        workflow.indexOf("- uses: actions/checkout"),
      );
      expect(app).toContain("uses: actions/create-github-app-token@");
      expect(app).toContain("repositories: tempa-claude-code,tempa-copilot");
      expect(app).toContain("permission-contents: write");
      expect(app).toContain("if: steps.token.outputs.app == 'true'");
      expect(workflow).toContain("::warning title=Personal token::");
      // The token is minted before checkout and the build, and never written to disk by checkout.
      expect(workflow.indexOf("- name: GitHub App token")).toBeLessThan(workflow.indexOf("pnpm install"));
      // A tagged release gets a GitHub Release with the SHA-256 of the CLI the plugin runs.
      const push = workflow.slice(workflow.indexOf("- name: Push each plugin repository"));
      expect(push).toContain('sha256sum "$dir/bin/tempa.mjs"');
      expect(push).toContain('gh release create "v$version" --repo "$repo" --verify-tag');
      expect(push.indexOf("gh release create")).toBeGreaterThan(push.indexOf('push -q origin "v$version"'));
      // Provenance before any push, only when switched on (attestations of a private repository need GHEC).
      const attest = workflow.indexOf("uses: actions/attest-build-provenance@");
      expect(attest).toBeGreaterThan(0);
      expect(attest).toBeLessThan(workflow.indexOf("push -q origin main"));
      expect(workflow).toContain("vars.TEMPA_ATTEST_PROVENANCE == 'true'");
      // The caller passes the App secrets and the permissions the attestation needs.
      const release = readFileSync(join(repoRoot, ".github/workflows/release-cli.yml"), "utf8");
      const caller = release.slice(release.indexOf("  plugin-repos:"));
      expect(caller).toContain("TEMPA_PLUGIN_APP_ID: ${{ secrets.TEMPA_PLUGIN_APP_ID }}");
      expect(caller).toContain("TEMPA_PLUGIN_APP_KEY: ${{ secrets.TEMPA_PLUGIN_APP_KEY }}");
      expect(caller).toContain("id-token: write");
    },
  );

  it("has code owners for the workflows and the plugins (TEMPA-239)", () => {
    const owners = readFileSync(join(repoRoot, ".github/CODEOWNERS"), "utf8");
    for (const path of ["/.github/", "/plugins/", "/client/build-plugins.mjs", "/client/plugins/"])
      expect(owners).toMatch(new RegExp(`^${path.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&")} @\\S+`, "m"));
  });

  it.skipIf(!releaseWorkflows)(
    "refuses a manual run that would publish a second tree under a version the repository holds (PUB-9)",
    () => {
      const workflow = readFileSync(join(repoRoot, ".github/workflows/publish-plugin-repos.yml"), "utf8");
      const check = workflow.indexOf('if [ -z "$TAG" ]; then');
      expect(check).toBeGreaterThan(0);
      const pub9 = workflow.slice(check, workflow.indexOf("done", check));
      expect(pub9).toContain('ls-remote --exit-code --tags origin "refs/tags/v$version"');
      expect(pub9).toContain('= "tempa plugin $version" ]');
      expect(pub9).toContain('[ "$published" != "$tree" ]');
      expect(pub9).toContain("exit 1");
      // Every repository is checked before the first push, so a refusal leaves both untouched.
      expect(check).toBeLessThan(workflow.indexOf("push -q origin main"));
    },
  );

  it.skipIf(!releaseWorkflows)("releases only a tag on main (TEMPA-110)", () => {
    const release = readFileSync(join(repoRoot, ".github/workflows/release-cli.yml"), "utf8");
    expect(release).toContain('compare/$GITHUB_SHA...main" --jq .status');
    expect(release).toContain('[ "$status" != ahead ] && [ "$status" != identical ]');
    const onMain = release.indexOf("- name: Tag is on main");
    expect(onMain).toBeGreaterThan(0);
    for (const later of ["publish --no-git-checks", 'push -q origin "$branch"', "plugin-repos:"])
      expect(onMain, later).toBeLessThan(release.indexOf(later));
  });
});
