import { describe, expect, it } from "vitest";

import type { Profile } from "../src/generated/index.js";
import { findInBranch, findInText, matchersOf, parseRef } from "../src/work/references.js";

const TEMPA = matchersOf({
  settings: {
    work_references: {
      value: [
        {
          tracker: "github",
          pattern: "TEMPA-(\\d+)",
          url: "https://github.com/Devleaps/tempa/issues?q=TEMPA-{key}",
        },
        { tracker: "docs", pattern: "https://docs\\.example\\.org/doc/[\\w-]+" },
        { tracker: "broken", pattern: "(" },
      ],
      why: { node: "devleaps", mode: "open", version: "v1" },
    },
  },
} as unknown as Profile);

describe("work references in prompts", () => {
  it("finds tracker URLs without configuration", () => {
    expect(findInText("implement https://github.com/Devleaps/tempa/issues/75 please", [])).toEqual({
      key: "devleaps/tempa#75",
      url: "https://github.com/Devleaps/tempa/issues/75",
      tracker: "github",
    });
    expect(findInText("pick up https://devleaps.atlassian.net/browse/BRG-12", [])).toMatchObject({
      key: "BRG-12",
      tracker: "jira",
    });
    expect(findInText("see https://linear.app/devleaps/issue/ENG-7/fix-login", [])).toMatchObject({
      key: "ENG-7",
      tracker: "linear",
    });
    expect(findInText("https://gitlab.com/dl/app/-/issues/9", [])).toMatchObject({ key: "dl/app#9" });
    expect(findInText("https://dev.azure.com/acme/Shop/_workitems/edit/4411", [])).toMatchObject({
      key: "AB#4411",
    });
  });

  it("finds configured keys and URLs, and builds the link", () => {
    expect(findInText("start on TEMPA-33 now", TEMPA)).toEqual({
      key: "33",
      tracker: "github",
      url: "https://github.com/Devleaps/tempa/issues?q=TEMPA-33",
    });
    expect(findInText("read https://docs.example.org/doc/tempa-spec-7W first", TEMPA)).toEqual({
      key: "https://docs.example.org/doc/tempa-spec-7W",
      url: "https://docs.example.org/doc/tempa-spec-7W",
      tracker: "docs",
    });
  });

  it("takes the first reference in the text", () => {
    const text = "TEMPA-1 is done, now https://github.com/Devleaps/tempa/issues/2";
    expect(findInText(text, TEMPA)?.key).toBe("1");
  });

  it("ignores ordinary text and unconfigured keys", () => {
    expect(findInText("convert the file to UTF-8 and fix ABC-12", [])).toBeUndefined();
    expect(findInText("", TEMPA)).toBeUndefined();
  });

  it("skips malformed configured patterns", () => {
    expect(TEMPA.map((m) => m.tracker)).toEqual(["github", "docs"]);
    expect(matchersOf(undefined)).toEqual([]);
  });
});

describe("work references in branch names", () => {
  it("prefers configured patterns", () => {
    expect(findInBranch("TEMPA-033-work-item-capture", "github.com/Devleaps/tempa", TEMPA)).toMatchObject({
      key: "033",
      tracker: "github",
    });
  });

  it("reads Jira-style keys", () => {
    expect(findInBranch("feat/SHOP-174-checkout", null, [])).toEqual({
      key: "SHOP-174",
      tracker: "key",
    });
    expect(findInBranch("bugfix_ENG-7", null, [])).toEqual({ key: "ENG-7", tracker: "key" });
  });

  it("gives an issue one key from a prompt URL and from the branch, whatever the case", () => {
    const fromPrompt = findInText("do https://github.com/Devleaps/Bookshop-API/issues/2", []);
    const fromBranch = findInBranch("2-add-a-book", "github.com/devleaps/bookshop-api", []);
    expect(fromPrompt?.key).toBe("devleaps/bookshop-api#2");
    expect(fromBranch?.key).toBe(fromPrompt?.key);
    expect(fromPrompt?.url).toBe("https://github.com/Devleaps/Bookshop-API/issues/2");
  });

  it("maps a leading number to the repo's own issue", () => {
    expect(findInBranch("174-recruitment", "github.com/Devleaps/shop", [])).toEqual({
      key: "devleaps/shop#174",
      url: "https://github.com/Devleaps/shop/issues/174",
      tracker: "github",
    });
    expect(findInBranch("feat/9-x", "gitlab.com/dl/app", [])?.url).toBe(
      "https://gitlab.com/dl/app/-/issues/9",
    );
    expect(findInBranch("174-recruitment", "bitbucket.org/dl/app", [])).toBeUndefined();
  });

  it("finds nothing in plain branch names", () => {
    expect(findInBranch("main", "github.com/Devleaps/tempa", TEMPA)).toBeUndefined();
    expect(findInBranch("feat/better-logos", null, [])).toBeUndefined();
  });
});

describe("explicit references", () => {
  it("accepts URLs, keys and issue numbers", () => {
    expect(parseRef("#75", "github.com/Devleaps/tempa", [])?.url).toBe(
      "https://github.com/Devleaps/tempa/issues/75",
    );
    expect(parseRef("SHOP-174", null, [])).toEqual({ key: "SHOP-174", tracker: "key" });
    expect(parseRef("https://example.com/board/card/9", null, [])).toEqual({
      key: "https://example.com/board/card/9",
      url: "https://example.com/board/card/9",
      tracker: "link",
    });
    expect(parseRef("the login bug", null, [])).toBeUndefined();
  });
});

// --- tracking through the hooks, the CLI and the MCP tool ----------------------------------------------

import { execFileSync } from "node:child_process";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";

import { run } from "../src/cli.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import { McpProxy } from "../src/mcp/proxy.js";
import { repoContext } from "../src/sync.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const SESSION = "5f0c2a8e-1b7d-4c1e-9a55-2f6d7c0b1a11";

function workSetup() {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/decide"] = () => ({
    json: { decision: "allow", reason: null, guidance: null, policy_ids: [], bundle_version: "v1" },
  });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  git(repo, "commit", "-q", "--allow-empty", "-m", "init");
  return { ctx, repo };
}

function git(repo: string, ...args: string[]) {
  execFileSync("git", ["-C", repo, ...args], { stdio: "pipe" });
}

function hook(event: string, repo: string, extra: Partial<HookPayload> = {}): HookPayload {
  return {
    session_id: SESSION,
    transcript_path: "/tmp/t.jsonl",
    cwd: repo,
    hook_event_name: event,
    ...extra,
  } as HookPayload;
}

function workEvents(ctx: ReturnType<typeof testContext>) {
  return readSpool(ctx)
    .flatMap((f) => f.records)
    .filter((r) => r.event === "work.item");
}

describe("work tracking", () => {
  it("sends the reference from a prompt, never the prompt, and only when it changes", async () => {
    const { ctx, repo } = workSetup();
    await handleClaudeCodeHook(
      ctx,
      hook("SessionStart", repo, { source: "startup" } as Partial<HookPayload>),
    );
    const prompt = "Please implement https://github.com/Devleaps/shop/issues/174 for the recruitment board";
    await handleClaudeCodeHook(ctx, hook("UserPromptSubmit", repo, { prompt }));
    await handleClaudeCodeHook(ctx, hook("UserPromptSubmit", repo, { prompt: `${prompt}, again` }));
    const events = workEvents(ctx);
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({
      session_id: SESSION,
      repo: "github.com/devleaps/shop",
      attributes: { key: "devleaps/shop#174", tracker: "github", source: "prompt", branch: "main" },
    });
    expect(JSON.stringify(events)).not.toContain("recruitment board");
  });

  it("does not track a prompt that was blocked for a secret", async () => {
    const { ctx, repo } = workSetup();
    const prompt = "fix https://github.com/Devleaps/shop/issues/1 with AKIAIOSFODNN7EXAMPLE";
    await handleClaudeCodeHook(ctx, hook("UserPromptSubmit", repo, { prompt }));
    expect(workEvents(ctx)).toEqual([]);
  });

  it("follows the branch: at session start and after a tool switched it", async () => {
    const { ctx, repo } = workSetup();
    git(repo, "checkout", "-q", "-b", "feat/SHOP-12-login");
    await handleClaudeCodeHook(
      ctx,
      hook("SessionStart", repo, { source: "startup" } as Partial<HookPayload>),
    );
    git(repo, "checkout", "-q", "-b", "99-offboarding");
    await handleClaudeCodeHook(
      ctx,
      hook("PostToolUse", repo, {
        tool_name: "Bash",
        tool_input: { command: "git checkout -b 99-offboarding" },
      }),
    );
    // Events a hook spools name its harness (TEMPA-136).
    expect(workEvents(ctx).map((e) => e.attributes)).toEqual([
      {
        key: "SHOP-12",
        tracker: "key",
        source: "branch",
        branch: "feat/SHOP-12-login",
        harness: "claude-code",
      },
      {
        key: "devleaps/shop#99",
        url: "https://github.com/devleaps/shop/issues/99",
        tracker: "github",
        source: "branch",
        branch: "99-offboarding",
        previous_key: "SHOP-12",
        harness: "claude-code",
      },
    ]);
  });

  it("tempa work start and stop set the repo's item; sessions follow at their next hook", async () => {
    const { ctx, repo } = workSetup();
    await handleClaudeCodeHook(
      ctx,
      hook("SessionStart", repo, { source: "startup" } as Partial<HookPayload>),
    );
    expect(await run(["work", "start", "SHOP-7", "--title", "Fix login", "--repo", repo], ctx)).toBe(0);
    expect(ctx.out.join("\n")).toContain("Working on SHOP-7 · Fix login");
    ctx.clock.now += 1000;
    await handleClaudeCodeHook(ctx, hook("Stop", repo));
    expect(await run(["work", "stop", "--repo", repo], ctx)).toBe(0);
    ctx.clock.now += 1000;
    await handleClaudeCodeHook(ctx, hook("Stop", repo));

    const events = workEvents(ctx).map((e) => ({
      session: e.session_id ?? null,
      ...(e.attributes as object),
    }));
    // The command's own events have no harness; the hook's do (TEMPA-136).
    expect(events).toEqual([
      { session: null, key: "SHOP-7", tracker: "key", source: "explicit", title: "Fix login" },
      {
        session: SESSION,
        key: "SHOP-7",
        tracker: "key",
        source: "explicit",
        title: "Fix login",
        branch: "main",
        harness: "claude-code",
      },
      { session: null, key: "", source: "explicit", cleared: true, previous_key: "SHOP-7" },
      {
        session: SESSION,
        key: "",
        source: "explicit",
        cleared: true,
        previous_key: "SHOP-7",
        branch: "main",
        harness: "claude-code",
      },
    ]);
  });

  it("tempa work rejects what is not an issue", async () => {
    const { ctx, repo } = workSetup();
    expect(await run(["work", "start", "the", "login", "bug", "--repo", repo], ctx)).toBe(2);
    expect(ctx.err.join("\n")).toContain("is not an issue URL");
  });

  it("the MCP proxy's work_item tool sets the repo's item", async () => {
    const { ctx, repo } = workSetup();
    const proxy = new McpProxy(ctx, { repo: null, workRepo: repoContext(repo), log: () => undefined });
    const [a, b] = InMemoryTransport.createLinkedPair();
    await proxy.server.connect(b);
    const client = new Client({ name: "t", version: "1" });
    await client.connect(a);
    try {
      expect((await client.listTools()).tools.map((t) => t.name)).toContain("work_item");
      const ok = await client.callTool({ name: "work_item", arguments: { ref: "#174", title: "Board" } });
      expect(ok.content).toEqual([
        {
          type: "text",
          text: "Tempa: working on devleaps/shop#174 · Board · https://github.com/devleaps/shop/issues/174",
        },
      ]);
      const bad = await client.callTool({ name: "work_item", arguments: { ref: "something" } });
      expect(bad.isError).toBe(true);
    } finally {
      await client.close();
      await proxy.close();
    }
    expect(workEvents(ctx).map((e) => e.attributes)).toEqual([
      {
        key: "devleaps/shop#174",
        url: "https://github.com/devleaps/shop/issues/174",
        tracker: "github",
        source: "explicit",
        title: "Board",
      },
    ]);
  });
});
