import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";

import type { Asset, Profile } from "../src/generated/index.js";
import { gitInfo } from "../src/git.js";
import { applyRender, checkDrift, readManifest } from "../src/render/apply.js";
import {
  HEADER_MARKER,
  planClaudeCode,
  renderMarkdown,
  safeRelativePath,
} from "../src/render/claude-code.js";
import {
  EXCLUDE_BEGIN,
  excludeEntries,
  mergePermissions,
  updateExcludeBlock,
} from "../src/render/local-files.js";
import { tempDir } from "./helpers.js";
import { SIGNED_EXAMPLE, gitRepo } from "./profiles.js";

const why = { node: "devleaps", mode: "extendable" as const, version: "v1" };

function asset(name: string, content: string, extra: Partial<Asset> = {}): Asset {
  return { name, content, content_hash: `sha256:${name}`, why, ...extra };
}

function profile(overrides: Partial<Profile> = {}): Profile {
  return { ...SIGNED_EXAMPLE, version: "v1", ...overrides };
}

function git(dir: string, ...args: string[]): string {
  return execFileSync("git", ["-C", dir, ...args], { encoding: "utf8" });
}

function write(path: string, text: string) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
}

/** A repo with committed files, including a committed .claude/settings.json and a .gitignore. */
function fixtureRepo(): string {
  const dir = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  write(join(dir, "README.md"), "# bridge\n");
  write(join(dir, ".gitignore"), "node_modules/\n");
  write(join(dir, ".claude/settings.json"), '{"permissions":{"allow":["Bash(make test)"]}}\n');
  write(join(dir, ".claude/rules/team.md"), "Team rule\n");
  git(dir, "add", ".");
  git(dir, "commit", "-q", "-m", "init");
  return dir;
}

function render(dir: string, p: Profile) {
  const info = gitInfo(dir);
  if (!info) throw new Error("not a repo");
  return { report: applyRender(info, planClaudeCode(p)), info };
}

const status = (dir: string) => git(dir, "status", "--porcelain", "--untracked-files=all");

describe("renderMarkdown", () => {
  it("puts the header first when there is no frontmatter", () => {
    const text = renderMarkdown(asset("python-fastapi", "# Python\n"), "standard", "abc123");
    expect(text).toBe(
      `${HEADER_MARKER}, profile abc123, content sha256:python-fastapi. tempa sync overwrites changes. -->\n\n# Python\n`,
    );
  });

  it("keeps frontmatter first and names skills tempa-<name>", () => {
    const text = renderMarkdown(
      asset(
        "tdd-workflow",
        "---\nname: tdd-workflow\ndescription: Test first\n---\n\nWrite the test first.\n",
      ),
      "skill",
      "v9",
    );
    expect(text.split("\n").slice(0, 5)).toEqual([
      "---",
      "name: tempa-tdd-workflow",
      "description: Test first",
      "---",
      `${HEADER_MARKER}, profile v9, content sha256:tdd-workflow. tempa sync overwrites changes. -->`,
    ]);
    expect(text.endsWith("Write the test first.\n")).toBe(true);
  });

  it("creates frontmatter for agents that have none", () => {
    const text = renderMarkdown(
      asset("reviewer", "Review code.", { description: "Reviews: code" }),
      "agent",
      "v1",
    );
    expect(text.startsWith('---\nname: tempa-reviewer\ndescription: "Reviews: code"\n---\n')).toBe(true);
  });

  it("leaves command frontmatter alone", () => {
    const text = renderMarkdown(
      asset("review", "---\nallowed-tools: Bash(git diff:*)\n---\nReview.\n"),
      "command",
      "v1",
    );
    expect(text.startsWith("---\nallowed-tools: Bash(git diff:*)\n---\n<!-- tempa")).toBe(true);
  });

  it("refuses skill files outside the folder", () => {
    expect(safeRelativePath("checklist.md")).toBe("checklist.md");
    expect(safeRelativePath("scripts/run.sh")).toBe("scripts/run.sh");
    for (const bad of ["../x", "/etc/passwd", "a/../../b", "SKILL.md", ""])
      expect(safeRelativePath(bad)).toBeUndefined();
  });

  it("plans every asset kind into its folder", () => {
    const plan = planClaudeCode(
      profile({
        commands: [asset("review", "Review.")],
        agents: [asset("reviewer", "Review.", { description: "Reviews" })],
      }),
    );
    expect(plan.files.map((f) => f.path)).toEqual([
      ".claude/rules/tempa-python-fastapi.md",
      ".claude/skills/tempa-tdd-workflow/SKILL.md",
      ".claude/skills/tempa-tdd-workflow/checklist.md",
      ".claude/commands/tempa-review.md",
      ".claude/agents/tempa-reviewer.md",
    ]);
    expect(plan.settings).toEqual([
      {
        format: "json",
        path: ".claude/settings.local.json",
        what: "permission rules",
        lists: [
          { key: ["permissions", "ask"], entries: ["Bash(git push:*)"] },
          { key: ["permissions", "deny"], entries: ["Bash(terraform apply:*)"] },
        ],
      },
    ]);
  });
});

describe("exclude block and settings merge", () => {
  it("replaces only Tempa's block in info/exclude", () => {
    const original = "# git ls-files --others --exclude-from=.git/info/exclude\n*.local\n";
    const one = updateExcludeBlock(original, ["/a", "/b"]);
    expect(one).toBe(`${original}\n${EXCLUDE_BEGIN}\n/a\n/b\n# <<< tempa\n`);
    expect(excludeEntries(one)).toEqual(["/a", "/b"]);
    const two = updateExcludeBlock(`${one}mine\n`, ["/c"]);
    expect(two).toContain("*.local\n");
    expect(two).toContain("mine\n");
    expect(excludeEntries(two)).toEqual(["/c"]);
    expect(updateExcludeBlock(two, [])).toBe(`${original}mine\n`);
  });

  it("leaves the developer's permission entries alone", () => {
    const current = {
      model: "opus",
      permissions: { allow: ["Bash(ls)"], deny: ["Bash(rm:*)"], defaultMode: "plan" },
    };
    const first = mergePermissions(
      current,
      { allow: [], ask: [], deny: [] },
      { allow: [], ask: ["A"], deny: ["Bash(rm:*)", "D"] },
    );
    expect(first.settings).toEqual({
      model: "opus",
      permissions: { allow: ["Bash(ls)"], deny: ["Bash(rm:*)", "D"], defaultMode: "plan", ask: ["A"] },
    });
    // Bash(rm:*) was the developer's, so it is not Tempa's to remove later
    expect(first.owned).toEqual({ allow: [], ask: ["A"], deny: ["D"] });
    const second = mergePermissions(first.settings, first.owned, { allow: [], ask: [], deny: [] });
    expect(second.settings).toEqual({
      model: "opus",
      permissions: { allow: ["Bash(ls)"], deny: ["Bash(rm:*)"], defaultMode: "plan", ask: [] },
    });
    expect(second.owned).toEqual({ allow: [], ask: [], deny: [] });
  });
});

describe("applyRender in a fixture repo", () => {
  it("renders everything and leaves git status clean", () => {
    const dir = fixtureRepo();
    const { report, info } = render(
      dir,
      profile({ agents: [asset("reviewer", "Review.", { description: "Reviews" })] }),
    );
    expect(report.conflicts).toEqual([]);
    expect(report.written).toHaveLength(4);
    expect(status(dir)).toBe("");
    expect(readFileSync(join(dir, ".gitignore"), "utf8")).toBe("node_modules/\n");
    expect(readFileSync(join(dir, ".claude/rules/tempa-python-fastapi.md"), "utf8")).toContain(
      "profile v1, content sha256:0b1d",
    );
    expect(readFileSync(join(dir, ".claude/skills/tempa-tdd-workflow/checklist.md"), "utf8")).toContain(
      "- red",
    );
    const settings = JSON.parse(readFileSync(join(dir, ".claude/settings.local.json"), "utf8"));
    expect(settings).toEqual({
      permissions: { ask: ["Bash(git push:*)"], deny: ["Bash(terraform apply:*)"] },
    });
    expect(excludeEntries(readFileSync(info.excludePath, "utf8"))).toEqual([
      "/.claude/agents/tempa-reviewer.md",
      "/.claude/rules/tempa-python-fastapi.md",
      "/.claude/settings.local.json",
      "/.claude/skills/tempa-tdd-workflow/SKILL.md",
      "/.claude/skills/tempa-tdd-workflow/checklist.md",
    ]);
    expect(info.manifestPath).toBe(join(info.gitDir, "tempa-manifest.json"));
    expect(Object.keys(readManifest(info)?.files ?? {})).toHaveLength(4);
    // a second render is a no-op
    const again = render(
      dir,
      profile({ agents: [asset("reviewer", "Review.", { description: "Reviews" })] }),
    ).report;
    expect(again.written).toEqual([]);
    expect(again.unchanged).toHaveLength(4);
  });

  it("removes files from an older profile", () => {
    const dir = fixtureRepo();
    render(dir, profile({ standards: [...SIGNED_EXAMPLE.standards, asset("old-rule", "Old.")] }));
    expect(existsSync(join(dir, ".claude/rules/tempa-old-rule.md"))).toBe(true);
    const { report, info } = render(
      dir,
      profile({ skills: [], permissions: { allow: [], ask: [], deny: [] } }),
    );
    expect(report.removed.sort()).toEqual([
      ".claude/rules/tempa-old-rule.md",
      ".claude/skills/tempa-tdd-workflow/SKILL.md",
      ".claude/skills/tempa-tdd-workflow/checklist.md",
    ]);
    expect(report.skillsChanged).toBe(true);
    expect(existsSync(join(dir, ".claude/skills/tempa-tdd-workflow"))).toBe(false);
    expect(existsSync(join(dir, ".claude/settings.local.json"))).toBe(false);
    expect(excludeEntries(readFileSync(info.excludePath, "utf8"))).toEqual([
      "/.claude/rules/tempa-python-fastapi.md",
    ]);
    expect(status(dir)).toBe("");
  });

  it("never overwrites a tracked file", () => {
    const dir = fixtureRepo();
    write(join(dir, ".claude/rules/tempa-python-fastapi.md"), "committed\n");
    git(dir, "add", ".");
    git(dir, "commit", "-q", "-m", "tracked");
    const { report } = render(dir, profile());
    expect(report.conflicts).toContainEqual({
      path: ".claude/rules/tempa-python-fastapi.md",
      reason: "tracked by git; Tempa never overwrites committed files",
    });
    expect(readFileSync(join(dir, ".claude/rules/tempa-python-fastapi.md"), "utf8")).toBe("committed\n");
    expect(status(dir)).toBe("");
  });

  it("leaves a tracked settings.local.json alone", () => {
    const dir = fixtureRepo();
    write(join(dir, ".claude/settings.local.json"), "{}\n");
    git(dir, "add", "-f", ".claude/settings.local.json");
    git(dir, "commit", "-q", "-m", "tracked settings");
    const { report } = render(dir, profile());
    expect(report.conflicts.map((c) => c.path)).toEqual([".claude/settings.local.json"]);
    expect(readFileSync(join(dir, ".claude/settings.local.json"), "utf8")).toBe("{}\n");
    expect(status(dir)).toBe("");
  });

  it("does not overwrite an untracked file it did not write", () => {
    const dir = fixtureRepo();
    write(join(dir, ".claude/rules/tempa-python-fastapi.md"), "mine\n");
    const { report } = render(dir, profile());
    expect(report.conflicts[0]?.reason).toBe("exists and was not written by Tempa");
    expect(readFileSync(join(dir, ".claude/rules/tempa-python-fastapi.md"), "utf8")).toBe("mine\n");
  });

  it("keeps the developer's settings.local.json entries", () => {
    const dir = fixtureRepo();
    write(
      join(dir, ".claude/settings.local.json"),
      JSON.stringify({ permissions: { allow: ["Bash(ls)"] }, env: { A: "1" } }),
    );
    render(dir, profile());
    expect(JSON.parse(readFileSync(join(dir, ".claude/settings.local.json"), "utf8"))).toEqual({
      permissions: { allow: ["Bash(ls)"], ask: ["Bash(git push:*)"], deny: ["Bash(terraform apply:*)"] },
      env: { A: "1" },
    });
    render(dir, profile({ permissions: { allow: [], ask: [], deny: [] } }));
    expect(JSON.parse(readFileSync(join(dir, ".claude/settings.local.json"), "utf8"))).toEqual({
      permissions: { allow: ["Bash(ls)"], ask: [], deny: [] },
      env: { A: "1" },
    });
    expect(existsSync(join(dir, ".claude/settings.local.json"))).toBe(true);
  });

  it("detects drift and restores the file on the next render", () => {
    const dir = fixtureRepo();
    const { info } = render(dir, profile());
    const path = join(dir, ".claude/rules/tempa-python-fastapi.md");
    writeFileSync(path, "edited\n");
    expect(checkDrift(info).modified).toEqual([".claude/rules/tempa-python-fastapi.md"]);
    const { report } = render(dir, profile());
    expect(report.restored).toEqual([".claude/rules/tempa-python-fastapi.md"]);
    expect(checkDrift(info).modified).toEqual([]);
  });

  it("keeps an edited file from an older profile in place, still excluded", () => {
    const dir = fixtureRepo();
    render(dir, profile({ standards: [...SIGNED_EXAMPLE.standards, asset("old-rule", "Old.")] }));
    writeFileSync(join(dir, ".claude/rules/tempa-old-rule.md"), "my notes\n");
    const { report } = render(dir, profile());
    expect(report.kept).toEqual([".claude/rules/tempa-old-rule.md"]);
    expect(readFileSync(join(dir, ".claude/rules/tempa-old-rule.md"), "utf8")).toBe("my notes\n");
    expect(status(dir)).toBe("");
  });

  it("works in a linked worktree", () => {
    const dir = fixtureRepo();
    const wt = join(tempDir(), "wt");
    git(dir, "worktree", "add", "-q", "-b", "feature", wt);
    const { info } = render(wt, profile());
    expect(info.manifestPath).toContain(join(".git", "worktrees"));
    expect(status(wt)).toBe("");
    expect(status(dir)).toBe("");
  });
});
