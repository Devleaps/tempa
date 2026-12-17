// TEMPA-223: the read-only fast path lets a read through only inside the session's directory or repo; reads
// elsewhere get no decision (the harness's own prompt applies), and Tempa's own folder is off limits.
import { mkdirSync, symlinkSync, writeFileSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

import type { HookPayload } from "../src/harness/claude-code.js";
import { HARNESSES } from "../src/harness/registry.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { pathReach, toolPaths } from "../src/hook/paths.js";
import { readSpool } from "../src/hook/state.js";
import { COPILOT_KIT, COPILOT_VSCODE_KIT } from "./conformance-kits.js";
import type { TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const SESSION = "7d2e3f4a-5b6c-4d7e-8f90-a1b2c3d4e5f6";

function setup(): { ctx: TestContext; repo: string; decides: number[] } {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const decides: number[] = [];
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/decide"] = () => {
    decides.push(1);
    return {
      json: { decision: "allow", reason: null, guidance: null, policy_ids: [], bundle_version: "v1" },
    };
  };
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  return { ctx, repo, decides };
}

describe("where a file tool reaches", () => {
  const home = tempDir("tempa-home-");
  const repo = tempDir("tempa-repo-");
  mkdirSync(join(repo, "src"), { recursive: true });
  const where = { cwd: repo, roots: [repo], home, tempaHome: join(home, ".tempa") };

  it("is inside for relative paths, the repo itself and a search without a path", () => {
    expect(pathReach(["src/a.ts", "README.md", repo, join(repo, "src")], where)).toBe("inside");
    expect(pathReach(toolPaths("Glob", { pattern: "**/*.ts" }), where)).toBe("inside");
    expect(pathReach([], where)).toBe("inside");
  });

  it("is outside for the home directory, other absolute paths and ../", () => {
    expect(pathReach(["~/.ssh/id_ed25519"], where)).toBe("outside");
    expect(pathReach([join(home, ".aws/credentials")], where)).toBe("outside");
    expect(pathReach(["../other/.env"], where)).toBe("outside");
    expect(pathReach(toolPaths("Glob", { pattern: "/etc/**" }), where)).toBe("outside");
    expect(pathReach(["src/a.ts", "/etc/passwd"], where)).toBe("outside");
  });

  it("is outside for what it cannot reason about: braces, variables, ~user", () => {
    expect(pathReach(["{/etc,src}/*"], where)).toBe("outside");
    expect(pathReach(["$HOME/.netrc"], where)).toBe("outside");
    expect(pathReach(["~root/.ssh/id_rsa"], where)).toBe("outside");
  });

  it("follows a symlink in the repo to where it points", () => {
    const secrets = tempDir("tempa-secrets-");
    writeFileSync(join(secrets, "key"), "x");
    symlinkSync(secrets, join(repo, "linked"));
    expect(pathReach(["linked/key"], where)).toBe("outside");
  });

  it("names Tempa's own folder, however it is written", () => {
    expect(pathReach(["~/.tempa/credentials.json"], where)).toBe("tempa");
    expect(pathReach([join(home, ".tempa")], where)).toBe("tempa");
    expect(pathReach(["src/a.ts", join(home, ".tempa/config.json")], where)).toBe("tempa");
  });

  it("reads only path arguments, never a search's regular expression", () => {
    expect(toolPaths("Grep", { pattern: "~/.tempa", path: "src" })).toEqual(["src"]);
    expect(toolPaths("Read", { file_path: "a", offset: 3 })).toEqual(["a"]);
    expect(toolPaths("read_many_files", { paths: ["a", "b"] })).toEqual(["a", "b"]);
    expect(toolPaths("view_file", { AbsolutePath: "/x" })).toEqual(["/x"]);
  });
});

describe("the read-only fast path in the hook", () => {
  const pre = (repo: string, tool_name: string, tool_input: Record<string, unknown>): HookPayload => ({
    hook_event_name: "PreToolUse",
    session_id: SESSION,
    cwd: repo,
    tool_name,
    tool_input,
  });
  const decision = (out: unknown) =>
    (out as { hookSpecificOutput?: { permissionDecision?: string; permissionDecisionReason?: string } })
      ?.hookSpecificOutput;

  it("denies Claude Code's Read, Grep and Edit of ~/.tempa, without the control plane", async () => {
    const { ctx, repo, decides } = setup();
    const cred = join(ctx.tempaHome, "credentials.json");
    for (const [tool, input] of [
      ["Read", { file_path: cred }],
      ["Grep", { pattern: "refresh_token", path: ctx.tempaHome }],
      ["Edit", { file_path: join(ctx.tempaHome, "config.json"), old_string: "a", new_string: "b" }],
    ] as const) {
      const out = decision(await handleClaudeCodeHook(ctx, pre(repo, tool, input)));
      expect(out?.permissionDecision, tool).toBe("deny");
      expect(out?.permissionDecisionReason).toContain("~/.tempa");
    }
    expect(decides).toEqual([]);
    const events = readSpool(ctx)
      .flatMap((f) => f.records)
      .filter((r) => r.event === "policy.decision");
    expect(events.at(-1)?.attributes).toMatchObject({ decision: "deny", policy_ids: ["tempa/own-files"] });
  });

  it("gives a read outside the repo no decision in Claude Code", async () => {
    const { ctx, repo, decides } = setup();
    expect(
      await handleClaudeCodeHook(ctx, pre(repo, "Read", { file_path: "~/.ssh/id_ed25519" })),
    ).toBeUndefined();
    expect(decides).toEqual([]);
  });

  it("denies ~/.tempa reached through ../ from the repo", async () => {
    const { ctx, repo } = setup();
    const sneaky = join(relative(repo, ctx.tempaHome), "credentials.json");
    expect(sneaky.startsWith("..")).toBe(true);
    const out = decision(await handleClaudeCodeHook(ctx, pre(repo, "Read", { file_path: sneaky })));
    expect(out?.permissionDecision).toBe("deny");
  });

  describe("in a harness that takes an allow (Claude Code's tool names, Copilot in VS Code)", () => {
    const adapter = HARNESSES.copilot.adapter;
    if (!adapter) throw new Error("copilot has no adapter");
    const call = (repo: string, tool: string, input: Record<string, unknown>) => {
      const { stdin, event } = COPILOT_VSCODE_KIT.payload({ type: "tool.pre", tool, input }, SESSION, repo);
      return adapter.parsePayload(stdin, event ? { event } : {});
    };

    it("lets Read, Grep, Glob and LS through inside the repo, and gives them no decision outside", async () => {
      const { ctx, repo } = setup();
      const outside = ctx.home;
      for (const [tool, inside, elsewhere] of [
        ["Read", { file_path: join(repo, "src/a.ts") }, { file_path: "~/.ssh/id_ed25519" }],
        ["Grep", { pattern: "secret", path: "src" }, { pattern: "secret", path: outside }],
        ["Glob", { pattern: "**/*.ts" }, { pattern: `${outside}/**/*.pem` }],
        ["LS", { path: repo }, { path: outside }],
      ] as const) {
        const verdict = (input: Record<string, unknown>) =>
          adapter.handle(ctx, call(repo, tool, input)).then((o) => COPILOT_VSCODE_KIT.verdict(o)?.decision);
        expect(await verdict(inside), `${tool} inside`).toBe("allow");
        expect(await verdict(elsewhere), `${tool} outside`).toBeUndefined();
      }
    });
  });

  describe("in a harness that takes an allow (Copilot)", () => {
    const adapter = HARNESSES.copilot.adapter;
    if (!adapter) throw new Error("copilot has no adapter");
    const view = (repo: string, path: string) => {
      const { stdin, event } = COPILOT_KIT.payload(
        { type: "tool.pre", tool: "view", input: { path } },
        SESSION,
        repo,
      );
      return adapter.parsePayload(stdin, event ? { event } : {});
    };

    it("allows a read inside the repo", async () => {
      const { ctx, repo } = setup();
      expect(COPILOT_KIT.verdict(await adapter.handle(ctx, view(repo, "README.md")))?.decision).toBe("allow");
    });

    it("gives a read in the home directory no decision, so Copilot's own permission applies", async () => {
      const { ctx, repo } = setup();
      expect(
        COPILOT_KIT.verdict(await adapter.handle(ctx, view(repo, `${ctx.home}/.ssh/id_ed25519`))),
      ).toBeUndefined();
    });

    it("denies a read of ~/.tempa", async () => {
      const { ctx, repo } = setup();
      const out = COPILOT_KIT.verdict(
        await adapter.handle(ctx, view(repo, join(ctx.tempaHome, "credentials.json"))),
      );
      expect(out?.decision).toBe("deny");
    });
  });
});
