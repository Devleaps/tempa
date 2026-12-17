// Golden test for the Claude Code rendering (TEMPA-126): every byte Tempa writes into a repo, for a profile
// with every asset kind, frontmatter variants, skill files and permissions, across two syncs. Recorded before
// the renderer interface existed, so the refactor provably changes nothing on disk.
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";

import type { Asset, Profile } from "../src/generated/index.js";
import { gitInfo } from "../src/git.js";
import { applyRender } from "../src/render/apply.js";
import { claudeCodeRenderer } from "../src/render/claude-code.js";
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
    asset("security", "---\npaths: src/**\n---\n# Security\n\nNo secrets.", { why: locked }),
    asset("windows", "Line one\r\nLine two\r\n"),
    asset("Bad Name", "skipped"),
  ],
  skills: [
    ...SIGNED_EXAMPLE.skills,
    asset("release", "Release steps.", {
      description: "Cut a release: tag, notes",
      files: {
        "scripts/release.sh": "#!/bin/sh\necho release\n",
        "docs/notes.md": "# Notes\n",
        "../escape.md": "nope",
      },
    }),
  ],
  commands: [
    asset("review", "---\nallowed-tools: Bash(git diff:*)\ndescription: Review\n---\nReview the diff.\n"),
    asset("plain", "Plain command."),
  ],
  agents: [
    asset("reviewer", "Review code.", { description: "Reviews: code" }),
    asset(
      "planner",
      "---\nname: planner\ndescription: >\n  Plans work\n  in steps\ntools: Read\n---\nPlan.\n",
    ),
  ],
  permissions: { allow: ["Bash(make test)"], ask: ["Bash(git push:*)"], deny: ["Bash(terraform apply:*)"] },
};

const SECOND: Profile = {
  ...FIRST,
  version: "golden-2",
  standards: FIRST.standards.filter((s) => s.name !== "windows"),
  skills: SIGNED_EXAMPLE.skills,
  agents: [asset("reviewer", "Review code, carefully.", { description: "Reviews: code" })],
  permissions: { allow: [], ask: ["Bash(git push:*)"], deny: [] },
};

function git(dir: string, ...args: string[]): string {
  return execFileSync("git", ["-C", dir, ...args], { encoding: "utf8" });
}

function write(path: string, text: string) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
}

function walk(root: string, dir: string, out: string[]): string[] {
  for (const name of readdirSync(dir).sort()) {
    const abs = join(dir, name);
    if (statSync(abs).isDirectory()) walk(root, abs, out);
    else out.push(relative(root, abs).split(sep).join("/"));
  }
  return out;
}

/** Every file under .claude plus the exclude file, as one readable text. */
function snapshot(dir: string, excludePath: string): string {
  const parts = walk(dir, join(dir, ".claude"), []).map(
    (path) => `=== ${path}\n${readFileSync(join(dir, path), "utf8")}`,
  );
  parts.push(`=== .git/info/exclude\n${existsSync(excludePath) ? readFileSync(excludePath, "utf8") : ""}`);
  return `${parts.join("\n")}\n`;
}

describe("Claude Code rendering (golden)", () => {
  it("writes exactly the recorded files across two syncs", async () => {
    const dir = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    write(join(dir, "README.md"), "# bridge\n");
    write(join(dir, ".claude/settings.json"), '{"permissions":{"allow":["Bash(make lint)"]}}\n');
    git(dir, "add", ".");
    git(dir, "commit", "-q", "-m", "init");
    write(
      join(dir, ".git/info/exclude"),
      "# git ls-files --others --exclude-from=.git/info/exclude\n*.swp\n",
    );
    write(
      join(dir, ".claude/settings.local.json"),
      JSON.stringify({ permissions: { allow: ["Bash(ls)"], defaultMode: "plan" }, model: "opus" }),
    );
    const info = gitInfo(dir);
    if (!info) throw new Error("not a repo");

    const first = applyRender(info, claudeCodeRenderer.plan(FIRST));
    expect(first.conflicts).toEqual([]);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/claude-code-first.txt");

    // The developer edits one file of the first profile; the second sync keeps it and removes the rest.
    write(join(dir, ".claude/rules/tempa-windows.md"), "my notes\n");
    const second = applyRender(info, claudeCodeRenderer.plan(SECOND));
    expect(second.kept).toEqual([".claude/rules/tempa-windows.md"]);
    await expect(snapshot(dir, info.excludePath)).toMatchFileSnapshot("golden/claude-code-second.txt");
    expect(git(dir, "status", "--porcelain", "--untracked-files=all")).toBe("");
  });
});
