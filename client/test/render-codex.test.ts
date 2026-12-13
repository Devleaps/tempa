// The Codex renderer (TEMPA-144): standards packed into AGENTS.md within the size cap, skills and commands in
// `.agents/skills`, agents as TOML in `.codex/agents`, all kept out of git.
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";

import type { Asset, Profile } from "../src/generated/index.js";
import { gitInfo } from "../src/git.js";
import { applyRender, checkDrift, readManifest } from "../src/render/apply.js";
import { claudeCodeRenderer } from "../src/render/claude-code.js";
import {
  AGENTS_MD_BUDGET_BYTES,
  CODEX_CONFIG,
  agentName,
  agentToml,
  codexMcpRequirements,
  codexRenderer,
  mcpServer,
  tomlString,
} from "../src/render/codex.js";
import { committedAgentsMd } from "../src/render/index.js";
import { tempDir } from "./helpers.js";
import { SIGNED_EXAMPLE, gitRepo } from "./profiles.js";

const why = { node: "devleaps", mode: "extendable" as const, version: "v1" };
const locked = { ...why, mode: "locked" as const };

function asset(name: string, content: string, extra: Partial<Asset> = {}): Asset {
  return { name, content, content_hash: `sha256:${name}`, why, ...extra };
}

const FIRST: Profile = {
  ...SIGNED_EXAMPLE,
  version: "golden-1",
  standards: [
    ...SIGNED_EXAMPLE.standards,
    asset("security", "---\npaths: src/**\n---\n# Security\n\nNo secrets.", {
      description: "Security basics",
      why: locked,
    }),
    asset("windows", "Line one\r\nLine two\r\n"),
    asset("Bad Name", "skipped"),
  ],
  skills: [
    ...SIGNED_EXAMPLE.skills,
    asset("release", "Release steps.", {
      description: "Cut a release: tag, notes",
      files: { "scripts/release.sh": "#!/bin/sh\necho release\n", "../escape.md": "nope" },
    }),
  ],
  commands: [
    asset(
      "review",
      "---\nallowed-tools: Bash(git diff:*)\ndescription: Review\n---\nReview the diff for $ARGUMENTS.\n",
    ),
    asset("release", "Clashes with the skill."),
  ],
  agents: [
    asset("reviewer", "Review code.", { description: "Reviews: code" }),
    asset(
      "test-planner",
      "---\nname: test-planner\ndescription: Plans tests\ntools: Read, Grep\nmodel: sonnet\n---\nPlan the tests.\n",
    ),
  ],
  permissions: { allow: ["Bash(make test)"], ask: [], deny: [] },
};

const SECOND: Profile = {
  ...FIRST,
  version: "golden-2",
  standards: FIRST.standards.filter((s) => s.name !== "windows"),
  skills: SIGNED_EXAMPLE.skills,
  commands: [],
  agents: [asset("reviewer", "Review code, carefully.", { description: "Reviews: code" })],
  permissions: { allow: [], ask: [], deny: [] },
};

function git(dir: string, ...args: string[]): string {
  return execFileSync("git", ["-C", dir, ...args], { encoding: "utf8" });
}

function write(path: string, text: string) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
}

function walk(root: string, dir: string, out: string[]): string[] {
  if (!existsSync(dir)) return out;
  if (!statSync(dir).isDirectory()) {
    out.push(relative(root, dir).split(sep).join("/"));
    return out;
  }
  for (const name of readdirSync(dir).sort()) walk(root, join(dir, name), out);
  return out;
}

function snapshot(dir: string, excludePath: string): string {
  const paths = ["AGENTS.md", "AGENTS.override.md", ".agents", ".codex"].flatMap((p) =>
    walk(dir, join(dir, p), []),
  );
  const parts = paths.map((path) => `=== ${path}\n${readFileSync(join(dir, path), "utf8")}`);
  parts.push(`=== .git/info/exclude\n${existsSync(excludePath) ? readFileSync(excludePath, "utf8") : ""}`);
  return `${parts.join("\n")}\n`;
}

function repo(): { dir: string; info: NonNullable<ReturnType<typeof gitInfo>> } {
  const dir = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  write(join(dir, "README.md"), "# bridge\n");
  git(dir, "add", ".");
  git(dir, "commit", "-q", "-m", "init");
  write(join(dir, ".git/info/exclude"), "*.swp\n");
  const info = gitInfo(dir);
  if (!info) throw new Error("not a repo");
  return { dir, info };
}

describe("TOML for Codex", () => {
  it("writes text as a literal string where it can, else as a basic string", () => {
    expect(tomlString("Reviews: code")).toBe("'Reviews: code'");
    expect(tomlString("it's")).toBe('"it\'s"');
    expect(tomlString("Plan.\n", true)).toBe("'''\nPlan.\n'''");
    expect(tomlString("a ''' b", true)).toBe("\"a ''' b\"");
    expect(tomlString("bell\u0007")).toBe('"bell\\u0007"');
  });

  it("names agents in snake_case and drops Claude Code's frontmatter", () => {
    expect(agentName("test-planner")).toBe("tempa_test_planner");
    const { content, dropped } = agentToml(FIRST.agents[1] as Asset, "v");
    expect(dropped).toEqual(["tools", "model"]);
    expect(content.split("\n").slice(1)).toEqual([
      "name = 'tempa_test_planner'",
      "description = 'Plans tests'",
      "developer_instructions = '''",
      "Plan the tests.",
      "'''",
      "",
    ]);
    expect(content).toMatch(/^# tempa: managed by Tempa, profile v/);
  });
});

describe("the Codex render plan", () => {
  it("puts every asset kind where Codex reads it and reports what it left out", () => {
    const plan = codexRenderer.plan(FIRST);
    expect(plan.harness).toBe("codex");
    expect(plan.settings).toEqual([]);
    expect(plan.files.map((f) => f.path).sort()).toEqual(
      [
        "AGENTS.md",
        ...SIGNED_EXAMPLE.skills.flatMap((s) => [
          `.agents/skills/tempa-${s.name}/SKILL.md`,
          ...Object.keys(s.files ?? {}).map((f) => `.agents/skills/tempa-${s.name}/${f}`),
        ]),
        ".agents/skills/tempa-release/SKILL.md",
        ".agents/skills/tempa-release/scripts/release.sh",
        ".agents/skills/tempa-review/SKILL.md",
        ".codex/agents/tempa-reviewer.toml",
        ".codex/agents/tempa-test-planner.toml",
      ].sort(),
    );
    expect(plan.skipped).toEqual([
      { asset: "Bad Name", reason: "invalid name" },
      { asset: "release", reason: "unsafe file path ../escape.md" },
      { asset: "review", reason: "as a skill without allowed-tools" },
      { asset: "release", reason: "a skill has the same name; command not rendered" },
      { asset: "test-planner", reason: "as a Codex agent without tools, model" },
      {
        asset: "permissions",
        reason: "allow rules are left to Codex's approval settings; Tempa's hook applies the policies",
      },
    ]);
  });

  it("puts locked standards first in AGENTS.md", () => {
    const agents = codexRenderer.plan(FIRST).files.find((f) => f.path === "AGENTS.md")?.content ?? "";
    expect(agents).toMatch(/^<!-- tempa: managed by Tempa, profile golden-1/);
    const security = agents.indexOf("## security (locked)");
    expect(security).toBeGreaterThan(0);
    for (const s of SIGNED_EXAMPLE.standards)
      expect(agents.indexOf(`## ${s.name}`)).toBeGreaterThan(security);
  });

  it("summarises what does not fit Tempa's share of Codex's 32 KiB, with the full text next to it", () => {
    const big = (name: string, mode: "locked" | "extendable") =>
      asset(name, `# ${name}\n\n${"Write tests first. ".repeat(500)}\n`, { why: { ...why, mode } });
    const profile = {
      ...FIRST,
      standards: [big("one", "extendable"), big("two", "locked"), big("three", "extendable")],
    };
    const plan = codexRenderer.plan(profile);
    const agents = plan.files.find((f) => f.path === "AGENTS.md")?.content ?? "";
    expect(Buffer.byteLength(agents)).toBeLessThanOrEqual(AGENTS_MD_BUDGET_BYTES);
    expect(agents).toContain("## two (locked)");
    expect(agents).toContain("- `three`: three Full text: `.codex/tempa-standards/three.md`");
    expect(plan.files.find((f) => f.path === ".codex/tempa-standards/three.md")?.content).toContain(
      "Write tests first.",
    );
    expect(plan.files.some((f) => f.path === ".codex/tempa-standards/two.md")).toBe(false);
  });

  it("writes AGENTS.override.md with the repo's committed AGENTS.md first", () => {
    const plan = codexRenderer.plan(FIRST, { committedAgentsMd: "# Bridge\n\nUse pnpm.\n" });
    expect(plan.files.some((f) => f.path === "AGENTS.md")).toBe(false);
    const override = plan.files.find((f) => f.path === "AGENTS.override.md")?.content ?? "";
    expect(override.startsWith("# Bridge\n\nUse pnpm.\n\n<!-- tempa: managed by Tempa")).toBe(true);
    expect(override).toContain("# Company standards (Tempa)");
    expect(plan.skipped).toContainEqual({
      asset: "standards",
      reason: "the repo commits AGENTS.md, so they are in AGENTS.override.md after its text",
    });
  });

  it("writes no AGENTS.md without standards", () => {
    const plan = codexRenderer.plan({ ...FIRST, standards: [] }, { committedAgentsMd: "# Bridge\n" });
    expect(plan.files.filter((f) => f.path.startsWith("AGENTS"))).toEqual([]);
  });
});

describe("Codex's MCP server (TEMPA-146)", () => {
  const argv = ["/usr/local/bin/node", "/opt/tempa/tempa.mjs"];

  it("is a block in ~/.codex/config.toml that runs tempa mcp --harness codex", () => {
    const [merge] = codexRenderer.plan(FIRST, { cliArgv: argv }).settings;
    expect(merge).toEqual(mcpServer(argv));
    expect(merge).toMatchObject({ format: "block", path: CODEX_CONFIG, target: "user", comment: "#" });
    expect(mcpServer(argv).text).toBe(
      [
        "[mcp_servers.tempa]",
        "command = '/usr/local/bin/node'",
        "args = ['/opt/tempa/tempa.mjs', 'mcp', '--harness', 'codex']",
      ].join("\n"),
    );
    expect(codexRenderer.plan(FIRST).settings).toEqual([]);
  });

  it("runs the tempa on the PATH when there is one, so an administrator can allowlist it by command", () => {
    const [merge] = codexRenderer.plan(FIRST, { cliArgv: argv, tempaPath: "/usr/local/bin/tempa" }).settings;
    expect(merge).toEqual(mcpServer(["/usr/local/bin/tempa"]));
  });

  it("is merged next to the developer's own settings, the same from every repo", () => {
    const home = tempDir();
    write(
      join(home, ".codex/config.toml"),
      'model = "gpt-5-codex"\n\n[mcp_servers.docs]\ncommand = "docs"\n',
    );
    const user = { root: home, manifestPath: join(home, ".tempa/user-manifest-codex.json") };
    const first = repo();
    applyRender(first.info, codexRenderer.plan(FIRST, { cliArgv: argv }), { user });
    const config = readFileSync(join(home, ".codex/config.toml"), "utf8");
    expect(config).toContain('model = "gpt-5-codex"\n\n[mcp_servers.docs]\ncommand = "docs"\n');
    expect(config).toContain("# >>> tempa");
    expect(config).toContain("[mcp_servers.tempa]");
    const second = repo();
    applyRender(second.info, codexRenderer.plan(SECOND, { cliArgv: argv }), { user });
    expect(readFileSync(join(home, ".codex/config.toml"), "utf8")).toBe(config);
  });

  it("is allowlisted in requirements.toml by name and command", () => {
    expect(codexMcpRequirements("/usr/local/bin/tempa")).toBe(
      [
        "# Tempa's MCP server, by name and command. Other servers need their own entry; an empty",
        "# [mcp_servers] table would disable every server.",
        "[mcp_servers.tempa]",
        "identity = { command = '/usr/local/bin/tempa' }",
        "",
      ].join("\n"),
    );
  });
});

describe("Codex rendering (golden)", () => {
  it("writes exactly the recorded files across two syncs, next to Claude Code's, and keeps git clean", async () => {
    const { dir, info } = repo();
    applyRender(info, claudeCodeRenderer.plan(FIRST));
    const first = applyRender(info, codexRenderer.plan(FIRST));
    expect(first.conflicts).toEqual([]);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/codex-first.txt");

    const second = applyRender(info, codexRenderer.plan(SECOND));
    expect(second.conflicts).toEqual([]);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/codex-second.txt");
    expect(git(dir, "status", "--porcelain", "--untracked-files=all")).toBe("");
    expect(readManifest(info)?.harness).toBe("claude-code");
    expect(readManifest(info, "codex")?.profile_version).toBe("golden-2");
    expect(checkDrift(info).modified).toEqual([]);
  });

  it("never overwrites a committed AGENTS.md, and reads it for the override", () => {
    const { dir, info } = repo();
    write(join(dir, "AGENTS.md"), "# Bridge\n\nUse pnpm.\n");
    git(dir, "add", "AGENTS.md");
    git(dir, "commit", "-q", "-m", "agents");
    const committed = committedAgentsMd(dir);
    expect(committed).toBe("# Bridge\n\nUse pnpm.\n");
    const report = applyRender(info, codexRenderer.plan(FIRST, { committedAgentsMd: committed as string }));
    expect(report.conflicts).toEqual([]);
    expect(readFileSync(join(dir, "AGENTS.md"), "utf8")).toBe("# Bridge\n\nUse pnpm.\n");
    expect(readFileSync(join(dir, "AGENTS.override.md"), "utf8")).toContain("Use pnpm.");
    expect(git(dir, "status", "--porcelain", "--untracked-files=all")).toBe("");
  });

  it("leaves alone an AGENTS.md the developer wrote and did not commit", () => {
    const { dir, info } = repo();
    write(join(dir, "AGENTS.md"), "my own notes\n");
    const report = applyRender(info, codexRenderer.plan(FIRST));
    expect(report.conflicts.map((c) => c.path)).toEqual(["AGENTS.md"]);
    expect(readFileSync(join(dir, "AGENTS.md"), "utf8")).toBe("my own notes\n");
  });
});
