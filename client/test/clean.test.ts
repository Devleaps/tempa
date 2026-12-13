// TEMPA-241: `tempa clean` takes back what Tempa rendered into a repo, its .git/info/exclude blocks and (with
// --all) its keys in ~/.claude/settings.json and the backup it made; files the developer changed are kept.
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const REMOTE = "git@github.com:Devleaps/shop.git";

function git(dir: string, ...args: string[]): string {
  return execFileSync("git", ["-C", dir, ...args], { encoding: "utf8" });
}

function write(path: string, text: string): void {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
}

/** Every file under a folder, relative, sorted (the .git folder left out). */
function tree(root: string, dir = root, out: string[] = []): string[] {
  for (const name of readdirSync(dir).sort()) {
    if (name === ".git") continue;
    const abs = join(dir, name);
    if (
      readdirSync(dirname(abs), { withFileTypes: true })
        .find((e) => e.name === name)
        ?.isDirectory()
    )
      tree(root, abs, out);
    else out.push(`${relative(root, abs)}=${readFileSync(abs, "utf8").length}`);
  }
  return out;
}

/** A logged-in laptop and a repo with a committed file, synced once (so Tempa rendered into it). */
async function rendered() {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: REMOTE });
  write(join(repo, "README.md"), "# bridge\n");
  git(repo, "add", "README.md");
  git(repo, "commit", "-q", "-m", "init");
  // The developer's own entry in settings.local.json and their own line in the exclude file stay.
  write(join(repo, ".claude/settings.local.json"), JSON.stringify({ permissions: { allow: ["Bash(ls)"] } }));
  write(join(repo, ".git/info/exclude"), "*.swp\n");
  // Claude Code's settings exist, so Tempa backs them up when it adds its telemetry keys.
  write(join(ctx.home, ".claude/settings.json"), JSON.stringify({ model: "opus" }));
  expect(await run(["sync", "--repo", repo], ctx)).toBe(0);
  expect(existsSync(join(repo, ".claude/rules/tempa-python-fastapi.md"))).toBe(true);
  ctx.out.length = 0;
  return { ctx, repo };
}

const exclude = (repo: string) => readFileSync(join(repo, ".git/info/exclude"), "utf8");

describe("tempa clean (TEMPA-241)", () => {
  it("removes every rendered file and the exclude block, and keeps the developer's own entries", async () => {
    const { ctx, repo } = await rendered();
    expect(exclude(repo)).toContain("# >>> tempa");
    expect(await run(["clean", "--repo", repo], ctx)).toBe(0);
    expect(tree(join(repo, ".claude"))).toEqual([expect.stringMatching(/^settings\.local\.json=/)]);
    expect(exclude(repo)).toBe("*.swp\n");
    expect(existsSync(join(repo, ".git/tempa-manifest.json"))).toBe(false);
    expect(JSON.parse(readFileSync(join(repo, ".claude/settings.local.json"), "utf8"))).toEqual({
      permissions: { allow: ["Bash(ls)"], ask: [], deny: [] },
    });
    expect(ctx.out.join("\n")).toContain("claude-code: removed");
    expect(ctx.out.join("\n")).toContain("- .claude/rules/tempa-python-fastapi.md");
    // Only the developer's own file is left to git.
    const status = git(repo, "-c", "core.excludesFile=", "status", "--porcelain", "--untracked-files=all");
    expect(status.trim()).toBe("?? .claude/settings.local.json");
  });

  it("keeps a file the developer changed, and says so", async () => {
    const { ctx, repo } = await rendered();
    write(join(repo, ".claude/rules/tempa-python-fastapi.md"), "my own notes\n");
    expect(await run(["clean", "--repo", repo], ctx)).toBe(0);
    expect(readFileSync(join(repo, ".claude/rules/tempa-python-fastapi.md"), "utf8")).toBe("my own notes\n");
    expect(ctx.out.join("\n")).toContain("kept (changed by you): .claude/rules/tempa-python-fastapi.md");
    expect(ctx.out.join("\n")).toContain("Kept 1 file(s) you changed");
    expect(exclude(repo)).not.toContain("tempa");
  });

  it("changes nothing with --dry-run, and is harmless the second time", async () => {
    const { ctx, repo } = await rendered();
    const before = [tree(repo), exclude(repo)];
    expect(await run(["clean", "--repo", repo, "--dry-run"], ctx)).toBe(0);
    expect([tree(repo), exclude(repo)]).toEqual(before);
    expect(existsSync(join(repo, ".git/tempa-manifest.json"))).toBe(true);
    expect(ctx.out.join("\n")).toContain("claude-code: would remove");
    expect(ctx.out.at(-1)).toBe("Dry run: nothing was changed.");

    expect(await run(["clean", "--repo", repo], ctx)).toBe(0);
    const after = [tree(repo), exclude(repo)];
    ctx.out.length = 0;
    expect(await run(["clean", "--repo", repo], ctx)).toBe(0);
    expect([tree(repo), exclude(repo)]).toEqual(after);
    expect(ctx.out).toEqual([expect.stringMatching(/: nothing from Tempa$/)]);
  });

  it("with --all cleans every repo Tempa rendered into, and its keys and backup of ~/.claude/settings.json", async () => {
    const { ctx, repo } = await rendered();
    const settings = join(ctx.home, ".claude/settings.json");
    expect(JSON.parse(readFileSync(settings, "utf8")).env).toBeDefined();
    expect(existsSync(`${settings}.tempa-backup`)).toBe(true);
    ctx.cwd = tempDir(); // not in the repo
    expect(await run(["clean", "--all"], ctx)).toBe(0);
    expect(tree(join(repo, ".claude"))).toEqual([expect.stringMatching(/^settings\.local\.json=/)]);
    expect(exclude(repo)).not.toContain("tempa");
    expect(JSON.parse(readFileSync(settings, "utf8"))).toEqual({ model: "opus" });
    expect(existsSync(`${settings}.tempa-backup`)).toBe(false);
    expect(existsSync(join(ctx.tempaHome, "rendered-repos.json"))).toBe(false);
  });

  it("refuses a folder outside git without --all", async () => {
    const ctx = testContext();
    ctx.cwd = tempDir();
    expect(await run(["clean"], ctx)).toBe(2);
    expect(ctx.err.join("\n")).toContain("is not a git repo; use --all");
  });
});
