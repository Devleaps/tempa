// TEMPA-225: the CLI keeps a file's mode when it rewrites it (a 0600 settings file with keys stays 0600), creates
// new files private (0600) unless they belong in a repo or a pack, and never widens what was there.
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { writeFileAtomic, writeJsonAtomic } from "../src/fsutil.js";
import { gitInfo } from "../src/git.js";
import { applyRender } from "../src/render/apply.js";
import type { RenderPlan } from "../src/render/plan.js";
import { applyClaudeSettings } from "../src/telemetry/claude-settings.js";
import { expectMode, tempDir, testContext } from "./helpers.js";
import { gitRepo } from "./profiles.js";

const posix = process.platform !== "win32";

function seed(path: string, text: string, mode: number): void {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
  chmodSync(path, mode);
}

describe.runIf(posix)("file modes on rewrite (TEMPA-225)", () => {
  it("keeps an existing file's mode, and an explicit mode wins", () => {
    const dir = tempDir();
    const secret = join(dir, "settings.json");
    seed(secret, "{}", 0o600);
    writeJsonAtomic(secret, { a: 1 });
    expectMode(secret, 0o600);
    const group = join(dir, "group.json");
    seed(group, "{}", 0o640);
    writeFileAtomic(group, "{}\n");
    expectMode(group, 0o640);
    writeFileAtomic(group, "{}\n", { mode: 0o600 });
    expectMode(group, 0o600);
  });

  it("creates a new file 0600 unless the caller names another default", () => {
    const dir = tempDir();
    writeFileAtomic(join(dir, "new.json"), "{}\n");
    expectMode(join(dir, "new.json"), 0o600);
    writeFileAtomic(join(dir, "repo.md"), "x\n", { newMode: 0o644 });
    expectMode(join(dir, "repo.md"), 0o644 & ~process.umask());
  });

  it("keeps ~/.claude/settings.json at 0600 when it adds the telemetry block, and its backup too", () => {
    const ctx = testContext();
    const path = join(ctx.home, ".claude", "settings.json");
    seed(path, JSON.stringify({ env: { ANTHROPIC_API_KEY: "zz-test-not-a-key" } }), 0o600);
    const telemetry = { enabled: true, log_prompts: false, log_tool_details: false };
    expect(
      applyClaudeSettings(ctx, {
        otelEndpoint: "https://t/v1/otlp",
        deviceId: "d",
        telemetry,
        helper: "tempa x",
      }),
    ).toBe(true);
    expectMode(path, 0o600);
    expectMode(`${path}.tempa-backup`, 0o600);
  });

  it("keeps user-level settings (~/.gemini/settings.json, ~/.codex/config.toml) at 0600 when it merges", () => {
    const home = tempDir("tempa-home-");
    const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    const info = gitInfo(repo);
    if (!info) throw new Error("not a repo");
    seed(join(home, ".gemini/settings.json"), JSON.stringify({ security: { auth: "zz-test" } }), 0o600);
    seed(join(home, ".codex/config.toml"), 'model = "x"\n', 0o600);
    const plan: RenderPlan = {
      harness: "gemini-cli",
      profileVersion: "v1",
      files: [],
      skipped: [],
      settings: [
        {
          format: "json",
          target: "user",
          path: ".gemini/settings.json",
          values: [{ key: ["context"], values: { fileName: "GEMINI.md" } }],
        },
        {
          format: "block",
          target: "user",
          path: ".codex/config.toml",
          comment: "#",
          text: '[mcp_servers.tempa]\ncommand = "tempa"\n',
        },
      ],
    };
    const report = applyRender(info, plan, {
      user: { root: home, manifestPath: join(home, ".tempa/m.json") },
    });
    expect(report.conflicts).toEqual([]);
    expectMode(join(home, ".gemini/settings.json"), 0o600);
    expectMode(join(home, ".codex/config.toml"), 0o600);
  });

  it("gives new repo files the repo default and keeps a repo file's own mode", () => {
    const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    const info = gitInfo(repo);
    if (!info) throw new Error("not a repo");
    seed(join(repo, ".claude/settings.local.json"), JSON.stringify({ env: { TOKEN: "zz-test" } }), 0o600);
    const plan: RenderPlan = {
      harness: "claude-code",
      profileVersion: "v1",
      skipped: [],
      files: [
        {
          path: ".claude/rules/tempa-a.md",
          content: "<!-- tempa: managed by Tempa -->\nA\n",
          kind: "standard",
          asset: "a",
        },
      ],
      settings: [
        {
          format: "json",
          path: ".claude/settings.local.json",
          lists: [{ key: ["permissions", "deny"], entries: ["Bash(rm:*)"] }],
        },
      ],
    };
    expect(applyRender(info, plan).conflicts).toEqual([]);
    expectMode(join(repo, ".claude/rules/tempa-a.md"), 0o644 & ~process.umask());
    expectMode(join(repo, ".claude/settings.local.json"), 0o600);
  });

  it("keeps a lock-down pack file's mode when the pack is written again", async () => {
    const ctx = testContext();
    const out = tempDir("tempa-pack-");
    const args = ["lockdown", "codex", "--tempa-path", "/usr/local/bin/tempa", "--out", out];
    expect(await run(args, ctx)).toBe(0);
    const file = join(out, "requirements.toml");
    expectMode(file, 0o644 & ~process.umask());
    chmodSync(file, 0o600);
    expect(await run(args, ctx)).toBe(0);
    expectMode(file, 0o600);
  });
});
