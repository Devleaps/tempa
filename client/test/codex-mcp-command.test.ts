// What Codex's `[mcp_servers.tempa]` runs (TEMPA-195): a tempa that knows `mcp --harness codex` whatever else is on
// the PATH, started with the small environment Codex gives MCP servers.
import { execFileSync } from "node:child_process";
import { chmodSync, mkdirSync, symlinkSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";

import {
  CODEX_CONFIG,
  CODEX_MCP_SCRIPT,
  codexMcpRequirements,
  codexMcpScript,
  codexRenderer,
  mcpIdentityCommand,
  mcpServer,
} from "../src/render/codex.js";
import { renderSession } from "../src/render/index.js";
import { tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE } from "./profiles.js";

const CLI = "/usr/local/bin/node /opt/tempa/tempa.mjs";
const ARGV = ["/usr/local/bin/node", "/opt/tempa/tempa.mjs"];

function executable(path: string, content: string): void {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, content);
  chmodSync(path, 0o755);
}

/** An executable that prints who it is and its arguments. */
const echo = (name: string) => `#!/bin/sh\necho "${name} $*"\n`;

describe("Codex's MCP server command", () => {
  it("runs ~/.tempa/codex-mcp.sh by its absolute path, whose path never changes between releases", () => {
    const plan = (cli: string) =>
      codexRenderer.plan(SIGNED_EXAMPLE, { cli, cliArgv: ARGV, home: "/home/dev" });
    const [merge] = plan(CLI).settings;
    expect(merge).toEqual(mcpServer(["/home/dev/.tempa/codex-mcp.sh"]));
    expect(merge).toMatchObject({ path: CODEX_CONFIG, target: "user" });
    expect(mcpServer(["/home/dev/.tempa/codex-mcp.sh"]).text).toBe(
      [
        "[mcp_servers.tempa]",
        "command = '/home/dev/.tempa/codex-mcp.sh'",
        "args = ['mcp', '--harness', 'codex']",
      ].join("\n"),
    );
    const script = plan(CLI).files.find((f) => f.path === CODEX_MCP_SCRIPT);
    expect(script).toMatchObject({ target: "user", mode: 0o755, kind: "mcp" });
    expect(script?.content).toContain("tempa: managed by Tempa");
    // A release changes the script, not the config block.
    const next = plan("/usr/local/bin/node /opt/tempa-0.2/tempa.mjs");
    expect(next.settings).toEqual(plan(CLI).settings);
    expect(next.files.find((f) => f.path === CODEX_MCP_SCRIPT)?.content).not.toBe(script?.content);
  });

  it("runs a stable tempa it was given instead (a lock-down's identity, or this CLI on the PATH), without a script", () => {
    const plan = codexRenderer.plan(SIGNED_EXAMPLE, {
      cli: CLI,
      cliArgv: ARGV,
      home: "/home/dev",
      tempaPath: "/usr/local/bin/tempa",
    });
    expect(plan.settings).toEqual([mcpServer(["/usr/local/bin/tempa"])]);
    expect(plan.files.some((f) => f.path === CODEX_MCP_SCRIPT)).toBe(false);
  });

  it("reads the command a requirements.toml MCP identity allows", () => {
    expect(mcpIdentityCommand(codexMcpRequirements("/usr/local/bin/tempa"))).toBe("/usr/local/bin/tempa");
    expect(
      mcpIdentityCommand('[mcp_servers."tempa"]\nidentity = { command = "/opt/t \\"x\\"/tempa" }\n'),
    ).toBe('/opt/t "x"/tempa');
    expect(mcpIdentityCommand("[mcp_servers.docs]\nidentity = { command = '/x' }\n")).toBeUndefined();
    expect(
      mcpIdentityCommand("[mcp_servers.tempa]\n\n[other]\nidentity = { command = '/x' }\n"),
    ).toBeUndefined();
    expect(mcpIdentityCommand("")).toBeUndefined();
  });
});

describe("the session's MCP command", () => {
  function session() {
    const ctx = testContext();
    const cli = join(tempDir(), "plugin", "bin", "tempa.mjs");
    executable(cli, "// the plugin's CLI\n");
    ctx.runtime = { node: "/usr/bin/node", cli };
    const bin = tempDir();
    ctx.env.PATH = bin;
    return { ctx, cli, bin };
  }

  it("does not take a tempa on the PATH that is another CLI, such as the /tempa:install-cli wrapper", () => {
    const { ctx, bin } = session();
    executable(
      join(bin, "tempa"),
      "#!/bin/sh\n# Installed by /tempa:install-cli: runs the tempa CLI of ...\n",
    );
    expect(renderSession(ctx, "codex")?.env.tempaPath).toBeUndefined();
  });

  // A symlink needs extra rights on Windows.
  it.skipIf(process.platform === "win32")(
    "takes the tempa on the PATH when it is this CLI (an npm install links it)",
    () => {
      const { ctx, cli, bin } = session();
      symlinkSync(cli, join(bin, "tempa"));
      expect(renderSession(ctx, "codex")?.env.tempaPath).toBe(join(bin, "tempa"));
      expect(renderSession(ctx, "copilot")?.env.tempaPath).toBeUndefined();
    },
  );

  it("takes the command a lock-down allows, whatever is on the PATH", () => {
    const { ctx } = session();
    const requirements = ctx.env.TEMPA_CODEX_REQUIREMENTS as string;
    mkdirSync(dirname(requirements), { recursive: true });
    writeFileSync(requirements, codexMcpRequirements("/opt/managed/tempa"));
    expect(renderSession(ctx, "codex")?.env.tempaPath).toBe("/opt/managed/tempa");
  });

  it("passes a TEMPA_HOME other than ~/.tempa on, since Codex starts the server without it", () => {
    const { ctx } = session();
    expect(renderSession(ctx, "codex")?.env.tempaHome).toBeUndefined();
    ctx.tempaHome = join(tempDir(), "tempa-home");
    expect(renderSession(ctx, "codex")?.env.tempaHome).toBe(ctx.tempaHome);
    expect(codexMcpScript(CLI, "/srv/tempa home").content).toContain("export TEMPA_HOME='/srv/tempa home'");
    expect(codexMcpScript(CLI).content).not.toContain("TEMPA_HOME");
  });
});

// A POSIX shell script, run with the environment Codex gives an MCP server: no TEMPA_*, a short PATH.
describe.skipIf(process.platform === "win32")("~/.tempa/codex-mcp.sh", () => {
  function run(home: string, cli: string, tempaHome?: string): string {
    const script = join(home, CODEX_MCP_SCRIPT);
    const planned = codexMcpScript(cli, tempaHome);
    executable(script, planned.content);
    return execFileSync(script, ["mcp", "--harness", "codex"], {
      encoding: "utf8",
      env: { HOME: home, PATH: "/usr/bin:/bin", LANG: "C" },
    });
  }

  it("runs the CLI that wrote it when no Codex plugin is installed", () => {
    const home = tempDir();
    const cli = join(home, "cli");
    executable(cli, echo("cli"));
    expect(run(home, cli)).toBe("cli mcp --harness codex\n");
    executable(cli, '#!/bin/sh\necho "home=$TEMPA_HOME"\n');
    expect(run(home, cli, "/srv/tempa home")).toBe("home=/srv/tempa home\n");
  });

  it("runs the newest Codex plugin's launcher, which carries the CLI of the plugin's hooks", () => {
    const home = tempDir();
    const cli = join(home, "cli");
    executable(cli, echo("cli"));
    const plugins = join(home, ".codex/plugins/cache/devleaps/tempa");
    executable(join(plugins, "0.1.9/bin/tempa-launch"), echo("0.1.9"));
    executable(join(plugins, "0.1.10/bin/tempa-launch"), echo("0.1.10"));
    expect(run(home, cli)).toBe("0.1.10 mcp --harness codex\n");
  });

  it("is what a session's render points the config block at", () => {
    const ctx = testContext();
    ctx.runtime = { node: "/usr/bin/node", cli: "/opt/tempa/tempa.mjs" };
    const plan = codexRenderer.plan(SIGNED_EXAMPLE, renderSession(ctx, "codex")?.env);
    const block = plan.settings[0];
    expect(block && "text" in block ? block.text : "").toContain(
      `command = '${ctx.home}/${CODEX_MCP_SCRIPT}'`,
    );
    expect(plan.files.find((f) => f.path === CODEX_MCP_SCRIPT)?.content).toContain(
      'exec /usr/bin/node /opt/tempa/tempa.mjs "$@"',
    );
  });
});
