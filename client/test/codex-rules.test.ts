// Ask on Codex (TEMPA-143): permission rules as execpolicy prefix rules, and the hook leaving an ask to Codex's
// own prompt where a rendered rule covers the command.
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import type { Decision, Profile } from "../src/generated/index.js";
import type { HookOutput } from "../src/harness/adapter.js";
import { codexTrustsProject, parseCodexPayload } from "../src/harness/codex.js";
import { coveringRule, prefixRules, rulesFile } from "../src/harness/codex-rules.js";
import { codexAdapter } from "../src/harness/registry.js";
import { gitInfo } from "../src/git.js";
import { CODEX_RULES_FILE, codexRenderer } from "../src/render/codex.js";
import type { TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const PERMISSIONS = {
  allow: ["Bash(make test)"],
  ask: ["Bash(git push:*)", "Bash(npm publish)", 'Bash(echo "hi")', "Read(./.env)"],
  deny: ["Bash(rm -rf:*)", "Bash(curl example.com)", "Bash(*)"],
};

describe("permission rules as Codex prefix rules", () => {
  it("turns ask into prompt and deny prefixes into forbidden, and reports the rest", () => {
    const { rules, skipped } = prefixRules(PERMISSIONS);
    expect(rules).toEqual([
      { pattern: ["git", "push"], decision: "prompt", source: "Bash(git push:*)" },
      { pattern: ["npm", "publish"], decision: "prompt", source: "Bash(npm publish)" },
      { pattern: ["rm", "-rf"], decision: "forbidden", source: "Bash(rm -rf:*)" },
    ]);
    expect(skipped).toEqual([
      { rule: 'Bash(echo "hi")', reason: "has wildcards, quoting or shell operators" },
      { rule: "Read(./.env)", reason: "not a shell rule" },
      {
        rule: "Bash(curl example.com)",
        reason: "an exact command; a prefix rule would forbid more than it denies",
      },
      { rule: "Bash(*)", reason: "has wildcards, quoting or shell operators" },
    ]);
  });

  it("reads Claude Code's `prefix *` form as a prefix too", () => {
    expect(prefixRules({ allow: [], ask: [], deny: ["Bash(git push --force *)"] }).rules).toEqual([
      { pattern: ["git", "push", "--force"], decision: "forbidden", source: "Bash(git push --force *)" },
    ]);
  });

  it("writes Codex's prefix_rule syntax", () => {
    const { rules } = prefixRules({ allow: [], ask: ["Bash(git push:*)"], deny: [] });
    expect(rulesFile(rules, "# head")).toBe(
      [
        "# head",
        "",
        "prefix_rule(",
        '    pattern = ["git", "push"],',
        '    decision = "prompt",',
        `    justification = "Your company's Tempa profile asks before this command (Bash(git push:*)).",`,
        ")",
        "",
      ].join("\n"),
    );
  });

  it("covers a whole simple command only, never a compound one", () => {
    const { rules } = prefixRules(PERMISSIONS);
    expect(coveringRule(rules, "git push origin main", "prompt")?.source).toBe("Bash(git push:*)");
    expect(coveringRule(rules, "git pull", "prompt")).toBeUndefined();
    expect(coveringRule(rules, "make build && git push", "prompt")).toBeUndefined();
    expect(coveringRule(rules, "git push $(echo origin)", "prompt")).toBeUndefined();
    expect(coveringRule(rules, "rm -rf build", "prompt")).toBeUndefined();
  });

  it("renders .codex/rules/tempa-permissions.rules with a Tempa header", () => {
    const plan = codexRenderer.plan({ ...SIGNED_EXAMPLE, permissions: PERMISSIONS });
    const file = plan.files.find((f) => f.path === CODEX_RULES_FILE);
    expect(file?.kind).toBe("permissions");
    expect(file?.content).toMatch(/^# tempa: managed by Tempa, profile /);
    expect(file?.content).toContain('decision = "forbidden"');
    expect(plan.skipped).toContainEqual({
      asset: "permissions",
      reason: "allow rules are left to Codex's approval settings; Tempa's hook applies the policies",
    });
    expect(
      codexRenderer.plan({ ...SIGNED_EXAMPLE, permissions: { allow: [], ask: [], deny: [] } }).files,
    ).not.toContainEqual(expect.objectContaining({ path: CODEX_RULES_FILE }));
  });
});

describe("trusted projects", () => {
  it("reads Codex's trust from config.toml, and nothing else counts", () => {
    const ctx = testContext();
    expect(codexTrustsProject(ctx, "/work/bridge")).toBe(false);
    mkdirSync(join(ctx.home, ".codex"), { recursive: true });
    const config = (body: string) => writeFileSync(join(ctx.home, ".codex/config.toml"), body);
    config('[projects."/work/bridge"]\ntrust_level = "untrusted"\n');
    expect(codexTrustsProject(ctx, "/work/bridge")).toBe(false);
    config(
      'model = "x"\n\n[projects."/work/other"]\ntrust_level = "trusted"\n\n[projects."/work/bridge"]\ntrust_level = "trusted"\n',
    );
    expect(codexTrustsProject(ctx, "/work/bridge")).toBe(true);
    config('[projects."/work/bridge"]\n[other]\ntrust_level = "trusted"\n');
    expect(codexTrustsProject(ctx, "/work/bridge")).toBe(false);
  });

  // TEMPA-149: Codex CLI 0.157.1 loaded the rules of a repo inside a trusted folder ([projects."/Users/<me>/code"]).
  it("takes the nearest folder above the repo that config.toml names", () => {
    const ctx = testContext();
    mkdirSync(join(ctx.home, ".codex"), { recursive: true });
    const config = (body: string) => writeFileSync(join(ctx.home, ".codex/config.toml"), body);
    config('[projects."/work"]\ntrust_level = "trusted"\n');
    expect(codexTrustsProject(ctx, "/work/bridge")).toBe(true);
    config(
      '[projects."/work"]\ntrust_level = "trusted"\n\n[projects."/work/bridge"]\ntrust_level = "untrusted"\n',
    );
    expect(codexTrustsProject(ctx, "/work/bridge")).toBe(false);
    config('[projects."/work/other"]\ntrust_level = "trusted"\n');
    expect(codexTrustsProject(ctx, "/work/bridge")).toBe(false);
  });
});

const ask: Decision = {
  decision: "ask",
  reason: "pushing needs a second look",
  guidance: "Say which branch.",
  policy_ids: ["universal/git"],
  bundle_version: "v1",
};

interface Setup {
  ctx: TestContext;
  repo: string;
  root: string;
}

function setup(profile: Partial<Profile> = { permissions: PERMISSIONS }, trusted = true): Setup {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_HARNESS_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, profile) });
  cp.extra["POST /v1/decide"] = () => ({ json: ask });
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  const root = gitInfo(repo)?.root ?? repo;
  if (trusted) {
    mkdirSync(join(ctx.home, ".codex"), { recursive: true });
    writeFileSync(
      join(ctx.home, ".codex/config.toml"),
      `[projects.${JSON.stringify(root)}]\ntrust_level = "trusted"\n`,
    );
  }
  return { ctx, repo, root };
}

const payload = (s: Setup, event: string, extra: Record<string, unknown> = {}) =>
  parseCodexPayload(
    JSON.stringify({
      hook_event_name: event,
      session_id: "019a3c1e-7b2d-7c40-9f1e-3a5b6c7d8e9f",
      cwd: s.repo,
      model: "gpt-5-codex",
      transcript_path: null,
      permission_mode: "default",
      ...extra,
    }),
  );

let call = 0;

const shell = (s: Setup, command: string, mode = "default") =>
  codexAdapter.handle(
    s.ctx,
    payload(s, "PreToolUse", {
      tool_name: "Bash",
      tool_use_id: `call-${++call}`,
      tool_input: { command },
      permission_mode: mode,
    }),
  );

type Specific = {
  permissionDecision?: string;
  permissionDecisionReason?: string;
  additionalContext?: string;
};
const specific = (out: HookOutput): Specific =>
  ((out as { hookSpecificOutput?: Specific } | undefined)?.hookSpecificOutput ?? {}) as Specific;

describe("an ask in Codex", () => {
  it("is left to Codex's prompt when a rendered prompt rule covers the command", async () => {
    const s = setup();
    await codexAdapter.handle(s.ctx, payload(s, "SessionStart", { source: "startup" }));
    const out = await shell(s, "git push origin main");
    expect(specific(out).permissionDecision).toBeUndefined();
    expect(specific(out).additionalContext).toBe("Say which branch.");
  });

  it("is a deny with the way on when no rule covers it, or Codex would not prompt", async () => {
    const s = setup();
    await codexAdapter.handle(s.ctx, payload(s, "SessionStart", { source: "startup" }));
    for (const out of [
      await shell(s, "git pull"),
      await shell(s, "make build && git push"),
      await shell(s, "git push origin main", "bypassPermissions"),
    ]) {
      expect(specific(out).permissionDecision).toBe("deny");
      expect(specific(out).permissionDecisionReason).toContain("To go on");
    }
  });

  it("is a deny when Codex does not trust the project, since it would not load the rules", async () => {
    const s = setup({ permissions: PERMISSIONS }, false);
    await codexAdapter.handle(s.ctx, payload(s, "SessionStart", { source: "startup" }));
    expect(specific(await shell(s, "git push origin main")).permissionDecision).toBe("deny");
  });

  it("is a deny when the rules file was never rendered", async () => {
    const s = setup();
    expect(specific(await shell(s, "git push origin main")).permissionDecision).toBe("deny");
  });
});
