// Ask on Gemini (TEMPA-153): the profile's permission rules as Gemini Policy Engine rules in the user's policies, and
// the hook leaving an ask to them on a Gemini CLI that cannot ask from its hooks.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";

import type { Decision, Profile } from "../src/generated/index.js";
import type { HookOutput } from "../src/harness/adapter.js";
import { geminiHeadless, parseGeminiPayload } from "../src/harness/gemini.js";
import { GEMINI_USER_POLICY, geminiPolicyAsks, policyOrigin } from "../src/harness/gemini-rules.js";
import { geminiAdapter } from "../src/harness/registry.js";
import { applyRender } from "../src/render/apply.js";
import { geminiRenderer } from "../src/render/gemini.js";
import { gitInfo } from "../src/git.js";
import type { TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const PERMISSIONS: Profile["permissions"] = {
  allow: ["Bash(make test)"],
  ask: ["Bash(git push:*)", "Bash(make deploy)", "Bash(rm -rf *)", "Read(./secrets/**)"],
  deny: ["Bash(curl:*)", "Bash(sudo reboot)"],
};
const PROFILE: Profile = { ...SIGNED_EXAMPLE, version: "rules-1", permissions: PERMISSIONS };

const policyOf = (profile: Profile) =>
  geminiRenderer.plan(profile).files.find((f) => f.path === GEMINI_USER_POLICY);

describe("Gemini policies from the permission rules", () => {
  it("renders ask as ask_user and deny prefixes as deny, at the user level, with its origin", () => {
    const file = policyOf(PROFILE);
    expect(file).toMatchObject({ target: "user", kind: "permissions", asset: "permissions" });
    const text = file?.content ?? "";
    expect(text).toMatch(/^# tempa: managed by Tempa, profile rules-1/);
    expect(text).toContain(policyOrigin(PROFILE));
    expect(text).toContain(
      [
        "# Bash(git push:*)",
        "[[rule]]",
        'toolName = "run_shell_command"',
        "commandPrefix = 'git push'",
        'decision = "ask_user"',
        "priority = 900",
      ].join("\n"),
    );
    expect(text).toContain("commandPrefix = 'make deploy'");
    expect(text).toContain(["commandPrefix = 'curl'", 'decision = "deny"', "priority = 950"].join("\n"));
    expect(text).not.toContain("sudo reboot");
    expect(text).not.toContain("make test");
  });

  it("reports what a prefix rule cannot express, and leaves allow rules to Gemini", () => {
    const reasons = geminiRenderer.plan(PROFILE).skipped.filter((s) => s.asset === "permissions");
    expect(policyOf(PROFILE)?.content).toContain("commandPrefix = 'rm -rf'");
    expect(reasons.map((r) => r.reason)).toEqual([
      "Read(./secrets/**): not a shell rule",
      "Bash(sudo reboot): an exact command; a prefix rule would forbid more than it denies",
      "allow rules are left to Gemini's approval settings; Tempa's hook applies the policies",
    ]);
  });

  it("writes no policy file without rules", () => {
    expect(policyOf({ ...PROFILE, permissions: { allow: [], ask: [], deny: [] } })).toBeUndefined();
  });

  it("knows a command is asked about only from this profile's own file, and never a compound one", () => {
    const text = policyOf(PROFILE)?.content;
    expect(geminiPolicyAsks(PROFILE, "git push origin main", text)).toBe(true);
    expect(geminiPolicyAsks(PROFILE, "git push && rm -rf /", text)).toBe(false);
    expect(geminiPolicyAsks(PROFILE, "git status", text)).toBe(false);
    expect(geminiPolicyAsks({ ...PROFILE, version: "rules-2" }, "git push", text)).toBe(false);
    expect(geminiPolicyAsks(PROFILE, "git push", undefined)).toBe(false);
  });
});

function setup(decision: Decision): { ctx: TestContext; repo: string } {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_HARNESS_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, { permissions: PERMISSIONS }) });
  cp.extra["POST /v1/decide"] = () => ({ json: decision });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  return { ctx, repo: gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" }) };
}

const write = (path: string, text: string) => {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
};

const call = (cwd: string, command: string) =>
  parseGeminiPayload(
    JSON.stringify({
      session_id: "s1",
      cwd,
      hook_event_name: "BeforeTool",
      timestamp: new Date().toISOString(),
      tool_name: "run_shell_command",
      tool_input: { command },
    }),
  );

type Out = { decision?: string; reason?: string } | undefined;

describe("an ask on a Gemini CLI that cannot ask from its hooks", () => {
  const ask: Decision = {
    decision: "ask",
    reason: "pushes need a look",
    guidance: null,
    policy_ids: ["universal/git"],
    bundle_version: "v1",
  };

  it("is left to Gemini's Policy Engine where the rendered rule covers the command", async () => {
    const s = setup(ask);
    write(join(s.ctx.tempaHome, "state.json"), JSON.stringify({ gemini_version: "0.30.0" }));
    await geminiAdapter.handle(s.ctx, { ...call(s.repo, "x"), hook_event_name: "SessionStart" });
    const policy = readFileSync(join(s.ctx.home, GEMINI_USER_POLICY), "utf8");
    expect(policy).toContain("commandPrefix = 'git push'");
    expect((await geminiAdapter.handle(s.ctx, call(s.repo, "git push origin main"))) as Out).toBeUndefined();
  });

  it("is a deny with the way on where no rule covers it, or the policy file is another profile's", async () => {
    const s = setup(ask);
    write(join(s.ctx.tempaHome, "state.json"), JSON.stringify({ gemini_version: "0.30.0" }));
    await geminiAdapter.handle(s.ctx, { ...call(s.repo, "x"), hook_event_name: "SessionStart" });
    const compound = (await geminiAdapter.handle(s.ctx, call(s.repo, "git push; ls"))) as Out;
    expect(compound?.decision).toBe("deny");
    expect(compound?.reason).toContain("To go on");
    write(join(s.ctx.home, GEMINI_USER_POLICY), "# another repo's rules\n");
    expect(((await geminiAdapter.handle(s.ctx, call(s.repo, "git push"))) as Out)?.decision).toBe("deny");
  });

  it("is Gemini's own ask from the hook on v0.36.0 and newer, rule or not", async () => {
    const s = setup(ask);
    write(join(s.ctx.tempaHome, "state.json"), JSON.stringify({ gemini_version: "0.66.0" }));
    await geminiAdapter.handle(s.ctx, { ...call(s.repo, "x"), hook_event_name: "SessionStart" });
    const out = (await geminiAdapter.handle(s.ctx, call(s.repo, "git push"))) as HookOutput as Out;
    expect(out?.decision).toBe("ask");
  });
});

describe("an ask in a headless Gemini session", () => {
  const ask: Decision = {
    decision: "ask",
    reason: "pushes need a look",
    guidance: null,
    policy_ids: ["universal/git"],
    bundle_version: "v1",
  };

  it.each([
    [{ CI: "true" }, undefined, true],
    [{ GITHUB_ACTIONS: "true" }, true, true],
    [{}, false, true],
    [{}, true, false],
    [{ CI: "1" }, undefined, false],
    [{}, undefined, false],
  ] as const)("is told from env %j and a terminal %s: headless %s", (env, terminal, headless) => {
    expect(geminiHeadless({ env, hasTerminal: () => terminal })).toBe(headless);
  });

  it.each([
    ["in CI", (ctx: TestContext) => (ctx.env.CI = "true")],
    ["without a terminal", (ctx: TestContext) => (ctx.hasTerminal = () => false)],
  ])(
    "is a deny with the way on %s, also on v0.36.0 and newer, never a forced ask",
    async (_where, headless) => {
      const s = setup(ask);
      write(join(s.ctx.tempaHome, "state.json"), JSON.stringify({ gemini_version: "0.66.0" }));
      headless(s.ctx);
      await geminiAdapter.handle(s.ctx, { ...call(s.repo, "x"), hook_event_name: "SessionStart" });
      const out = (await geminiAdapter.handle(s.ctx, call(s.repo, "git push"))) as Out;
      expect(out?.decision).toBe("deny");
      expect(out?.reason).toContain("To go on");
    },
  );

  it("does not leave the ask to a rendered rule either: Gemini's policy would deny it without the way on", async () => {
    const s = setup(ask);
    write(join(s.ctx.tempaHome, "state.json"), JSON.stringify({ gemini_version: "0.30.0" }));
    s.ctx.env.CI = "true";
    await geminiAdapter.handle(s.ctx, { ...call(s.repo, "x"), hook_event_name: "SessionStart" });
    expect(((await geminiAdapter.handle(s.ctx, call(s.repo, "git push"))) as Out)?.decision).toBe("deny");
  });
});

describe("the policy file across repos", () => {
  it("holds the rules of the repo that rendered last, at the user level", () => {
    const home = tempDir();
    const user = { root: home, manifestPath: join(home, ".tempa/user-manifest-gemini-cli.json") };
    const repo = () => {
      const dir = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
      const info = gitInfo(dir);
      if (!info) throw new Error("not a repo");
      return info;
    };
    applyRender(repo(), geminiRenderer.plan(PROFILE), { user });
    const other = {
      ...PROFILE,
      version: "rules-2",
      permissions: { allow: [], ask: ["Bash(npm publish:*)"], deny: [] },
    };
    applyRender(repo(), geminiRenderer.plan(other), { user });
    const text = readFileSync(join(home, GEMINI_USER_POLICY), "utf8");
    expect(text).toContain(policyOrigin(other));
    expect(text).toContain("commandPrefix = 'npm publish'");
    expect(text).not.toContain("git push");
  });
});
