// The Antigravity renderer (TEMPA-180): standards as rules with a trigger in `.agents/rules`, skills and commands as
// skills in `.agents/skills`, agents in `.agents/agents`, all kept out of git, and nothing twice next to the files
// Codex and the Gemini CLI render (Antigravity reads `.agents/skills`, `AGENTS.md` and `GEMINI.md` too).
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";

import type { Asset, Profile } from "../src/generated/index.js";
import { gitInfo } from "../src/git.js";
import { ANTIGRAVITY_TOOLS } from "../src/harness/tools.js";
import {
  ANTIGRAVITY_RULE_MAX_BYTES,
  agentMarkdown,
  antigravityRenderer,
  ruleMarkdown,
  sharedStandards,
} from "../src/render/antigravity.js";
import { applyRender, checkDrift, readManifest } from "../src/render/apply.js";
import { claudeCodeRenderer } from "../src/render/claude-code.js";
import { codexRenderer } from "../src/render/codex.js";
import { geminiRenderer } from "../src/render/gemini.js";
import { renderProfile, renderSession } from "../src/render/index.js";
import { splitFrontmatter } from "../src/render/markdown.js";
import { repoContext } from "../src/sync.js";
import { tempDir, testContext } from "./helpers.js";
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
    asset("python", '---\npaths:\n  - "**/*.py"\n  - pyproject.toml\n---\n# Python\n\nUse uv.', {
      description: "Python: uv, ruff",
    }),
    asset("Bad Name", "skipped"),
  ],
  skills: [
    ...SIGNED_EXAMPLE.skills,
    asset("release", "Release steps.", {
      description: "Cut a release: tag, notes",
      files: { "scripts/release.sh": "#!/bin/sh\necho release\n" },
    }),
  ],
  commands: [
    asset(
      "review",
      "---\nallowed-tools: Bash(git diff:*)\ndescription: Review\nargument-hint: <branch>\n---\nReview the diff for $ARGUMENTS.\n",
    ),
    asset("release", "Clashes with the skill."),
  ],
  agents: [
    asset("reviewer", "Review code.", { description: "Reviews: code" }),
    asset(
      "test-planner",
      "---\nname: test-planner\ndescription: Plans tests\ntools: Read, Grep, Bash, TodoWrite, mcp__tempa__company-docs__search\nmodel: sonnet\n---\nPlan the tests.\n",
    ),
  ],
  permissions: { allow: ["Bash(make test)"], ask: [], deny: [] },
};

const SECOND: Profile = {
  ...FIRST,
  version: "golden-2",
  standards: FIRST.standards.filter((s) => s.name !== "security"),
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
  const parts = walk(dir, join(dir, ".agents"), []).map(
    (path) => `=== ${path}\n${readFileSync(join(dir, path), "utf8")}`,
  );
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

const frontmatterOf = (content: string) => splitFrontmatter(content).frontmatter ?? [];

describe("Antigravity rules", () => {
  it("gives every rule frontmatter: always on without paths or when locked, else a glob trigger", () => {
    const [security, python] = FIRST.standards.slice(-3) as [Asset, Asset];
    expect(frontmatterOf(ruleMarkdown(security, "v").content)).toEqual([
      "trigger: always_on",
      "description: Security basics",
    ]);
    expect(frontmatterOf(ruleMarkdown(python, "v").content)).toEqual([
      "trigger: glob",
      'description: "Python: uv, ruff"',
      'globs: "**/*.py,pyproject.toml"',
    ]);
    const plain = ruleMarkdown(asset("plain", "# Plain\n\nText."), "v").content;
    expect(frontmatterOf(plain)).toEqual(["trigger: always_on", "description: plain"]);
    expect(plain).toContain("<!-- tempa: managed by Tempa, profile v");
    expect(plain).not.toContain("paths:");
  });

  it("summarises a standard over Antigravity's per-file limit and keeps its full text beside it", () => {
    const big = asset("big", `---\npaths: src/**\n---\n# Big\n\n${"All the rules. ".repeat(2000)}`, {
      description: "A long standard",
    });
    const { content, fullTextPath } = ruleMarkdown(big, "v");
    expect(fullTextPath).toBe(".agents/tempa-standards/big.md");
    expect(Buffer.byteLength(content, "utf8")).toBeLessThanOrEqual(ANTIGRAVITY_RULE_MAX_BYTES);
    expect(frontmatterOf(content)[0]).toBe("trigger: glob");
    expect(content).toContain("Full text: `.agents/tempa-standards/big.md`");

    const plan = antigravityRenderer.plan({ ...FIRST, standards: [big] });
    const full = plan.files.find((f) => f.path === ".agents/tempa-standards/big.md")?.content ?? "";
    expect(full).toContain("All the rules. ".repeat(2000).trim());
    expect(plan.skipped).toContainEqual({
      asset: "big",
      reason: `over Antigravity's ${ANTIGRAVITY_RULE_MAX_BYTES} bytes per rule: summarised, full text in .agents/tempa-standards/big.md`,
    });
  });
});

describe("Antigravity agents", () => {
  it("carries only tool names Antigravity knows, as a subagent, without Claude-only keys", () => {
    const { content, dropped, droppedTools } = agentMarkdown(FIRST.agents[1] as Asset, "v");
    expect(dropped).toEqual(["model"]);
    expect(droppedTools).toEqual(["TodoWrite", "mcp__tempa__company-docs__search"]);
    const lines = frontmatterOf(content);
    expect(lines).toContain("name: tempa-test-planner");
    expect(lines).toContain('tools: ["view_file","grep_search","run_command"]');
    expect(lines).toContain("subagent: true");
    expect(lines).toContain("mainAgent: false");
    expect(content).not.toContain("model:");
    const known = new Set(Object.keys(ANTIGRAVITY_TOOLS.tools));
    const tools = JSON.parse(lines.find((l) => l.startsWith("tools:"))?.slice(6) ?? "[]") as string[];
    expect(tools.every((t) => known.has(t))).toBe(true);
  });

  it("writes an empty tool list, not none, when no tool has an Antigravity name", () => {
    const only = asset("mcp-only", "---\ntools: mcp__tempa__x\n---\nBody.");
    expect(agentMarkdown(only, "v").content).toContain("tools: []");
  });
});

describe("the Antigravity render plan", () => {
  it("puts every asset kind where Antigravity reads it and reports what it left out", () => {
    const plan = antigravityRenderer.plan(FIRST);
    expect(plan.harness).toBe("antigravity");
    expect(plan.settings.map((s) => `${s.target}:${s.path}`)).toEqual([
      "user:.gemini/antigravity-cli/settings.json",
    ]);
    expect(plan.files.map((f) => f.path).sort()).toEqual(
      [
        ...[...SIGNED_EXAMPLE.standards.map((s) => s.name), "security", "python"].map(
          (n) => `.agents/rules/tempa-${n}.md`,
        ),
        ...SIGNED_EXAMPLE.skills.flatMap((s) => [
          `.agents/skills/tempa-${s.name}/SKILL.md`,
          ...Object.keys(s.files ?? {}).map((f) => `.agents/skills/tempa-${s.name}/${f}`),
        ]),
        ".agents/skills/tempa-release/SKILL.md",
        ".agents/skills/tempa-release/scripts/release.sh",
        ".agents/skills/tempa-review/SKILL.md",
        ".agents/agents/tempa-reviewer.md",
        ".agents/agents/tempa-test-planner.md",
      ].sort(),
    );
    expect(plan.skipped.map((s) => s.asset)).toEqual([
      "Bad Name",
      "review",
      "release",
      "test-planner",
      "test-planner",
      "permissions",
    ]);
    const review = plan.files.find((f) => f.path === ".agents/skills/tempa-review/SKILL.md")?.content;
    expect(frontmatterOf(review ?? "")).toContain("name: tempa-review");
  });

  it("leaves the standards to an AGENTS.md or GEMINI.md that Codex or Gemini rendered", () => {
    expect(sharedStandards(undefined)).toBeUndefined();
    expect(sharedStandards({ codexFiles: ["AGENTS.override.md"] })).toBeUndefined();
    expect(sharedStandards({ codexFiles: ["AGENTS.md"] })).toBe("Codex's AGENTS.md");
    expect(sharedStandards({ geminiFiles: ["GEMINI.md"] })).toBe("Gemini CLI's GEMINI.md");
    expect(sharedStandards({ geminiFiles: ["TEMPA.md"] })).toBeUndefined();
    const plan = antigravityRenderer.plan(FIRST, { geminiFiles: ["GEMINI.md"] });
    expect(plan.files.some((f) => f.path.startsWith(".agents/rules/"))).toBe(false);
    expect(plan.skipped).toContainEqual({
      asset: "standards",
      reason: "Antigravity reads them from Gemini CLI's GEMINI.md",
    });
  });

  it("leaves a skill Codex rendered in the same folder to Codex, and hands its files over", () => {
    const plan = antigravityRenderer.plan(FIRST, {
      codexFiles: [".agents/skills/tempa-release/SKILL.md", ".agents/skills/tempa-review/SKILL.md"],
    });
    expect(plan.files.some((f) => f.path.startsWith(".agents/skills/tempa-release/"))).toBe(false);
    expect(plan.files.some((f) => f.path.startsWith(".agents/skills/tempa-review/"))).toBe(false);
    expect(plan.handedOver).toEqual([
      ".agents/skills/tempa-release/SKILL.md",
      ".agents/skills/tempa-release/scripts/release.sh",
      ".agents/skills/tempa-review/SKILL.md",
    ]);
    expect(plan.skipped).toContainEqual({
      asset: "release",
      reason: "Antigravity reads Codex's .agents/skills/tempa-release/SKILL.md",
    });
  });
});

describe("Antigravity rendering (golden)", () => {
  it("writes exactly the recorded files across two syncs, next to Claude Code's, and keeps git clean", async () => {
    const { dir, info } = repo();
    const home = tempDir();
    const user = {
      user: { root: home, manifestPath: join(home, ".tempa", "user-manifest-antigravity.json") },
    };
    applyRender(info, claudeCodeRenderer.plan(FIRST));
    const first = applyRender(info, antigravityRenderer.plan(FIRST), user);
    expect(first.conflicts).toEqual([]);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/antigravity-first.txt");

    const second = applyRender(info, antigravityRenderer.plan(SECOND), user);
    expect(second.conflicts).toEqual([]);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/antigravity-second.txt");
    expect(git(dir, "status", "--porcelain", "--untracked-files=all")).toBe("");
    expect(readManifest(info, "antigravity")?.profile_version).toBe("golden-2");
    expect(checkDrift(info, "antigravity").modified).toEqual([]);
  });

  it("writes the shell ask and deny rules and Tempa's MCP server into the CLI's user settings (TEMPA-179, TEMPA-181)", () => {
    const { dir } = repo();
    const ctx = testContext();
    const settingsPath = join(ctx.home, ".gemini", "antigravity-cli", "settings.json");
    write(settingsPath, JSON.stringify({ permissions: { allow: ["command(ls)"] }, theme: "dark" }));
    const profile: Profile = {
      ...FIRST,
      permissions: { allow: ["Bash(make test)"], ask: ["Bash(git push:*)"], deny: ["Bash(rm -rf:*)"] },
    };
    const report = renderProfile(
      repoContext(dir),
      profile,
      undefined,
      antigravityRenderer,
      renderSession(ctx, "antigravity"),
    );
    expect(report?.conflicts).toEqual([]);
    expect(JSON.parse(readFileSync(settingsPath, "utf8"))).toEqual({
      permissions: {
        allow: ["command(ls)", "mcp(tempa_tempa/*)"],
        ask: ["command(git push)"],
        deny: ["command(rm -rf)"],
      },
      theme: "dark",
    });
    expect(git(dir, "status", "--porcelain", "--untracked-files=all")).toBe("");
  });

  it("shows each skill and standard once next to Codex's and Gemini's renders, whichever ran first", () => {
    const { dir, info } = repo();
    const ctx = testContext();
    const render = (r: typeof antigravityRenderer) =>
      renderProfile(repoContext(dir), FIRST, undefined, r, renderSession(ctx, r.id));

    // Antigravity first: it owns .agents/skills and its rules.
    expect(render(antigravityRenderer)?.conflicts).toEqual([]);
    expect(existsSync(join(dir, ".agents/rules/tempa-security.md"))).toBe(true);
    // Codex and Gemini next; Antigravity's next render leaves the shared files to them.
    expect(render(codexRenderer)?.conflicts).toEqual([]);
    expect(render(geminiRenderer)?.conflicts).toEqual([]);
    const skill = join(dir, ".agents/skills/tempa-release/SKILL.md");
    const codexSkill = readFileSync(skill, "utf8");
    const report = render(antigravityRenderer);
    expect(report?.conflicts).toEqual([]);
    expect(readFileSync(skill, "utf8")).toBe(codexSkill);
    expect(existsSync(join(dir, ".agents/skills/tempa-release/scripts/release.sh"))).toBe(true);
    expect(walk(dir, join(dir, ".agents/rules"), [])).toEqual([]);
    const mine = Object.keys(readManifest(info, "antigravity")?.files ?? {});
    expect(mine.filter((p) => p.startsWith(".agents/skills/") || p.startsWith(".agents/rules/"))).toEqual([]);
    expect(mine.some((p) => p.startsWith(".agents/agents/"))).toBe(true);
    expect(git(dir, "status", "--porcelain", "--untracked-files=all")).toBe("");
  });
});
