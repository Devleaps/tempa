import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { harnessIds } from "../src/harness/registry.js";
import {
  CLAUDE_CODE_TOOLS,
  CODEX_TOOLS,
  COPILOT_TOOLS,
  GEMINI_CLI_TOOLS,
  TOOL_KINDS,
  TOOL_TABLES,
  commandLine,
  isReadOnly,
  normaliseTool,
  parseMcpName,
  toolKindTable,
} from "../src/harness/tools.js";
import type { ToolTable } from "../src/harness/tools.js";
import { checkMcp, offlineDecision } from "../src/hook/rules.js";
import { SIGNED_EXAMPLE, makeProfile } from "./profiles.js";

const schema = JSON.parse(readFileSync(new URL("../../schema/event.json", import.meta.url), "utf8")) as {
  $defs: { ToolKind: { enum: string[] } };
};

const kindOf = (table: ToolTable, name: string) => normaliseTool(table, name, {}).kind;

describe("tool vocabulary", () => {
  it("has the kinds of the event schema", () => {
    expect([...TOOL_KINDS]).toEqual(schema.$defs.ToolKind.enum);
  });

  it("has a tool table for every harness", () => {
    expect(Object.keys(TOOL_TABLES).sort()).toEqual([...harnessIds()].sort());
    for (const id of harnessIds()) expect(TOOL_TABLES[id].harness).toBe(id);
  });

  it("maps only to known kinds, marks only names it maps as unverified", () => {
    for (const table of Object.values(TOOL_TABLES)) {
      for (const kind of Object.values(table.tools)) expect(TOOL_KINDS).toContain(kind);
      for (const name of [...table.unverified, ...table.sessionTools])
        expect(table.tools).toHaveProperty(name);
      for (const name of table.sessionTools) expect(table.tools[name]).toBe("other");
    }
  });

  it("is documented in docs/harnesses.md exactly as in the code", () => {
    const doc = readFileSync(new URL("../../docs/harnesses.md", import.meta.url), "utf8");
    expect(doc).toContain(toolKindTable());
  });
});

describe("Claude Code tool names", () => {
  it.each([
    ["Bash", "shell"],
    ["Read", "read"],
    ["NotebookRead", "read"],
    ["Write", "write"],
    ["Edit", "edit"],
    ["MultiEdit", "edit"],
    ["NotebookEdit", "edit"],
    ["Glob", "search"],
    ["Grep", "search"],
    ["LS", "search"],
    ["WebFetch", "fetch"],
    ["WebSearch", "fetch"],
    ["Task", "agent"],
    ["Agent", "agent"],
    ["TodoWrite", "other"],
    ["BashOutput", "other"],
    ["KillShell", "other"],
    ["Frobnicate", "other"],
    ["mcp__github__create_issue", "mcp"],
  ])("%s is %s", (name, kind) => {
    expect(kindOf(CLAUDE_CODE_TOOLS, name)).toBe(kind);
  });

  it("keeps the fast path's read-only tools (Read, Glob, Grep, LS, NotebookRead, TodoWrite)", () => {
    const readOnly = (name: string) =>
      isReadOnly(CLAUDE_CODE_TOOLS, normaliseTool(CLAUDE_CODE_TOOLS, name, {}));
    for (const name of ["Read", "Glob", "Grep", "LS", "NotebookRead", "TodoWrite"])
      expect(readOnly(name), name).toBe(true);
    for (const name of ["Bash", "Write", "Edit", "WebFetch", "Task", "BashOutput", "mcp__tempa__a__b"])
      expect(readOnly(name), name).toBe(false);
  });

  it("leaves a Bash input exactly as sent", () => {
    const input = { command: "git status", description: "Status" };
    expect(normaliseTool(CLAUDE_CODE_TOOLS, "Bash", input)).toEqual({ name: "Bash", kind: "shell", input });
  });

  it.each([
    ["mcp__tempa__company-docs__search", { server: "tempa", endpoint: "company-docs", tool: "search" }],
    [
      "mcp__plugin_tempa_tempa__company-docs__search",
      { server: "plugin_tempa_tempa", endpoint: "company-docs", tool: "search" },
    ],
    ["mcp__tempa__work_item", { server: "tempa", endpoint: null, tool: "work_item" }],
    ["mcp__tempa__crm__deals__list", { server: "tempa", endpoint: "crm", tool: "deals__list" }],
    ["mcp__github__create_issue", { server: "github", endpoint: null, tool: "create_issue" }],
    ["mcp__plugin_other_tempa__x__y", { server: "plugin_other_tempa", endpoint: null, tool: "x__y" }],
  ])("parses %s", (name, mcp) => {
    expect(parseMcpName(CLAUDE_CODE_TOOLS, name)).toEqual(mcp);
    expect(normaliseTool(CLAUDE_CODE_TOOLS, name, {})).toEqual({ name, kind: "mcp", mcp, input: {} });
  });

  it("does not take a non-MCP name for MCP", () => {
    expect(parseMcpName(CLAUDE_CODE_TOOLS, "Bash")).toBeUndefined();
    expect(parseMcpName(CLAUDE_CODE_TOOLS, "mcp__tempa")).toBeUndefined();
    expect(normaliseTool(CLAUDE_CODE_TOOLS, "Bash", {}).mcp).toBeUndefined();
  });
});

describe("Codex tool names (research, not wired yet)", () => {
  it.each([
    ["Bash", "shell"],
    ["exec_command", "shell"],
    ["shell", "shell"],
    ["apply_patch", "edit"],
    ["update_plan", "other"],
    ["web_search", "fetch"],
    ["mcp__fs__read", "mcp"],
  ])("%s is %s", (name, kind) => {
    expect(kindOf(CODEX_TOOLS, name)).toBe(kind);
  });

  it("normalises exec_command's cmd into command", () => {
    const tool = normaliseTool(CODEX_TOOLS, "exec_command", { cmd: "git push --force", workdir: "/w" });
    expect(tool).toEqual({
      name: "exec_command",
      kind: "shell",
      input: { cmd: "git push --force", workdir: "/w", command: "git push --force" },
    });
  });

  it("joins the shell tool's argv into one command line", () => {
    expect(
      normaliseTool(CODEX_TOOLS, "shell", { command: ["bash", "-lc", "rm -rf build"] }).input.command,
    ).toBe("rm -rf build");
    expect(
      normaliseTool(CODEX_TOOLS, "shell", { command: ["git", "commit", "-m", "a b"] }).input.command,
    ).toBe("git commit -m 'a b'");
  });

  it("keeps apply_patch's command (the patch) as it is", () => {
    const input = { command: "*** Begin Patch\n*** End Patch" };
    expect(normaliseTool(CODEX_TOOLS, "apply_patch", input).input).toBe(input);
  });

  it("parses MCP names like Claude Code", () => {
    expect(parseMcpName(CODEX_TOOLS, "mcp__tempa__company-docs__search")).toEqual({
      server: "tempa",
      endpoint: "company-docs",
      tool: "search",
    });
  });

  it("treats update_plan as session-only", () => {
    expect(isReadOnly(CODEX_TOOLS, normaliseTool(CODEX_TOOLS, "update_plan", {}))).toBe(true);
  });
});

describe("Gemini CLI tool names (research, not wired yet)", () => {
  it.each([
    ["run_shell_command", "shell"],
    ["read_file", "read"],
    ["read_many_files", "read"],
    ["write_file", "write"],
    ["replace", "edit"],
    ["glob", "search"],
    ["grep_search", "search"],
    ["search_file_content", "search"],
    ["list_directory", "search"],
    ["web_fetch", "fetch"],
    ["google_web_search", "fetch"],
    ["write_todos", "other"],
    ["mcp_github_create_issue", "mcp"],
  ])("%s is %s", (name, kind) => {
    expect(kindOf(GEMINI_CLI_TOOLS, name)).toBe(kind);
  });

  it("keeps run_shell_command's command", () => {
    expect(normaliseTool(GEMINI_CLI_TOOLS, "run_shell_command", { command: "sudo ls" }).input).toEqual({
      command: "sudo ls",
    });
  });

  it("parses mcp_<server>_<tool>, with the tempa proxy's endpoint", () => {
    expect(parseMcpName(GEMINI_CLI_TOOLS, "mcp_tempa_company-docs__search")).toEqual({
      server: "tempa",
      endpoint: "company-docs",
      tool: "search",
    });
    expect(parseMcpName(GEMINI_CLI_TOOLS, "mcp_tempa_work_item")).toEqual({
      server: "tempa",
      endpoint: null,
      tool: "work_item",
    });
    expect(parseMcpName(GEMINI_CLI_TOOLS, "mcp_github_create_issue")).toEqual({
      server: "github",
      endpoint: null,
      tool: "create_issue",
    });
    expect(parseMcpName(GEMINI_CLI_TOOLS, "list_mcp_resources")).toBeUndefined();
  });
});

describe("GitHub Copilot tool names (the hook adapter's, TEMPA-160)", () => {
  it.each([
    ["bash", "shell"],
    ["powershell", "shell"],
    ["view", "read"],
    ["create", "write"],
    ["edit", "edit"],
    ["glob", "search"],
    ["grep", "search"],
    ["web_fetch", "fetch"],
    ["task", "agent"],
    ["ask_user", "other"],
    // Offered by the Copilot CLI 1.0.105 (TEMPA-167)
    ["read_bash", "other"],
    ["list_bash", "other"],
    ["stop_bash", "other"],
    ["write_agent", "agent"],
    ["run_dynamic_workflow", "agent"],
    ["skill", "other"],
    ["sql", "other"],
  ])("%s is %s", (name, kind) => {
    expect(kindOf(COPILOT_TOOLS, name)).toBe(kind);
  });

  it("treats the CLI's session tools as read-only, not a shell it can stop (TEMPA-167)", () => {
    expect(COPILOT_TOOLS.sessionTools).toEqual(
      expect.arrayContaining(["read_bash", "list_bash", "skill", "sql", "read_agent", "list_agents"]),
    );
    expect(COPILOT_TOOLS.sessionTools).not.toContain("stop_bash");
    // Confirmed by a recording, so no longer marked; names the recording did not show stay unverified.
    expect(COPILOT_TOOLS.unverified).toEqual(["powershell", "web_fetch", "ask_user"]);
  });

  // Recorded from the Copilot CLI 1.0.105 (TEMPA-167): `<server>-<tool>`; `<server>/<tool>` and
  // `mcp__<server>__<tool>` are still read.
  it.each([
    ["tempa-company-docs__search", { server: "tempa", endpoint: "company-docs", tool: "search" }],
    ["tempa-work_item", { server: "tempa", endpoint: null, tool: "work_item" }],
    ["github-mcp-server-create_issue", { server: "github-mcp-server", endpoint: null, tool: "create_issue" }],
    ["github-create_issue", { server: "github", endpoint: null, tool: "create_issue" }],
    ["tempa/company-docs__search", { server: "tempa", endpoint: "company-docs", tool: "search" }],
    ["mcp__tempa__company-docs__search", { server: "tempa", endpoint: "company-docs", tool: "search" }],
  ])("parses the MCP name %s", (name, mcp) => {
    expect(COPILOT_TOOLS.mcpNamingUnverified).toBeFalsy();
    expect(normaliseTool(COPILOT_TOOLS, name, {})).toEqual({ name, kind: "mcp", mcp, input: {} });
  });

  it("never takes its own tools, or a name without a separator, for MCP", () => {
    for (const name of ["bash", "web_fetch", "ask_user", "read_bash", "report_intent", "tempa-", "-x"])
      expect(parseMcpName(COPILOT_TOOLS, name)).toBeUndefined();
  });
});

describe("local rules on kinds", () => {
  const profile = makeProfile(Date.now(), {
    mcp: [{ name: "company-docs", url: "https://mcp", tools: ["search"], why: SIGNED_EXAMPLE.mcp[0]!.why }],
    offline: { allow_tools: [], default_decision: "deny" },
  });

  it("applies one MCP rule to Claude Code and Gemini names alike", () => {
    for (const [table, allowed, blocked] of [
      [CLAUDE_CODE_TOOLS, "mcp__tempa__company-docs__search", "mcp__tempa__company-docs__delete"],
      [GEMINI_CLI_TOOLS, "mcp_tempa_company-docs__search", "mcp_tempa_company-docs__delete"],
      [COPILOT_TOOLS, "tempa-company-docs__search", "tempa-company-docs__delete"],
    ] as const) {
      expect(checkMcp(normaliseTool(table, allowed, {}).mcp, profile)).toBeUndefined();
      expect(checkMcp(normaliseTool(table, blocked, {}).mcp, profile)?.reason).toContain(
        "not on your profile",
      );
    }
    expect(
      checkMcp(normaliseTool(GEMINI_CLI_TOOLS, "mcp_github_create_issue", {}).mcp, profile)?.reason,
    ).toContain("MCP server 'github'");
  });

  it("allows read-only kinds offline for any harness", () => {
    expect(
      offlineDecision(profile, normaliseTool(GEMINI_CLI_TOOLS, "read_file", {}), GEMINI_CLI_TOOLS).decision,
    ).toBe("allow");
    expect(offlineDecision(profile, normaliseTool(COPILOT_TOOLS, "grep", {}), COPILOT_TOOLS).decision).toBe(
      "allow",
    );
    expect(offlineDecision(profile, normaliseTool(COPILOT_TOOLS, "bash", {}), COPILOT_TOOLS).decision).toBe(
      "deny",
    );
    // Profiles name Claude Code's tools: Copilot's matches through claudeCodeNames.
    const bashAllowed = makeProfile(Date.now(), {
      offline: { allow_tools: ["Bash"], default_decision: "deny" },
    });
    expect(
      offlineDecision(bashAllowed, normaliseTool(COPILOT_TOOLS, "bash", {}), COPILOT_TOOLS).decision,
    ).toBe("allow");
    expect(
      offlineDecision(bashAllowed, normaliseTool(COPILOT_TOOLS, "powershell", {}), COPILOT_TOOLS).decision,
    ).toBe("deny");
    expect(offlineDecision(profile, normaliseTool(CLAUDE_CODE_TOOLS, "NotebookRead", {})).decision).toBe(
      "allow",
    );
  });
});

describe("commandLine", () => {
  it.each([
    ["git status", "git status"],
    [["sh", "-c", "ls | wc -l"], "ls | wc -l"],
    [["/bin/zsh", "-lc", "make"], "make"],
    [["echo", "it's"], "echo 'it'\\''s'"],
    [["ls"], "ls"],
    [[], undefined],
    [42, undefined],
    [["ls", 1], undefined],
  ])("%j → %j", (value, expected) => {
    expect(commandLine(value)).toBe(expected);
  });
});
