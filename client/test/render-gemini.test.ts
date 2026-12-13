// The Gemini CLI renderer (TEMPA-154): standards in the repo-root context file (GEMINI.md, or AGENTS.md or TEMPA.md
// through context.fileName), skills in `.gemini/skills`, commands as TOML in `.gemini/commands`, agents in
// `.gemini/agents`, all kept out of git.
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";

import type { Asset, Profile } from "../src/generated/index.js";
import { gitInfo } from "../src/git.js";
import { applyRender, checkDrift, readManifest } from "../src/render/apply.js";
import { claudeCodeRenderer } from "../src/render/claude-code.js";
import { codexRenderer } from "../src/render/codex.js";
import { agentMarkdown, commandToml, contextTarget, geminiRenderer } from "../src/render/gemini.js";
import { contextFileNames, renderProfile, renderSession } from "../src/render/index.js";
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
    asset("compare", "Compare $1 with $2."),
    asset("release", "Clashes with the skill."),
  ],
  agents: [
    asset("reviewer", "Review code.", { description: "Reviews: code" }),
    asset(
      "test-planner",
      "---\nname: test-planner\ndescription: Plans tests\ntools: Read, Grep, mcp__tempa__company-docs__search\nmodel: sonnet\n---\nPlan the tests.\n",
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
  const paths = ["GEMINI.md", "TEMPA.md", ".gemini"].flatMap((p) => walk(dir, join(dir, p), []));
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

describe("Gemini commands and agents", () => {
  it("turns a command into TOML with $ARGUMENTS as {{args}} and Claude-only frontmatter dropped", () => {
    const { content, dropped, notes } = commandToml(FIRST.commands[0] as Asset, "v");
    expect(dropped).toEqual(["allowed-tools"]);
    expect(notes).toEqual([]);
    expect(content.split("\n").slice(1)).toEqual([
      "description = 'Review'",
      "prompt = '''",
      "Arguments: <branch>.",
      "",
      "Review the diff for {{args}}.",
      "'''",
      "",
    ]);
    expect(content).toMatch(/^# tempa: managed by Tempa, profile v/);
  });

  it("keeps positional arguments as text with a note, since Gemini has none", () => {
    const { content, notes } = commandToml(FIRST.commands[1] as Asset, "v");
    expect(notes).toHaveLength(1);
    expect(content).toContain("The developer wrote: {{args}}");
    expect(content).toContain("Compare $1 with $2.");
  });

  it("maps an agent's Claude Code tools to Gemini's and leaves out what Gemini cannot name", () => {
    const { content, dropped, droppedTools } = agentMarkdown(FIRST.agents[1] as Asset, "v");
    expect(dropped).toEqual(["model"]);
    expect(droppedTools).toEqual(["mcp__tempa__company-docs__search"]);
    expect(content).toContain("name: tempa-test-planner");
    expect(content).toContain('tools: ["read_file","grep_search"]');
    expect(content).not.toContain("model:");
  });
});

describe("where the standards go", () => {
  it("is GEMINI.md by default, or the first name context.fileName sets that the repo does not commit", () => {
    expect(contextTarget(undefined)).toEqual({ path: "GEMINI.md" });
    expect(contextTarget({ geminiContextFileNames: ["AGENTS.md", "GEMINI.md"] })).toEqual({
      path: "AGENTS.md",
    });
    expect(
      contextTarget({ geminiContextFileNames: ["AGENTS.md", "GEMINI.md"], committedFiles: ["AGENTS.md"] }),
    ).toEqual({ path: "GEMINI.md" });
  });

  it("is Codex's AGENTS.md when Gemini reads it, so there is no second copy", () => {
    expect(contextTarget({ geminiContextFileNames: ["AGENTS.md"], codexFiles: ["AGENTS.md"] })).toEqual({
      reason: "Gemini reads them from Codex's AGENTS.md",
    });
  });

  it("is TEMPA.md, added to context.fileName, when the repo commits every name Gemini reads", () => {
    const plan = geminiRenderer.plan(FIRST, { committedFiles: ["GEMINI.md"] });
    expect(plan.files.some((f) => f.path === "TEMPA.md")).toBe(true);
    expect(plan.files.some((f) => f.path === "GEMINI.md")).toBe(false);
    expect(plan.settings).toEqual([
      {
        format: "json",
        path: ".gemini/settings.json",
        what: "the context file names",
        lists: [{ key: ["context", "fileName"], entries: ["GEMINI.md", "TEMPA.md"] }],
      },
    ]);
  });

  it("reads context.fileName as a name or a list", () => {
    const dir = tempDir();
    write(join(dir, "a.json"), JSON.stringify({ context: { fileName: "AGENTS.md" } }));
    write(join(dir, "b.json"), JSON.stringify({ context: { fileName: ["AGENTS.md", "GEMINI.md", 3] } }));
    write(join(dir, "c.json"), "{ not json");
    expect(contextFileNames(join(dir, "a.json"))).toEqual(["AGENTS.md"]);
    expect(contextFileNames(join(dir, "b.json"))).toEqual(["AGENTS.md", "GEMINI.md"]);
    expect(contextFileNames(join(dir, "c.json"))).toBeUndefined();
    expect(contextFileNames(join(dir, "missing.json"))).toBeUndefined();
  });
});

describe("the Gemini render plan", () => {
  it("puts every asset kind where Gemini reads it and reports what it left out", () => {
    const plan = geminiRenderer.plan(FIRST);
    expect(plan.harness).toBe("gemini-cli");
    expect(plan.settings).toEqual([]);
    expect(plan.files.map((f) => f.path).sort()).toEqual(
      [
        "GEMINI.md",
        ...SIGNED_EXAMPLE.skills.flatMap((s) => [
          `.gemini/skills/tempa-${s.name}/SKILL.md`,
          ...Object.keys(s.files ?? {}).map((f) => `.gemini/skills/tempa-${s.name}/${f}`),
        ]),
        ".gemini/skills/tempa-release/SKILL.md",
        ".gemini/skills/tempa-release/scripts/release.sh",
        ".gemini/commands/tempa-review.toml",
        ".gemini/commands/tempa-compare.toml",
        ".gemini/agents/tempa-reviewer.md",
        ".gemini/agents/tempa-test-planner.md",
      ].sort(),
    );
    expect(plan.skipped.map((s) => s.asset)).toEqual([
      "Bad Name",
      "review",
      "compare",
      "release",
      "test-planner",
      "test-planner",
      "permissions",
    ]);
  });

  it("puts every standard in full, locked ones first", () => {
    const gemini = geminiRenderer.plan(FIRST).files.find((f) => f.path === "GEMINI.md")?.content ?? "";
    expect(gemini).toMatch(/^<!-- tempa: managed by Tempa, profile golden-1/);
    const security = gemini.indexOf("## security (locked)");
    expect(security).toBeGreaterThan(0);
    for (const s of SIGNED_EXAMPLE.standards)
      expect(gemini.indexOf(`## ${s.name}`)).toBeGreaterThan(security);
    expect(gemini).not.toContain("paths:");
  });

  it("leaves out a skill Codex rendered in .agents/skills, which Gemini reads and prefers", () => {
    const name = SIGNED_EXAMPLE.skills[0]?.name as string;
    const plan = geminiRenderer.plan(FIRST, { codexFiles: [`.agents/skills/tempa-${name}/SKILL.md`] });
    expect(plan.files.some((f) => f.path.startsWith(`.gemini/skills/tempa-${name}/`))).toBe(false);
    expect(plan.skipped).toContainEqual({
      asset: name,
      reason: `Gemini reads Codex's .agents/skills/tempa-${name}/SKILL.md`,
    });
  });
});

describe("Gemini rendering (golden)", () => {
  it("writes exactly the recorded files across two syncs, next to Claude Code's and Codex's, and keeps git clean", async () => {
    const { dir, info } = repo();
    applyRender(info, claudeCodeRenderer.plan(FIRST));
    const first = applyRender(info, geminiRenderer.plan(FIRST));
    expect(first.conflicts).toEqual([]);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/gemini-first.txt");

    const second = applyRender(info, geminiRenderer.plan(SECOND));
    expect(second.conflicts).toEqual([]);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/gemini-second.txt");
    expect(git(dir, "status", "--porcelain", "--untracked-files=all")).toBe("");
    expect(readManifest(info)?.harness).toBe("claude-code");
    expect(readManifest(info, "gemini-cli")?.profile_version).toBe("golden-2");
    expect(checkDrift(info, "gemini-cli").modified).toEqual([]);
  });

  it("writes TEMPA.md and the project settings when the repo commits GEMINI.md, leaving that alone", () => {
    const { dir } = repo();
    write(join(dir, "GEMINI.md"), "# Bridge\n\nUse pnpm.\n");
    git(dir, "add", "GEMINI.md");
    git(dir, "commit", "-q", "-m", "gemini");
    const ctx = testContext();
    const report = renderProfile(
      repoContext(dir),
      FIRST,
      undefined,
      geminiRenderer,
      renderSession(ctx, "gemini-cli"),
    );
    expect(report?.conflicts).toEqual([]);
    expect(readFileSync(join(dir, "GEMINI.md"), "utf8")).toBe("# Bridge\n\nUse pnpm.\n");
    expect(readFileSync(join(dir, "TEMPA.md"), "utf8")).toContain("# Company standards (Tempa)");
    expect(JSON.parse(readFileSync(join(dir, ".gemini/settings.json"), "utf8"))).toEqual({
      context: { fileName: ["GEMINI.md", "TEMPA.md"] },
    });
    expect(git(dir, "status", "--porcelain", "--untracked-files=all")).toBe("");
  });

  it("renders into AGENTS.md when the project's settings name it, but not over Codex's", () => {
    const settingsRepo = () => {
      const { dir, info } = repo();
      write(join(dir, ".gemini/settings.json"), JSON.stringify({ context: { fileName: "AGENTS.md" } }));
      git(dir, "add", ".gemini/settings.json");
      git(dir, "commit", "-q", "-m", "settings");
      return { dir, info };
    };
    const ctx = testContext();
    const render = (dir: string, r: typeof geminiRenderer | typeof codexRenderer) =>
      renderProfile(repoContext(dir), FIRST, undefined, r, renderSession(ctx, r.id));

    const alone = settingsRepo();
    render(alone.dir, geminiRenderer);
    expect(readFileSync(join(alone.dir, "AGENTS.md"), "utf8")).toContain("# Company standards (Tempa)");
    expect(existsSync(join(alone.dir, "GEMINI.md"))).toBe(false);

    const both = settingsRepo();
    render(both.dir, codexRenderer);
    const codexAgents = readFileSync(join(both.dir, "AGENTS.md"), "utf8");
    const report = render(both.dir, geminiRenderer);
    expect(report?.conflicts).toEqual([]);
    expect(readFileSync(join(both.dir, "AGENTS.md"), "utf8")).toBe(codexAgents);
    expect(Object.keys(readManifest(both.info, "gemini-cli")?.files ?? {})).not.toContain("AGENTS.md");
  });
});
