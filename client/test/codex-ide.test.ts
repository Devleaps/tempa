// Codex's IDE extension and hook trust (TEMPA-145): user-level hooks the CLI writes, whose definition never changes
// between Tempa releases, and one answer per event when the plugin's hooks run as well.
import { execFileSync } from "node:child_process";
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  utimesSync,
  writeFileSync,
} from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import type { JsonSchema } from "../plugins/json-schema.js";
import { validateJson } from "../plugins/json-schema.js";
import type { Decision } from "../src/generated/index.js";
import type { HookOutput } from "../src/harness/adapter.js";
import { codexEventKey, parseCodexPayload } from "../src/harness/codex.js";
import { codexAdapter } from "../src/harness/registry.js";
import { claimEvent } from "../src/hook/state.js";
import {
  CODEX_HOOK_SCRIPT,
  CODEX_USER_HOOKS,
  DEFAULT_CODEX_HOOK_TRUST,
  codexHookScript,
  codexRenderer,
  codexUserHookFiles,
} from "../src/render/codex.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext, expectMode } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const HOOKS_SCHEMA = JSON.parse(
  readFileSync(new URL("../../plugins/schema/codex-hooks.schema.json", import.meta.url), "utf8"),
) as JsonSchema;

const DENY: Decision = {
  decision: "deny",
  reason: "force pushes are blocked",
  guidance: null,
  policy_ids: ["universal/git"],
  bundle_version: "v1",
};

function setup(): { ctx: TestContext; repo: string; decisions: FakeRequest[] } {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_HARNESS_VERSION = "1";
  ctx.runtime = { node: "/usr/bin/node", cli: "/opt/tempa/tempa.mjs" };
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const decisions: FakeRequest[] = [];
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
  cp.extra["POST /v1/decide"] = (req) => {
    decisions.push(req);
    return { json: DENY };
  };
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  return { ctx, repo, decisions };
}

const payload = (repo: string, event: string, extra: Record<string, unknown> = {}) =>
  parseCodexPayload(
    JSON.stringify({
      hook_event_name: event,
      session_id: "019a3c1e-7b2d-7c40-9f1e-3a5b6c7d8e9f",
      cwd: repo,
      model: "gpt-5-codex",
      transcript_path: null,
      permission_mode: "default",
      ...extra,
    }),
  );

const push = (repo: string, id: string) =>
  payload(repo, "PreToolUse", {
    turn_id: "turn-1",
    tool_use_id: id,
    tool_name: "Bash",
    tool_input: { command: "git push --force" },
  });

const decision = (out: HookOutput) =>
  (out as { hookSpecificOutput?: { permissionDecision?: string } } | undefined)?.hookSpecificOutput
    ?.permissionDecision;

describe("Codex's user-level hooks", () => {
  it("run ~/.tempa/codex-hook.sh by its absolute path for every event the plugin hooks", () => {
    const file = codexUserHookFiles("/opt/tempa.mjs", "/home/dev").find((f) => f.path === CODEX_USER_HOOKS);
    if (!file) throw new Error("no hooks.json");
    expect(file).toMatchObject({ path: CODEX_USER_HOOKS, target: "user", kind: "hooks" });
    const json = JSON.parse(file.content) as { description: string; hooks: Record<string, unknown> };
    expect(validateJson(json, HOOKS_SCHEMA)).toEqual([]);
    expect(json.description).toContain("tempa: managed by Tempa");
    const plugin = JSON.parse(
      readFileSync(new URL("../../plugins/overlays/codex/hooks/hooks.json", import.meta.url), "utf8"),
    ) as { hooks: Record<string, { hooks: { timeout: number }[] }[]> };
    expect(Object.keys(json.hooks)).toEqual(Object.keys(plugin.hooks));
    for (const [event, [group]] of Object.entries(plugin.hooks))
      expect(json.hooks[event]).toEqual([
        {
          hooks: [
            { type: "command", command: "/home/dev/.tempa/codex-hook.sh", timeout: group?.hooks[0]?.timeout },
          ],
        },
      ]);
  });

  it("keep their definition across Tempa releases: only the script behind them changes", () => {
    const before = codexRenderer.plan(SIGNED_EXAMPLE, { cli: "/a/0.1.4/tempa.mjs", home: "/home/dev" });
    const after = codexRenderer.plan(
      { ...SIGNED_EXAMPLE, version: "next" },
      { cli: "/a/0.1.5/tempa.mjs", home: "/home/dev" },
    );
    const at = (plan: typeof before, path: string) => plan.files.find((f) => f.path === path)?.content;
    expect(at(after, CODEX_USER_HOOKS)).toBe(at(before, CODEX_USER_HOOKS));
    expect(at(after, CODEX_HOOK_SCRIPT)).not.toBe(at(before, CODEX_HOOK_SCRIPT));
    expect(
      codexRenderer.plan(SIGNED_EXAMPLE, { cli: "tempa" }).files.some((f) => f.path === CODEX_USER_HOOKS),
    ).toBe(false);
  });

  it("run the CLI directly with codex_hook_trust per-release, so Codex asks to trust them after a release", () => {
    expect(DEFAULT_CODEX_HOOK_TRUST).toBe("once");
    const per = (cli: string) =>
      codexRenderer.plan(SIGNED_EXAMPLE, { cli, home: "/home/dev", codexHookTrust: "per-release" }).files;
    const hooks = (cli: string) => per(cli).find((f) => f.path === CODEX_USER_HOOKS)?.content ?? "";
    expect(per("/a/0.1.4/tempa.mjs").some((f) => f.path === CODEX_HOOK_SCRIPT)).toBe(false);
    expect(hooks("/a/0.1.4/tempa.mjs")).toContain('"command": "/a/0.1.4/tempa.mjs hook --harness codex"');
    expect(hooks("/a/0.1.5/tempa.mjs")).not.toBe(hooks("/a/0.1.4/tempa.mjs"));
    expect(validateJson(JSON.parse(hooks("/a/0.1.4/tempa.mjs")), HOOKS_SCHEMA)).toEqual([]);
  });

  it("follow codex_hook_trust from ~/.tempa/config.json at session start", async () => {
    const { ctx, repo } = setup();
    const config = join(ctx.tempaHome, "config.json");
    const current = existsSync(config) ? (JSON.parse(readFileSync(config, "utf8")) as object) : {};
    writeFileSync(config, JSON.stringify({ ...current, codex_hook_trust: "per-release" }));
    await codexAdapter.handle(ctx, payload(repo, "SessionStart", { source: "startup" }));
    expect(readFileSync(join(ctx.home, CODEX_USER_HOOKS), "utf8")).toContain(
      "/usr/bin/node /opt/tempa/tempa.mjs hook --harness codex",
    );
  });

  // A POSIX shell script: Windows has its own (TEMPA-115).
  it.skipIf(process.platform === "win32")(
    "call this CLI's tempa hook --harness codex from the script, passing stdin through",
    () => {
      const dir = tempDir();
      const fake = join(dir, "fake-tempa");
      writeFileSync(fake, '#!/bin/sh\necho "args=$* stdin=$(cat)"\n');
      chmodSync(fake, 0o755);
      const script = join(dir, "codex-hook.sh");
      const planned = codexHookScript(fake);
      writeFileSync(script, planned.content);
      chmodSync(script, planned.mode ?? 0o644);
      expect(execFileSync(script, [], { input: "{}", encoding: "utf8" })).toBe(
        "args=hook --harness codex stdin={}\n",
      );
    },
  );

  it("are written into the home directory at session start, but never over the developer's own", async () => {
    const { ctx, repo } = setup();
    await codexAdapter.handle(ctx, payload(repo, "SessionStart", { source: "startup" }));
    const script = join(ctx.home, CODEX_HOOK_SCRIPT);
    expectMode(script, 0o755);
    expect(readFileSync(script, "utf8")).toContain(
      "exec /usr/bin/node /opt/tempa/tempa.mjs hook --harness codex",
    );
    // As JSON text: a Windows home has backslashes, escaped in the file.
    expect(readFileSync(join(ctx.home, CODEX_USER_HOOKS), "utf8")).toContain(
      JSON.stringify(`${ctx.home}/${CODEX_HOOK_SCRIPT}`).slice(1, -1),
    );

    const other = setup();
    mkdirSync(join(other.ctx.home, ".codex"), { recursive: true });
    writeFileSync(join(other.ctx.home, CODEX_USER_HOOKS), '{"hooks":{}}\n');
    await codexAdapter.handle(other.ctx, payload(other.repo, "SessionStart", { source: "startup" }));
    expect(readFileSync(join(other.ctx.home, CODEX_USER_HOOKS), "utf8")).toBe('{"hooks":{}}\n');
  });
});

describe("one answer per Codex event", () => {
  it("keys an event by its tool call, turn, or session start", () => {
    const repo = "/work";
    expect(codexEventKey(push(repo, "call-1"))).not.toBe(codexEventKey(push(repo, "call-2")));
    expect(codexEventKey(payload(repo, "UserPromptSubmit", { turn_id: "t1", prompt: "x" }))).toContain(
      '"t1"',
    );
    expect(codexEventKey(payload(repo, "SessionStart", { source: "resume" }))).toContain('"resume"');
  });

  it("decides an event the plugin's and the user-level hooks both carry once, even in parallel", async () => {
    const { ctx, repo, decisions } = setup();
    const outs = await Promise.all([
      codexAdapter.handle(ctx, push(repo, "call-1")),
      codexAdapter.handle(ctx, push(repo, "call-1")),
    ]);
    // The run that lost the claim waited for the winner's deny and gave it too, never "no objection" first (#593).
    expect(outs.map(decision)).toEqual(["deny", "deny"]);
    expect(decisions).toHaveLength(1);
    expect(decision(await codexAdapter.handle(ctx, push(repo, "call-2")))).toBe("deny");
  });

  it("decides two different tool calls of one turn that have no call id each (#593)", async () => {
    const { ctx, repo, decisions } = setup();
    const call = (command: string) =>
      payload(repo, "PreToolUse", { turn_id: "turn-1", tool_name: "Bash", tool_input: { command } });
    expect(codexEventKey(call("git push --force"))).toBeUndefined();
    const outs = await Promise.all([
      codexAdapter.handle(ctx, call("make test")),
      codexAdapter.handle(ctx, call("git push --force")),
    ]);
    expect(outs.map(decision)).toEqual(["deny", "deny"]);
    expect(decisions).toHaveLength(2);
  });

  it("tells two calls apart by what they do, not only by their ids", () => {
    const repo = "/work";
    const a = payload(repo, "PreToolUse", {
      tool_use_id: "c1",
      tool_name: "Bash",
      tool_input: { command: "ls" },
    });
    const b = payload(repo, "PreToolUse", {
      tool_use_id: "c1",
      tool_name: "Bash",
      tool_input: { command: "rm" },
    });
    expect(codexEventKey(a)).not.toBe(codexEventKey(b));
    expect(codexEventKey(payload(repo, "UserPromptSubmit", { prompt: "x" }))).toBeUndefined();
    expect(codexEventKey(payload(repo, "Stop", {}))).toBeDefined();
  });

  it("blocks a tool call whose claiming run never answers, instead of letting it through", async () => {
    const { ctx, repo, decisions } = setup();
    const t = Date.now();
    expect(claimEvent(ctx, codexEventKey(push(repo, "call-1")) as string)).toBe(true);
    await expect(
      codexAdapter.handle({ ...ctx, deadlineAt: Date.now() + 100 }, push(repo, "call-1")),
    ).rejects.toThrow("did not answer in time");
    expect(Date.now() - t).toBeLessThan(1000);
    expect(decisions).toHaveLength(0);
  });

  it("still gives no output on a duplicate run of an event that cannot block", async () => {
    const { ctx, repo } = setup();
    const stop = payload(repo, "Stop", { turn_id: "turn-1" });
    expect(claimEvent(ctx, codexEventKey(stop) as string)).toBe(true);
    expect(await codexAdapter.handle(ctx, stop)).toBeUndefined();
  });

  it("answers again once the claim has expired", async () => {
    const { ctx, repo } = setup();
    expect(decision(await codexAdapter.handle(ctx, push(repo, "call-1")))).toBe("deny");
    const dir = join(ctx.tempaHome, "sessions");
    const claim = readdirSync(dir).find((f) => f.endsWith(".claim")) as string;
    const old = new Date(Date.now() - 60_000);
    utimesSync(join(dir, claim), old, old);
    expect(decision(await codexAdapter.handle(ctx, push(repo, "call-1")))).toBe("deny");
  });
});
