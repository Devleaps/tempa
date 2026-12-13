// applyRender runs any harness's plan the same way (TEMPA-126): a made-up Codex-like plan with repo and user
// files, a TOML block and JSON values, next to a Claude Code render in the same repo.
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";

import { gitInfo } from "../src/git.js";
import type { GitInfo } from "../src/git.js";
import {
  applyRender,
  checkDrift,
  checkDriftAt,
  readManifest,
  readManifestAt,
  repoManifestPath,
} from "../src/render/apply.js";
import { claudeCodeRenderer } from "../src/render/claude-code.js";
import { excludeEntries, isEmptyJsonSettings, mergeJsonSettings } from "../src/render/local-files.js";
import type { RenderPlan } from "../src/render/plan.js";
import { header, sha256 } from "../src/render/plan.js";
import { tempDir, expectMode } from "./helpers.js";
import { SIGNED_EXAMPLE, gitRepo } from "./profiles.js";

function write(path: string, text: string) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
}

const read = (path: string) => readFileSync(path, "utf8");
const status = (dir: string) =>
  execFileSync("git", ["-C", dir, "status", "--porcelain", "--untracked-files=all"], { encoding: "utf8" });

function repo(): { dir: string; info: GitInfo } {
  const dir = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  write(join(dir, "README.md"), "# bridge\n");
  execFileSync("git", ["-C", dir, "add", "."]);
  execFileSync("git", ["-C", dir, "commit", "-q", "-m", "init"]);
  const info = gitInfo(dir);
  if (!info) throw new Error("not a repo");
  return { dir, info };
}

function codexPlan(version: string, overrides: Partial<RenderPlan> = {}): RenderPlan {
  return {
    harness: "codex",
    profileVersion: version,
    files: [
      {
        path: ".codex/tempa/AGENTS.md",
        content: `${header(version, "sha256:a")}\n\n# Standards\n`,
        kind: "standard",
        asset: "python",
      },
      {
        path: ".agents/skills/tempa-release/scripts/run.sh",
        content: "#!/bin/sh\necho run\n",
        kind: "skill",
        asset: "release",
        mode: 0o755,
      },
      {
        path: ".codex/agents/tempa-reviewer.toml",
        content: `${header(version, "sha256:r", "#")}\nname = "reviewer"\n`,
        kind: "agent",
        asset: "reviewer",
        target: "user",
      },
    ],
    settings: [
      {
        format: "block",
        path: ".codex/config.toml",
        target: "user",
        what: "MCP servers",
        comment: "#",
        text: '[mcp_servers.tempa]\ncommand = "tempa"\nargs = ["mcp"]\n',
      },
      {
        format: "json",
        path: ".codex/hooks.json",
        target: "user",
        what: "hook settings",
        values: [{ key: ["env"], values: { TEMPA_HARNESS: "codex" } }],
        lists: [{ key: ["hooks", "PreToolUse"], entries: ["tempa hook --harness codex"] }],
      },
    ],
    skipped: [],
    ...overrides,
  };
}

describe("applyRender with another harness's plan", () => {
  it("writes repo and user files, settings edits and its own exclude block, next to Claude Code", () => {
    const { dir, info } = repo();
    const home = tempDir();
    const user = { root: home, manifestPath: join(home, ".tempa", "rendered", "codex.json") };
    write(join(home, ".codex/config.toml"), 'model = "o4"\n\n[profiles.fast]\nmodel = "mini"\n');
    write(join(home, ".codex/hooks.json"), JSON.stringify({ env: { MINE: "1" } }));

    const claude = applyRender(info, claudeCodeRenderer.plan({ ...SIGNED_EXAMPLE, version: "v1" }));
    expect(claude.conflicts).toEqual([]);
    const report = applyRender(info, codexPlan("v1"), { user });
    expect(report.conflicts).toEqual([]);
    expect(report.written).toEqual([
      ".codex/tempa/AGENTS.md",
      ".agents/skills/tempa-release/scripts/run.sh",
      "~/.codex/agents/tempa-reviewer.toml",
    ]);
    expect(report.skillsChanged).toBe(true);
    expect(report.settingsChanged).toBe(true);

    // Files, with the mode the plan asked for.
    expectMode(join(dir, ".agents/skills/tempa-release/scripts/run.sh"), 0o755);
    expect(read(join(home, ".codex/agents/tempa-reviewer.toml"))).toContain("# tempa: managed by Tempa");

    // The TOML block after the developer's own settings, which stay as they were.
    expect(read(join(home, ".codex/config.toml"))).toBe(
      'model = "o4"\n\n[profiles.fast]\nmodel = "mini"\n\n' +
        "# >>> tempa (managed by tempa sync; do not edit this block)\n" +
        '[mcp_servers.tempa]\ncommand = "tempa"\nargs = ["mcp"]\n# <<< tempa\n',
    );
    expect(JSON.parse(read(join(home, ".codex/hooks.json")))).toEqual({
      env: { MINE: "1", TEMPA_HARNESS: "codex" },
      hooks: { PreToolUse: ["tempa hook --harness codex"] },
    });

    // Each harness has its own exclude block and manifest; git sees nothing.
    const exclude = read(info.excludePath);
    expect(excludeEntries(exclude, "codex")).toEqual([
      "/.agents/skills/tempa-release/scripts/run.sh",
      "/.codex/tempa/AGENTS.md",
    ]);
    expect(excludeEntries(exclude)).toContain("/.claude/rules/tempa-python-fastapi.md");
    expect(status(dir)).toBe("");
    expect(repoManifestPath(info, "codex")).toBe(
      join(dirname(info.manifestPath), "tempa-manifest-codex.json"),
    );
    expect(Object.keys(readManifest(info, "codex")?.files ?? {})).toEqual([
      ".codex/tempa/AGENTS.md",
      ".agents/skills/tempa-release/scripts/run.sh",
    ]);
    expect(readManifestAt(user.manifestPath)?.files).toEqual({
      ".codex/agents/tempa-reviewer.toml": { sha256: expect.any(String), kind: "agent" },
    });
    expect(checkDrift(info, "codex").ok).toHaveLength(2);
    expect(checkDriftAt(home, readManifestAt(user.manifestPath)).ok).toEqual([
      ".codex/agents/tempa-reviewer.toml",
    ]);

    // A second apply changes nothing; Claude Code's render is untouched by Codex's and the other way round.
    const again = applyRender(info, codexPlan("v1"), { user });
    expect(again.written).toEqual([]);
    expect(again.settingsChanged).toBe(false);
    const claudeAgain = applyRender(info, claudeCodeRenderer.plan({ ...SIGNED_EXAMPLE, version: "v1" }));
    expect(claudeAgain.removed).toEqual([]);
    expect(excludeEntries(read(info.excludePath), "codex")).toHaveLength(2);
    expect(existsSync(join(dir, ".codex/tempa/AGENTS.md"))).toBe(true);
  });

  it("cleans up everything a dropped part of the profile left, at both levels", () => {
    const { dir, info } = repo();
    const home = tempDir();
    const user = { root: home, manifestPath: join(home, ".tempa", "rendered", "codex.json") };
    write(join(home, ".codex/hooks.json"), JSON.stringify({ env: { MINE: "1" } }));
    applyRender(info, codexPlan("v1"), { user });

    const report = applyRender(info, codexPlan("v2", { files: [], settings: [] }), { user });
    expect(report.removed.sort()).toEqual([
      ".agents/skills/tempa-release/scripts/run.sh",
      ".codex/tempa/AGENTS.md",
      "~/.codex/agents/tempa-reviewer.toml",
    ]);
    expect(report.skillsChanged).toBe(true);
    // Tempa created config.toml, so it goes; hooks.json was the developer's, so only Tempa's entries go
    // (an emptied list stays, as in Claude Code's settings.local.json).
    expect(existsSync(join(home, ".codex/config.toml"))).toBe(false);
    expect(JSON.parse(read(join(home, ".codex/hooks.json")))).toEqual({
      env: { MINE: "1" },
      hooks: { PreToolUse: [] },
    });
    expect(existsSync(join(dir, ".agents/skills/tempa-release"))).toBe(false);
    expect(existsSync(join(dir, ".agents/skills"))).toBe(true);
    expect(excludeEntries(read(info.excludePath), "codex")).toEqual([]);
    expect(status(dir)).toBe("");
  });

  it("reports user-level parts as not written without a home directory", () => {
    const { info } = repo();
    const report = applyRender(info, codexPlan("v1"));
    expect(report.written).toEqual([".codex/tempa/AGENTS.md", ".agents/skills/tempa-release/scripts/run.sh"]);
    expect(report.conflicts.map((c) => c.path)).toEqual([
      "~/.codex/agents/tempa-reviewer.toml",
      "~/.codex/config.toml",
      "~/.codex/hooks.json",
    ]);
  });

  it("refuses paths that leave the target folder, from the plan or an old manifest", () => {
    const { dir, info } = repo();
    const outside = join(dirname(dir), "outside.md");
    write(outside, "keep me\n");
    write(
      repoManifestPath(info, "codex"),
      JSON.stringify({
        version: 2,
        harness: "codex",
        files: { "../outside.md": { sha256: sha256("keep me\n"), kind: "standard" } },
        kept: [],
        settings: {},
      }),
    );
    const plan = codexPlan("v1", {
      files: [{ path: "../escape.md", content: "x", kind: "standard", asset: "x" }],
      settings: [{ format: "block", path: "/etc/x.toml", comment: "#", text: "[a]" }],
    });
    const report = applyRender(info, plan);
    expect(report.conflicts).toEqual([
      { path: "../escape.md", reason: "path leaves the target folder" },
      { path: "/etc/x.toml", reason: "path leaves the target folder" },
    ]);
    expect(report.removed).toEqual([]);
    expect(read(outside)).toBe("keep me\n");
    expect(existsSync(join(dirname(dir), "escape.md"))).toBe(false);
  });

  it("names the settings edit in a conflict", () => {
    const { info } = repo();
    const home = tempDir();
    write(join(home, ".codex/hooks.json"), "{not json");
    const report = applyRender(info, codexPlan("v1"), {
      user: { root: home, manifestPath: join(home, ".tempa", "codex.json") },
    });
    expect(report.conflicts).toEqual([
      { path: "~/.codex/hooks.json", reason: "not valid JSON; hook settings not written" },
    ]);
  });

  // Windows has no POSIX modes, so there is no mode to reset (TEMPA-115).
  it.skipIf(process.platform === "win32")("resets the mode of an unchanged file", () => {
    const { dir, info } = repo();
    applyRender(info, codexPlan("v1"));
    const script = join(dir, ".agents/skills/tempa-release/scripts/run.sh");
    execFileSync("chmod", ["644", script]);
    const report = applyRender(info, codexPlan("v1"));
    expect(report.written).toEqual([".agents/skills/tempa-release/scripts/run.sh"]);
    expectMode(script, 0o755);
  });
});

describe("the manifest from before TEMPA-126", () => {
  it("is read and migrated, so the next render still owns what the old one wrote", () => {
    const { dir, info } = repo();
    write(join(dir, ".claude/rules/tempa-old.md"), "<!-- tempa: managed by Tempa -->\nold\n");
    write(
      join(dir, ".claude/settings.local.json"),
      JSON.stringify({ permissions: { allow: ["Bash(ls)", "Bash(old:*)"] } }),
    );
    const hash = sha256(read(join(dir, ".claude/rules/tempa-old.md")));
    write(
      info.manifestPath,
      JSON.stringify({
        version: 1,
        profile_version: "v0",
        rendered_at: "2026-10-01T00:00:00.000Z",
        files: { ".claude/rules/tempa-old.md": hash },
        kept: [],
        permissions: { allow: ["Bash(old:*)"], ask: [], deny: [] },
        settings_created: false,
      }),
    );
    expect(readManifest(info)?.excluded).toEqual([
      ".claude/rules/tempa-old.md",
      ".claude/settings.local.json",
    ]);
    const report = applyRender(info, claudeCodeRenderer.plan({ ...SIGNED_EXAMPLE, version: "v1" }));
    expect(report.removed).toEqual([".claude/rules/tempa-old.md"]);
    expect(JSON.parse(read(join(dir, ".claude/settings.local.json")))).toEqual({
      permissions: { allow: ["Bash(ls)"], ask: ["Bash(git push:*)"], deny: ["Bash(terraform apply:*)"] },
    });
    expect(readManifest(info)?.version).toBe(2);
  });
});

describe("JSON settings merge", () => {
  it("creates nested objects only when it has something to put in them", () => {
    const empty = mergeJsonSettings(
      { a: 1 },
      { lists: [], values: [] },
      { lists: [{ key: ["x", "y"], entries: [] }] },
    );
    expect(empty.settings).toEqual({ a: 1 });
    expect(empty.changed).toBe(false);
    const filled = mergeJsonSettings(
      { a: 1 },
      { lists: [], values: [] },
      { values: [{ key: ["x", "env"], values: { K: "v" } }] },
    );
    expect(filled.settings).toEqual({ a: 1, x: { env: { K: "v" } } });
    expect(filled.owned.values).toEqual([{ key: ["x", "env"], keys: ["K"] }]);
  });

  it("removes only the keys Tempa set before", () => {
    const merge = mergeJsonSettings(
      { env: { K: "v", MINE: "1" } },
      { lists: [], values: [{ key: ["env"], keys: ["K"] }] },
      { values: [{ key: ["env"], values: { L: "w" } }] },
    );
    expect(merge.settings).toEqual({ env: { MINE: "1", L: "w" } });
    expect(merge.changed).toBe(true);
  });

  it("knows when a file holds nothing but Tempa's empty parts", () => {
    expect(
      isEmptyJsonSettings({ env: {}, hooks: { PreToolUse: [] } }, [["env"], ["hooks", "PreToolUse"]]),
    ).toBe(true);
    expect(isEmptyJsonSettings({ permissions: {} }, [["permissions", "allow"]])).toBe(true);
    expect(isEmptyJsonSettings({ env: { MINE: "1" } }, [["env"]])).toBe(false);
    expect(isEmptyJsonSettings({ hooks: { Stop: [] } }, [["hooks", "PreToolUse"]])).toBe(false);
  });
});
