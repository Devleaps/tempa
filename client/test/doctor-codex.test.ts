// tempa doctor on what Codex decides itself (TEMPA-195): its trust in Tempa's hooks and its MCP server command.
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";

import type { CheckResult, ExecFn } from "../src/doctor.js";
import { runChecks } from "../src/doctor.js";
import {
  codexHookTrustCheck,
  codexMcpCheck,
  mcpServerCommand,
  snakeEvent,
  trustKeys,
  trustedHookKeys,
} from "../src/doctor-codex.js";
import { CODEX_USER_HOOKS, mcpServer } from "../src/render/codex.js";
import type { TestContext } from "./helpers.js";
import { tempDir, testContext } from "./helpers.js";

const EVENTS = [
  "session_start",
  "user_prompt_submit",
  "pre_tool_use",
  "post_tool_use",
  "stop",
  "session_end",
];
const PLUGIN = "tempa@devleaps:hooks/hooks.json";

function write(path: string, text: string, mode = 0o644): void {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
  chmodSync(path, mode);
}

/** `[hooks.state."<key>"]` tables as Codex's /hooks writes them (Codex CLI 0.157.1), with made-up hashes. */
const trust = (keys: string[]) =>
  keys
    .map(
      (k, i) =>
        `[hooks.state.${JSON.stringify(k)}]\ntrusted_hash = "sha256:${String(i).padStart(64, "0")}"\n`,
    )
    .join("\n");

function codexMachine(): TestContext {
  const ctx = testContext();
  ctx.env.PATH = tempDir();
  return ctx;
}

const tempaHooks = (ctx: TestContext) =>
  write(join(ctx.home, CODEX_USER_HOOKS), '{"description":"tempa: managed by Tempa","hooks":{}}\n');
const config = (ctx: TestContext, text: string) => write(join(ctx.home, ".codex/config.toml"), text);

describe("Codex's trust entries", () => {
  it("are keyed by source, event in snake case, group and handler", () => {
    expect(trustKeys(PLUGIN).map((k) => k.event)).toEqual(EVENTS);
    expect(trustKeys(PLUGIN)[2]?.key).toBe("tempa@devleaps:hooks/hooks.json:pre_tool_use:0:0");
    expect(snakeEvent("UserPromptSubmit")).toBe("user_prompt_submit");
  });

  it('are read from [hooks.state."<key>"] tables and inline tables, not from other tables', () => {
    const text = [
      'model = "gpt-5-codex"',
      "",
      '[projects."/work/bridge"]',
      'trust_level = "trusted"',
      "",
      trust([`${PLUGIN}:pre_tool_use:0:0`]),
      "[hooks.state]",
      `'/home/dev/.codex/hooks.json:stop:0:0' = { trusted_hash = "sha256:ab" }`,
      '"/home/dev/.codex/hooks.json:session_end:0:0" = { enabled = true }',
      "",
      `[hooks.state."${PLUGIN}:stop:0:0"]`,
      "enabled = true",
      "",
      "[other]",
      'trusted_hash = "sha256:00"',
    ].join("\n");
    expect([...trustedHookKeys(text)].sort()).toEqual([
      "/home/dev/.codex/hooks.json:stop:0:0",
      `${PLUGIN}:pre_tool_use:0:0`,
    ]);
  });
});

describe("tempa doctor: Codex hook trust", () => {
  it("fails while Codex trusts no Tempa hook, with the fix", () => {
    const ctx = codexMachine();
    tempaHooks(ctx);
    const check = codexHookTrustCheck(ctx, true);
    expect(check).toMatchObject({ status: "fail", fix: "In Codex, run /hooks and trust Tempa's hooks" });
    expect(check.detail).toBe(
      `Codex does not run what it has not trusted: the plugin's hooks (all); ~/${CODEX_USER_HOOKS} (all), so no Tempa guardrail runs in Codex`,
    );
  });

  it("warns and names the hooks still to trust once some guard tool calls", () => {
    const ctx = codexMachine();
    tempaHooks(ctx);
    config(
      ctx,
      trust(trustKeys(PLUGIN).map((k) => k.key)) + trust([`${join(ctx.home, CODEX_USER_HOOKS)}:stop:0:0`]),
    );
    const check = codexHookTrustCheck(ctx, true);
    expect(check.status).toBe("warn");
    expect(check.detail).toContain(
      `~/${CODEX_USER_HOOKS} (session_start, user_prompt_submit, pre_tool_use, post_tool_use, session_end)`,
    );
    expect(check.detail).not.toContain("the plugin's");
  });

  it("passes when every Tempa hook has a trust entry, and checks only the hooks that are there", () => {
    const ctx = codexMachine();
    tempaHooks(ctx);
    const user = trustKeys(join(ctx.home, CODEX_USER_HOOKS)).map((k) => k.key);
    config(ctx, trust([...trustKeys(PLUGIN).map((k) => k.key), ...user]));
    expect(codexHookTrustCheck(ctx, true)).toMatchObject({
      status: "pass",
      detail: `Codex trusts the plugin's hooks and ~/${CODEX_USER_HOOKS}`,
    });
    config(ctx, trust(user));
    expect(codexHookTrustCheck(ctx, false)).toMatchObject({ status: "pass" });
    expect(codexHookTrustCheck(codexMachine(), false)).toMatchObject({
      status: "pass",
      detail: "Codex has no Tempa hooks to trust yet",
    });
  });

  it("reads the trust from CODEX_HOME, where Codex keeps its config", () => {
    const ctx = codexMachine();
    ctx.env.CODEX_HOME = join(tempDir(), "codex-home");
    write(join(ctx.env.CODEX_HOME, "config.toml"), trust(trustKeys(PLUGIN).map((k) => k.key)));
    expect(codexHookTrustCheck(ctx, true).status).toBe("pass");
  });
});

describe("tempa doctor: Codex MCP server", () => {
  it("reads the command of [mcp_servers.tempa]", () => {
    const block = `# >>> tempa\n${mcpServer(["/home/dev/.tempa/codex-mcp.sh"]).text}\n# <<< tempa\n`;
    expect(mcpServerCommand(`[mcp_servers.docs]\ncommand = "docs"\n\n${block}`)).toBe(
      "/home/dev/.tempa/codex-mcp.sh",
    );
    expect(mcpServerCommand("[mcp_servers.docs]\ncommand = 'docs'\n")).toBeUndefined();
  });

  it("warns without the block, fails on a missing command, warns on the install-cli wrapper, else passes", () => {
    const ctx = codexMachine();
    expect(codexMcpCheck(ctx)).toMatchObject({
      status: "warn",
      fix: expect.stringContaining("tempa sync --harness codex"),
    });
    const script = join(ctx.home, ".tempa/codex-mcp.sh");
    config(ctx, `${mcpServer([script]).text}\n`);
    expect(codexMcpCheck(ctx)).toMatchObject({ status: "fail" });
    write(script, "#!/bin/sh\n# tempa: managed by Tempa\n", 0o755);
    expect(codexMcpCheck(ctx)).toEqual({
      name: "Codex MCP server",
      status: "pass",
      detail: `runs ${script}`,
    });
    const wrapper = join(ctx.env.PATH as string, "tempa");
    write(
      wrapper,
      "#!/bin/sh\n# Installed by /tempa:install-cli: runs the tempa CLI of the newest plugin\n",
      0o755,
    );
    config(ctx, `${mcpServer(["tempa"]).text}\n`);
    expect(codexMcpCheck(ctx)).toMatchObject({
      status: "warn",
      detail: "tempa runs whichever plugin's CLI ran last, which may not know mcp --harness codex",
    });
  });

  it("runs with the other Codex checks once the plugin is installed", async () => {
    const ctx = codexMachine();
    write(join(ctx.env.PATH as string, "codex"), "#!/bin/sh\n", 0o755);
    write(join(ctx.home, ".codex/plugins/cache/devleaps/tempa/0.1.4/bin/tempa-launch"), "#!/bin/sh\n", 0o755);
    const exec: ExecFn = async () => ({ code: 0, stdout: "0.1.4\n", stderr: "" });
    const results: CheckResult[] = await runChecks(ctx, { exec, repoDir: tempDir() });
    const names = results.map((r) => r.name);
    expect(names).toContain("Codex hook trust");
    expect(names).toContain("Codex MCP server");
  });
});
