// `apply_patch` edits files with one text that names them: GPT models use it in Codex and in GitHub Copilot.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { parseCopilotPayload } from "../src/harness/copilot.js";
import { HARNESSES, copilotAdapter } from "../src/harness/registry.js";
import { pathReach, toolPaths } from "../src/hook/paths.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const fixture = JSON.parse(
  readFileSync(join(import.meta.dirname, "fixtures/copilot/pre-tool-use-apply-patch.json"), "utf8"),
) as Record<string, unknown>;
const context = { harnessVersion: "unknown", repo: "github.com/example/shop", now: 0 };
const parse = (overrides: Record<string, unknown> = {}) =>
  parseCopilotPayload(JSON.stringify({ ...fixture, ...overrides }), { event: "preToolUse" });

describe("apply_patch in Copilot", () => {
  it("is an edit whose command is the patch, as in Codex", () => {
    expect(copilotAdapter.toEvent(parse(), context)?.tool).toMatchObject({
      name: "apply_patch",
      kind: "edit",
      input: { command: fixture.toolArgs },
    });
  });

  it("is read in the VS Code-compatible shape too", () => {
    const { toolName, toolArgs, sessionId, ...rest } = fixture;
    const text = JSON.stringify({
      ...rest,
      hook_event_name: "PreToolUse",
      session_id: sessionId,
      tool_name: toolName,
      tool_input: toolArgs,
    });
    expect(copilotAdapter.toEvent(parseCopilotPayload(text), context)?.tool).toMatchObject({
      kind: "edit",
      input: { command: toolArgs },
    });
  });

  it("still refuses plain text for another tool, and text that is no patch", () => {
    expect(() => parse({ toolName: "bash" })).toThrow(/not JSON/);
    expect(() => parse({ toolName: "edit" })).toThrow(/not JSON/);
    expect(() => parse({ toolArgs: "rm -rf /" })).toThrow(/not JSON/);
  });
});

describe.each(["copilot", "codex"] as const)("apply_patch through the hook of %s", (id) => {
  const adapter = HARNESSES[id].adapter;
  if (!adapter) throw new Error(`${id} has no adapter`);

  function setup(decision: "allow" | "deny") {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
    const decided: unknown[] = [];
    cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
    cp.extra["POST /v1/decide"] = (request) => {
      decided.push((JSON.parse(request.body ?? "{}") as { tool: unknown }).tool);
      return {
        json: { decision, reason: "by policy", guidance: null, policy_ids: ["x"], bundle_version: "v1" },
      };
    };
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    return { ctx, decided, repo: gitRepo(tempDir(), { origin: "git@github.com:example/shop.git" }) };
  }

  const call = (cwd: string, patch: string) =>
    id === "copilot"
      ? adapter.parsePayload(JSON.stringify({ ...fixture, cwd, toolArgs: patch }), { event: "preToolUse" })
      : adapter.parsePayload(
          JSON.stringify({
            hook_event_name: "PreToolUse",
            session_id: "s-1",
            cwd,
            tool_name: "apply_patch",
            tool_input: { command: patch },
          }),
          {},
        );
  const update = (file: string) => `*** Begin Patch\n*** Update File: ${file}\n@@\n-a\n+b\n*** End Patch\n`;

  it("lets the policies decide, with the patch as the command of an edit", async () => {
    const { ctx, decided, repo } = setup("deny");
    const out = JSON.stringify(await adapter.handle(ctx, call(repo, update("src/a.ts"))));
    expect(out).toContain('"permissionDecision":"deny"');
    expect(out).toContain("by policy");
    expect(decided).toMatchObject([
      { name: "apply_patch", kind: "edit", input: { command: update("src/a.ts") } },
    ]);
  });

  it("does not block a patch the policies allow", async () => {
    const { ctx, decided, repo } = setup("allow");
    const out = await adapter.handle(ctx, call(repo, update("src/a.ts")));
    expect(JSON.stringify(out ?? {})).not.toContain('"deny"');
    expect(decided).toHaveLength(1);
  });

  it("denies a patch of Tempa's own folder, whatever the policies say", async () => {
    const { ctx, decided, repo } = setup("allow");
    const out = await adapter.handle(ctx, call(repo, update(join(ctx.tempaHome, "config.json"))));
    expect(JSON.stringify(out ?? {})).toContain('"permissionDecision":"deny"');
    expect(decided).toEqual([]);
  });
});

describe("the files a patch names", () => {
  const patch = [
    "*** Begin Patch",
    "*** Add File: src/new.ts",
    "+*** Add File: only-text.ts",
    "*** Update File: src/old.ts",
    "*** Move to: src/moved.ts",
    "@@",
    "-a",
    "+b",
    "*** Delete File: my notes.md",
    "*** End Patch",
  ];

  it("are its added, updated, moved and deleted files, not lines of their content", () => {
    const files = ["src/new.ts", "src/old.ts", "src/moved.ts", "my notes.md"];
    expect(toolPaths("apply_patch", { command: patch.join("\n") })).toEqual(files);
    expect(toolPaths("apply_patch", { command: patch.join("\r\n") })).toEqual(files);
  });

  it("are found fast, however long a line is", () => {
    const text = `*** Begin Patch\n*** Update File: a${" ".repeat(200_000)}b\n${" ".repeat(200_000)}x`;
    const start = performance.now();
    expect(toolPaths("apply_patch", { command: text })).toHaveLength(1);
    expect(performance.now() - start).toBeLessThan(500);
  });

  it("are not looked for in another tool's input", () => {
    expect(toolPaths("Bash", { command: patch.join("\n") })).toEqual([]);
  });

  it("show a patch that reaches Tempa's own folder", () => {
    const where = {
      cwd: "/work/repo",
      roots: ["/work/repo"],
      home: "/home/dev",
      tempaHome: "/home/dev/.tempa",
    };
    const reach = (header: string) =>
      pathReach(toolPaths("apply_patch", { command: `*** Begin Patch\n${header}\n*** End Patch` }), where);
    expect(reach("*** Update File: src/a.ts")).toBe("inside");
    expect(reach("*** Update File: /home/dev/.tempa/settings.json")).toBe("tempa");
    expect(reach("*** Add File: ../../home/dev/.tempa/x")).toBe("tempa");
    expect(reach("  *** Delete File: /home/dev/.tempa/settings.json  ")).toBe("tempa");
    expect(reach("*** Update File: a.ts\n*** Move to: /home/dev/.tempa/a.ts")).toBe("tempa");
  });
});
