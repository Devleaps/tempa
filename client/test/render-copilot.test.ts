// The GitHub Copilot renderer (TEMPA-162): standards as `.github/instructions/*.instructions.md` with `applyTo`,
// skills and commands in `.github/skills`, agents as `.github/agents/*.agent.md`, all kept out of git.
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";

import type { Asset, Profile } from "../src/generated/index.js";
import { gitInfo } from "../src/git.js";
import { applyRender, checkDrift, readManifest } from "../src/render/apply.js";
import { claudeCodeRenderer } from "../src/render/claude-code.js";
import { agentMarkdown, copilotRenderer, instructionsMarkdown, pathsOf } from "../src/render/copilot.js";
import { tempDir } from "./helpers.js";
import { SIGNED_EXAMPLE, gitRepo } from "./profiles.js";

const why = { node: "devleaps", mode: "extendable" as const, version: "v1" };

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
    }),
    asset("python", '---\npaths:\n  - "**/*.py"\n  - api/**\n---\n# Python\n'),
    asset("web", "---\napplyTo: 'web/**'\n---\n# Web\n"),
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
      "planner",
      "---\nname: planner\ndescription: Plans work\ntools: Read, Grep\nmodel: sonnet\n---\nPlan.\n",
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
  for (const name of readdirSync(dir).sort()) {
    const abs = join(dir, name);
    if (statSync(abs).isDirectory()) walk(root, abs, out);
    else out.push(relative(root, abs).split(sep).join("/"));
  }
  return out;
}

function snapshot(dir: string, excludePath: string): string {
  const parts = walk(dir, join(dir, ".github"), []).map(
    (path) => `=== ${path}\n${readFileSync(join(dir, path), "utf8")}`,
  );
  parts.push(`=== .git/info/exclude\n${existsSync(excludePath) ? readFileSync(excludePath, "utf8") : ""}`);
  return `${parts.join("\n")}\n`;
}

function repo(): { dir: string; info: NonNullable<ReturnType<typeof gitInfo>> } {
  const dir = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  write(join(dir, "README.md"), "# bridge\n");
  write(join(dir, ".github/workflows/ci.yml"), "on: push\n");
  git(dir, "add", ".");
  git(dir, "commit", "-q", "-m", "init");
  // Not git's template, whose comments differ between git versions.
  write(join(dir, ".git/info/exclude"), "*.swp\n");
  const info = gitInfo(dir);
  if (!info) throw new Error("not a repo");
  return { dir, info };
}

describe("Copilot standards", () => {
  it("reads Claude Code's paths in every form", () => {
    expect(pathsOf(["paths: src/**"])).toEqual(["src/**"]);
    expect(pathsOf(['paths: ["a/**", "b/**"]'])).toEqual(["a/**", "b/**"]);
    expect(pathsOf(["paths:", '  - "**/*.py"', "  - api/**", "other: x"])).toEqual(["**/*.py", "api/**"]);
    expect(pathsOf(["description: x"])).toBeUndefined();
  });

  it("turns paths into applyTo, defaults to every file and keeps an applyTo of its own", () => {
    const [scoped, always, own] = [
      instructionsMarkdown(asset("a", "---\npaths:\n  - src/**\n  - lib/**\n---\nA\n"), "v"),
      instructionsMarkdown(asset("b", "B", { description: "Bee" }), "v"),
      instructionsMarkdown(asset("c", "---\napplyTo: '*.ts'\npaths: x/**\n---\nC\n"), "v"),
    ];
    expect(scoped.split("\n").slice(0, 3)).toEqual(["---", 'applyTo: "src/**,lib/**"', "---"]);
    expect(always.split("\n").slice(0, 4)).toEqual(["---", 'applyTo: "**"', "description: Bee", "---"]);
    expect(own.split("\n").slice(0, 3)).toEqual(["---", "applyTo: '*.ts'", "---"]);
    expect(scoped).toContain("<!-- tempa: managed by Tempa, profile v");
  });
});

describe("Copilot agents", () => {
  it("drops Claude Code's model and keeps the tools, which Copilot maps by alias", () => {
    const { content, dropped } = agentMarkdown(FIRST.agents[1] as Asset, "v");
    expect(dropped).toEqual(["model"]);
    expect(content.split("\n").slice(0, 5)).toEqual([
      "---",
      "name: tempa-planner",
      "description: Plans work",
      "tools: Read, Grep",
      "---",
    ]);
  });
});

describe("the Copilot render plan", () => {
  it("puts every asset kind where Copilot reads it and reports what it left out", () => {
    const plan = copilotRenderer.plan(FIRST);
    expect(plan.harness).toBe("copilot");
    expect(plan.settings).toEqual([]);
    expect(plan.files.map((f) => f.path).sort()).toEqual(
      [
        ...SIGNED_EXAMPLE.standards.map((s) => `.github/instructions/tempa-${s.name}.instructions.md`),
        ".github/instructions/tempa-security.instructions.md",
        ".github/instructions/tempa-python.instructions.md",
        ".github/instructions/tempa-web.instructions.md",
        ".github/instructions/tempa-windows.instructions.md",
        ...SIGNED_EXAMPLE.skills.flatMap((s) => [
          `.github/skills/tempa-${s.name}/SKILL.md`,
          ...Object.keys(s.files ?? {}).map((f) => `.github/skills/tempa-${s.name}/${f}`),
        ]),
        ".github/skills/tempa-release/SKILL.md",
        ".github/skills/tempa-release/scripts/release.sh",
        ".github/skills/tempa-review/SKILL.md",
        ".github/agents/tempa-reviewer.agent.md",
        ".github/agents/tempa-planner.agent.md",
      ].sort(),
    );
    expect(plan.skipped).toEqual([
      { asset: "Bad Name", reason: "invalid name" },
      { asset: "release", reason: "unsafe file path ../escape.md" },
      { asset: "review", reason: "as a skill without allowed-tools" },
      { asset: "release", reason: "a skill has the same name; command not rendered" },
      { asset: "planner", reason: "as a Copilot agent without model" },
      {
        asset: "permissions",
        reason: "Copilot has no permission rules file Tempa can write; Tempa's hook applies the policies",
      },
    ]);
  });

  it("renders a command as a skill the developer invokes as /tempa-<name>", () => {
    const review = copilotRenderer.plan(FIRST).files.find((f) => f.path.endsWith("tempa-review/SKILL.md"));
    expect(review?.kind).toBe("skill");
    expect(review?.content.split("\n").slice(0, 4)).toEqual([
      "---",
      "name: tempa-review",
      "description: Review. Use when the developer asks for the review command.",
      "---",
    ]);
    expect(review?.content).toContain("Review the diff for $ARGUMENTS.");
  });
});

describe("Copilot rendering (golden)", () => {
  it("writes exactly the recorded files across two syncs, next to Claude Code's, and keeps git clean", async () => {
    const { dir, info } = repo();
    applyRender(info, claudeCodeRenderer.plan(FIRST));
    const first = applyRender(info, copilotRenderer.plan(FIRST));
    expect(first.conflicts).toEqual([]);
    expect(first.skillsChanged).toBe(true);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/copilot-first.txt");

    write(join(dir, ".github/instructions/tempa-windows.instructions.md"), "my notes\n");
    const second = applyRender(info, copilotRenderer.plan(SECOND));
    expect(second.kept).toEqual([".github/instructions/tempa-windows.instructions.md"]);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/copilot-second.txt");
    expect(git(dir, "status", "--porcelain", "--untracked-files=all")).toBe("");

    // Claude Code's render is untouched by Copilot's, and each has its own manifest.
    expect(readManifest(info)?.harness).toBe("claude-code");
    expect(readManifest(info, "copilot")?.profile_version).toBe("golden-2");
    expect(checkDrift(info).modified).toEqual([]);
  });

  it("never overwrites a committed .github file", () => {
    const { dir, info } = repo();
    write(join(dir, ".github/agents/tempa-reviewer.agent.md"), "the team's own\n");
    git(dir, "add", ".");
    git(dir, "commit", "-q", "-m", "agent");
    const report = applyRender(info, copilotRenderer.plan(FIRST));
    expect(report.conflicts).toEqual([
      {
        path: ".github/agents/tempa-reviewer.agent.md",
        reason: "tracked by git; Tempa never overwrites committed files",
      },
    ]);
    expect(readFileSync(join(dir, ".github/agents/tempa-reviewer.agent.md"), "utf8")).toBe(
      "the team's own\n",
    );
  });
});
