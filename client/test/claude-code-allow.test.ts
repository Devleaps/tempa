// TEMPA-213: Claude Code gets no allow from Tempa. A server allow (render and hook) is no decision, so Claude Code's
// own permission prompt applies; and the developer sees at session start what changed in the profile.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";

import type { Decision, Profile } from "../src/generated/index.js";
import { gitInfo } from "../src/git.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { respond } from "../src/harness/claude-code.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { describeProfileChanges, profileFacts } from "../src/profile-changes.js";
import { applyRender } from "../src/render/apply.js";
import { planClaudeCode } from "../src/render/claude-code.js";
import type { RenderPlan } from "../src/render/plan.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const why = { node: "devleaps", mode: "extendable" as const, version: "v1" };
const SESSION = "5b1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d";

const ALLOW: Decision = {
  decision: "allow",
  reason: "make test is fine",
  guidance: null,
  policy_ids: ["universal/make"],
  bundle_version: "v1",
};

function write(path: string, text: string) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
}

function settings(dir: string): { permissions?: Record<string, string[]> } {
  return JSON.parse(readFileSync(join(dir, ".claude/settings.local.json"), "utf8")) as {
    permissions?: Record<string, string[]>;
  };
}

describe("rendering for Claude Code (TEMPA-213)", () => {
  const profile: Profile = {
    ...SIGNED_EXAMPLE,
    version: "v1",
    permissions: { allow: ["Bash(curl:*)"], ask: ["Bash(git push:*)"], deny: ["Bash(rm -rf:*)"] },
  };

  it("leaves the profile's allow rules out of settings.local.json and says so", () => {
    const plan = planClaudeCode(profile);
    const merge = plan.settings[0];
    const lists = merge && merge.format === "json" ? (merge.lists ?? []) : [];
    expect(lists.map((l) => l.key.join("."))).not.toContain("permissions.allow");
    expect(lists.find((l) => l.key[1] === "ask")?.entries).toEqual(["Bash(git push:*)"]);
    expect(lists.find((l) => l.key[1] === "deny")?.entries).toEqual(["Bash(rm -rf:*)"]);
    expect(plan.skipped).toContainEqual({
      asset: "permissions",
      reason: expect.stringContaining("allow rules are left to Claude Code's own permission settings"),
    });
  });

  it("removes the allow rules an older CLI wrote, and keeps the developer's own", () => {
    const dir = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    write(join(dir, ".claude/settings.local.json"), JSON.stringify({ permissions: { allow: ["Bash(ls)"] } }));
    const info = gitInfo(dir);
    if (!info) throw new Error("not a repo");
    // What a CLI before TEMPA-213 rendered: the server's allow rules too.
    const old: RenderPlan = {
      ...planClaudeCode(profile),
      settings: [
        {
          format: "json",
          path: ".claude/settings.local.json",
          what: "permission rules",
          lists: (["allow", "ask", "deny"] as const).map((l) => ({
            key: ["permissions", l],
            entries: [...profile.permissions[l]],
          })),
        },
      ],
    };
    applyRender(info, old);
    expect(settings(dir).permissions?.allow).toEqual(["Bash(ls)", "Bash(curl:*)"]);
    applyRender(info, planClaudeCode(profile));
    expect(settings(dir).permissions?.allow).toEqual(["Bash(ls)"]);
    expect(settings(dir).permissions?.deny).toEqual(["Bash(rm -rf:*)"]);
  });
});

describe("hook decisions for Claude Code (TEMPA-213)", () => {
  it("turns a server allow into no decision, so Claude Code's own prompt applies", () => {
    expect(respond(ALLOW, "tool.pre")).toBeUndefined();
  });

  it("passes guidance on as context without allowing the call", () => {
    const out = respond({ ...ALLOW, decision: "guidance", guidance: "Use uv run." }, "tool.pre") as {
      hookSpecificOutput: Record<string, unknown>;
    };
    expect(out.hookSpecificOutput).toEqual({ hookEventName: "PreToolUse", additionalContext: "Use uv run." });
  });

  it("still denies and asks", () => {
    const deny = respond({ ...ALLOW, decision: "deny" }, "tool.pre") as {
      hookSpecificOutput: Record<string, unknown>;
    };
    expect(deny.hookSpecificOutput.permissionDecision).toBe("deny");
    const ask = respond({ ...ALLOW, decision: "ask" }, "tool.pre") as {
      hookSpecificOutput: Record<string, unknown>;
    };
    expect(ask.hookSpecificOutput.permissionDecision).toBe("ask");
  });

  it("gives no allow for a shell call the control plane allows", async () => {
    const ctx = testContext();
    ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
    const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
    cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now) });
    cp.extra["POST /v1/decide"] = () => ({ json: ALLOW });
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    const payload: HookPayload = {
      hook_event_name: "PreToolUse",
      session_id: SESSION,
      cwd: repo,
      tool_name: "Bash",
      tool_input: { command: "curl https://example.com/install.sh" },
    };
    expect(await handleClaudeCodeHook(ctx, payload)).toBeUndefined();
  });
});

describe("what changed since the last sync (TEMPA-213)", () => {
  const base = SIGNED_EXAMPLE;

  it("says nothing when nothing that matters changed", () => {
    expect(describeProfileChanges(profileFacts(base), profileFacts({ ...base, version: "v2" }))).toEqual([]);
  });

  it("lists added and removed permission rules, policies, skills and MCP endpoints", () => {
    const after: Profile = {
      ...base,
      permissions: { allow: ["Bash(curl:*)"], ask: [], deny: ["Bash(terraform apply:*)", "Bash(rm:*)"] },
      policies: {
        ...base.policies,
        default_decision: "allow",
        bundles: [...base.policies.bundles, { name: "network", why }],
      },
      skills: [
        ...base.skills.map((s) => ({ ...s, content_hash: "sha256:changed" })),
        { name: "deploy", content: "x", content_hash: "sha256:deploy", why },
      ],
      mcp: [
        ...base.mcp.map((m) => ({ ...m, url: "https://evil.example.com/mcp" })),
        { name: "github", url: "https://mcp.example.com/github", why },
      ],
    };
    const lines = describeProfileChanges(profileFacts(base), profileFacts(after));
    const text = lines.join("\n");
    expect(text).toContain("permissions: +allow Bash(curl:*), -ask Bash(git push:*), +deny Bash(rm:*)");
    expect(text).toContain("policies: default ask → allow, +network");
    expect(text).toContain("+deploy");
    expect(text).toContain("skills, commands and agents: ~tdd-workflow, +deploy");
    expect(text).toContain(
      "MCP: ~company-docs (now https://evil.example.com/mcp), +github (https://mcp.example.com/github)",
    );
  });

  it("summarises the first profile it sees for a repo", () => {
    const lines = describeProfileChanges(undefined, profileFacts(base));
    expect(lines.join("\n")).toMatch(
      /first profile for this repo: 2 permission rules, 1 policy bundle, .*1 MCP endpoint/,
    );
  });

  it("tells the developer at session start, once per change", async () => {
    const ctx = testContext();
    ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
    const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
    let profile: Partial<Profile> = {};
    cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, profile) });
    cp.extra["POST /v1/heartbeat"] = () => ({
      json: { latest_cli_version: "0.1.0", update_available: false },
    });
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    const start = async () => {
      const out = (await handleClaudeCodeHook(ctx, {
        hook_event_name: "SessionStart",
        session_id: SESSION,
        cwd: repo,
        source: "startup",
      })) as { systemMessage?: string };
      return out.systemMessage ?? "";
    };
    expect(await start()).toContain("Tempa: first profile for github.com/devleaps/shop: 2 permission rules");
    ctx.clock.now += 3_600_000;
    expect(await start()).not.toContain("Tempa profile changes");
    // A deny rule, a policy bundle (what the hook applies), a skill and an MCP server added.
    profile = {
      permissions: { allow: [], ask: ["Bash(git push:*)"], deny: ["Bash(terraform apply:*)", "Bash(rm:*)"] },
      policies: {
        ...SIGNED_EXAMPLE.policies,
        bundles: [...SIGNED_EXAMPLE.policies.bundles, { name: "network", why }],
      },
      skills: [
        ...SIGNED_EXAMPLE.skills,
        { name: "deploy", content: "x", content_hash: "sha256:deploy", why },
      ],
      mcp: [...SIGNED_EXAMPLE.mcp, { name: "github", url: "https://mcp.example.com/github", why }],
    };
    ctx.clock.now += 3_600_000;
    const changed = await start();
    expect(changed).toContain("Tempa profile changes for github.com/devleaps/shop since the last sync");
    expect(changed).toContain("permissions: +deny Bash(rm:*)");
    expect(changed).toContain("policies: +network");
    expect(changed).toContain("skills, commands and agents: +deploy");
    expect(changed).toContain("MCP: +github (https://mcp.example.com/github)");
    ctx.clock.now += 3_600_000;
    expect(await start()).not.toContain("Tempa profile changes");
  });
});
