// Policy exceptions (TEMPA-278): the same table as the server (schema/examples/policy-exceptions.json), and the
// hook applying them to a shell decision, whichever side took it.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import type { Decision, PolicyException, Profile } from "../src/generated/index.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import { readSpool } from "../src/hook/state.js";
import { waive } from "../src/policy/exceptions.js";
import { repoContext, syncProfile } from "../src/sync.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

interface Case {
  name: string;
  command: string;
  decision: Decision["decision"];
  policy_ids: string[];
  expect: { decision: string; policy_ids: string[] };
}

const TABLE = JSON.parse(
  readFileSync(new URL("../../schema/examples/policy-exceptions.json", import.meta.url), "utf8"),
) as { exceptions: Omit<PolicyException, "why">[]; cases: Case[] };

const WHY = { node: "devleaps.team", mode: "extendable" as const, version: "v1" };
const EXCEPTIONS: PolicyException[] = TABLE.exceptions.map((e) => ({ ...e, why: WHY }));

describe("policy exceptions, the shared table", () => {
  for (const c of TABLE.cases) {
    it(c.name, () => {
      const decision: Decision = {
        decision: c.decision,
        reason: "r",
        guidance: null,
        policy_ids: c.policy_ids,
        bundle_version: "v1",
      };
      const out = waive(decision, EXCEPTIONS, c.command);
      expect([out.decision, out.policy_ids]).toEqual([c.expect.decision, c.expect.policy_ids]);
    });
  }
});

function hook(decision: Decision, exceptions: PolicyException[] | null) {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const profile: Partial<Profile> = { policies: { ...SIGNED_EXAMPLE.policies, wasm: null, exceptions } };
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, profile) });
  cp.extra["POST /v1/decide"] = () => ({ json: decision });
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  const repo = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
  return { ctx, repo };
}

const payload = (repo: string, command: string): HookPayload =>
  JSON.parse(
    JSON.stringify({
      ...JSON.parse(
        readFileSync(new URL("./fixtures/claude-code/pre-tool-use-bash.json", import.meta.url), "utf8"),
      ),
      cwd: repo,
      tool_input: { command, description: "x" },
    }),
  ) as HookPayload;

const denied = (ids: string[]): Decision => ({
  decision: "deny",
  reason: "no",
  guidance: null,
  policy_ids: ids,
  bundle_version: "v1",
});

describe("the hook applies the profile's exceptions", () => {
  it("lets a waived deny through and records the exception", async () => {
    const { ctx, repo } = hook(denied(["tf_guardrails"]), EXCEPTIONS);
    await syncProfile(ctx, repoContext(repo));
    // An allow is no decision in Claude Code: its own permissions decide (TEMPA-213).
    expect(await handleClaudeCodeHook(ctx, payload(repo, "terraform plan -out x"))).toBeUndefined();
    const record = readSpool(ctx)
      .flatMap((f) => f.records)
      .find((r) => r.event === "policy.decision");
    expect(record?.attributes).toMatchObject({
      decision: "allow",
      policy_ids: ["tempa/exception", "tf_guardrails"],
    });
  });

  it("keeps a deny by a policy the exception does not name", async () => {
    const { ctx, repo } = hook(denied(["universal"]), EXCEPTIONS);
    await syncProfile(ctx, repoContext(repo));
    const out = (await handleClaudeCodeHook(ctx, payload(repo, "terraform plan"))) as {
      hookSpecificOutput: Record<string, string>;
    };
    expect(out.hookSpecificOutput.permissionDecision).toBe("deny");
  });

  it("keeps a deny without exceptions in the profile", async () => {
    const { ctx, repo } = hook(denied(["tf_guardrails"]), null);
    await syncProfile(ctx, repoContext(repo));
    const out = (await handleClaudeCodeHook(ctx, payload(repo, "terraform plan"))) as {
      hookSpecificOutput: Record<string, string>;
    };
    expect(out.hookSpecificOutput.permissionDecision).toBe("deny");
  });
});
