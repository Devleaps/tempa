import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";

import {
  accountEnv,
  detectAccount,
  lastAccount,
  readAttestation,
  rememberAccount,
} from "../src/account/detect.js";
import type { AccountKind, AccountSignal, AccountSignals, AuthMethod } from "../src/account/kind.js";
import {
  ACCOUNT_ENV,
  classifyAccount,
  managedSettingsPath,
  parseAuthStatus,
  parseManagedLogin,
} from "../src/account/kind.js";
import type { AccountPolicy } from "../src/account/policy.js";
import { DEFAULT_ACCOUNT_POLICY, accountPolicy, checkAccount } from "../src/account/policy.js";
import { run } from "../src/cli.js";
import type { Decision, Profile } from "../src/generated/index.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import type { TestContext } from "./helpers.js";
import { FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo, makeProfile } from "./profiles.js";

const SECRET = "sk-ant-api03-zz-test-never-read";

function signals(overrides: Partial<AccountSignals> = {}): AccountSignals {
  return { harness: "claude-code", env: {}, authMethod: null, managed: null, ...overrides };
}

const PINNED = { orgPinned: true, method: "claudeai" };

describe("classifyAccount", () => {
  const table: [string, Partial<AccountSignals>, AccountKind, AccountSignal][] = [
    ["Codex", { harness: "codex", env: { ANTHROPIC_API_KEY: "1" } }, "unknown", "other_harness"],
    ["Bedrock", { env: { CLAUDE_CODE_USE_BEDROCK: "1" } }, "cloud", "cloud_env"],
    [
      "Vertex beats an API key",
      { env: { CLAUDE_CODE_USE_VERTEX: "true", ANTHROPIC_API_KEY: "1" } },
      "cloud",
      "cloud_env",
    ],
    ["Foundry", { env: { CLAUDE_CODE_USE_FOUNDRY: "1" } }, "cloud", "cloud_env"],
    ["Claude Platform on AWS", { env: { CLAUDE_CODE_USE_ANTHROPIC_AWS: "1" } }, "cloud", "cloud_env"],
    ["cloud variable set to 0", { env: { CLAUDE_CODE_USE_BEDROCK: "0" } }, "unknown", "no_signal"],
    ["auth status third_party", { authMethod: "third_party" }, "cloud", "auth_status"],
    ["auth status api_key", { authMethod: "api_key" }, "api_key", "auth_status"],
    ["auth status api_key_helper", { authMethod: "api_key_helper" }, "api_key", "auth_status"],
    ["auth status none", { authMethod: "none" }, "unknown", "not_logged_in"],
    ["claude.ai login, unpinned", { authMethod: "claude.ai" }, "unknown", "subscription"],
    [
      "claude.ai login, organisation pinned",
      { authMethod: "claude.ai", managed: PINNED },
      "team_or_enterprise",
      "managed_org",
    ],
    [
      "claude.ai login, pinned without a method",
      { authMethod: "claude.ai", managed: { orgPinned: true, method: null } },
      "team_or_enterprise",
      "managed_org",
    ],
    ["setup-token, even pinned", { authMethod: "oauth_token", managed: PINNED }, "unknown", "subscription"],
    [
      "auth status beats the API key variable",
      { authMethod: "claude.ai", env: { ANTHROPIC_API_KEY: "1" } },
      "unknown",
      "subscription",
    ],
    ["no status: gateway token", { env: { ANTHROPIC_AUTH_TOKEN: "1" } }, "api_key", "gateway_token"],
    ["no status: API key", { env: { ANTHROPIC_API_KEY: "1" } }, "api_key", "api_key_env"],
    ["no status: OAuth token", { env: { CLAUDE_CODE_OAUTH_TOKEN: "1" } }, "unknown", "subscription"],
    ["no status: org pinned to claude.ai logins", { managed: PINNED }, "team_or_enterprise", "managed_org"],
    [
      "no status: org pinned, console method",
      { managed: { orgPinned: true, method: "console" } },
      "unknown",
      "no_signal",
    ],
    ["nothing at all", {}, "unknown", "no_signal"],
  ];

  it.each(table)("%s", (_name, input, kind, signal) => {
    expect(classifyAccount(signals(input))).toEqual({ kind, signal });
  });

  it("never says personal: no documented signal tells the plan", () => {
    const methods: (AuthMethod | null)[] = [
      null,
      "none",
      "claude.ai",
      "oauth_token",
      "api_key",
      "api_key_helper",
      "third_party",
    ];
    for (const authMethod of methods) {
      for (const managed of [null, PINNED]) {
        expect(classifyAccount(signals({ authMethod, managed })).kind).not.toBe("personal");
      }
    }
  });
});

describe("parsing the documented sources", () => {
  it("keeps only authMethod from claude auth status", () => {
    const stdout = JSON.stringify({ loggedIn: true, authMethod: "claude.ai", email: "dev@example.com" });
    expect(parseAuthStatus(stdout)).toBe("claude.ai");
    expect(parseAuthStatus(JSON.stringify({ authMethod: "something_new" }))).toBeNull();
    expect(parseAuthStatus("Logged in as dev@example.com")).toBeNull();
    expect(parseAuthStatus("null")).toBeNull();
  });

  it("reads whether the managed settings pin an organisation", () => {
    expect(parseManagedLogin('{"forceLoginOrgUUID": "4f1c0f3e-0000-4000-8000-000000000000"}')).toEqual({
      orgPinned: true,
      method: null,
    });
    expect(parseManagedLogin('{"forceLoginOrgUUID": ["a"], "forceLoginMethod": "claudeai"}')).toEqual({
      orgPinned: true,
      method: "claudeai",
    });
    expect(parseManagedLogin('{"forceLoginOrgUUID": []}')).toEqual({ orgPinned: false, method: null });
    expect(parseManagedLogin('{"forceLoginOrgUUID": " "}')).toEqual({ orgPinned: false, method: null });
    expect(parseManagedLogin("[1]")).toBeNull();
    expect(parseManagedLogin("not json")).toBeNull();
  });

  it("uses the documented managed settings path per platform", () => {
    expect(managedSettingsPath("darwin")).toBe(
      "/Library/Application Support/ClaudeCode/managed-settings.json",
    );
    expect(managedSettingsPath("linux")).toBe("/etc/claude-code/managed-settings.json");
    expect(managedSettingsPath("win32")).toBe("C:\\Program Files\\ClaudeCode\\managed-settings.json");
  });
});

describe("no secret is ever read", () => {
  /** An environment that records every key read from it. */
  function recordingEnv(values: Record<string, string>): {
    env: Record<string, string | undefined>;
    read: Set<string>;
  } {
    const read = new Set<string>();
    const env = new Proxy(values as Record<string, string | undefined>, {
      get(target, key) {
        if (typeof key === "string") read.add(key);
        return target[key as string];
      },
      ownKeys() {
        throw new Error("the account detection must not enumerate the environment");
      },
    });
    return { env, read };
  }

  it("reads only allow-listed variables, and passes on no secret value", async () => {
    const { env, read } = recordingEnv({
      ANTHROPIC_API_KEY: SECRET,
      ANTHROPIC_AUTH_TOKEN: SECRET,
      CLAUDE_CODE_OAUTH_TOKEN: SECRET,
      AWS_SECRET_ACCESS_KEY: SECRET,
      GITHUB_TOKEN: SECRET,
    });
    const ctx = testContext();
    ctx.env = env;
    const files: string[] = [];
    const account = await detectAccount(ctx, "claude-code", {
      authStatus: () => Promise.resolve(null),
      readFile: (path) => {
        files.push(path);
        throw new Error("ENOENT");
      },
    });
    expect(account).toEqual({ kind: "api_key", signal: "gateway_token" });
    const allowed = new Set([
      ...ACCOUNT_ENV,
      "TEMPA_SKIP_CLAUDE_AUTH_STATUS",
      "TEMPA_CLAUDE_MANAGED_SETTINGS",
    ]);
    expect([...read].filter((k) => !allowed.has(k))).toEqual([]);
    expect(files).toEqual(["/etc/claude-code/managed-settings.json"]);
    expect(JSON.stringify(accountEnv(env))).not.toContain(SECRET);

    rememberAccount(ctx, account);
    expect(readFileSync(join(ctx.tempaHome, "account.json"), "utf8")).not.toContain(SECRET);
  });

  it("asks claude auth status unless told not to, and never reads anything else for it", async () => {
    const ctx = testContext();
    delete ctx.env.TEMPA_SKIP_CLAUDE_AUTH_STATUS;
    let asked = 0;
    const account = await detectAccount(ctx, "claude-code", {
      authStatus: () => {
        asked += 1;
        return Promise.resolve(JSON.stringify({ authMethod: "api_key_helper", email: "dev@example.com" }));
      },
    });
    expect(asked).toBe(1);
    expect(account).toEqual({ kind: "api_key", signal: "auth_status" });
    rememberAccount(ctx, account);
    expect(readFileSync(join(ctx.tempaHome, "account.json"), "utf8")).not.toContain("example.com");
  });

  it("does not look at Claude's signals for another harness", async () => {
    const ctx = testContext();
    ctx.env.ANTHROPIC_API_KEY = SECRET;
    expect(
      await detectAccount(ctx, "codex", {
        readFile: () => {
          throw new Error("read");
        },
      }),
    ).toEqual({
      kind: "unknown",
      signal: "other_harness",
    });
  });
});

describe("account policy", () => {
  const strict: AccountPolicy = {
    allowed_kinds: ["api_key", "cloud", "team_or_enterprise"],
    on_violation: "block",
    require_training_attestation: false,
  };
  const unknownSub = { kind: "unknown" as const, signal: "subscription" as const };
  const attested = {
    no_training: true as const,
    attested_at: "2026-10-17T12:00:00.000Z",
    cli_version: "0.4.44",
  };

  function withPolicy(value: unknown): Profile {
    return makeProfile(Date.parse("2026-10-17T12:00:00Z"), {
      settings: { account_policy: { value, why: { node: "devleaps", mode: "locked", version: "v" } } },
    });
  }

  it("defaults to everything allowed, inform, no attestation", () => {
    expect(accountPolicy(undefined)).toEqual(DEFAULT_ACCOUNT_POLICY);
    expect(accountPolicy(withPolicy(null))).toEqual(DEFAULT_ACCOUNT_POLICY);
    expect(
      accountPolicy(withPolicy({ on_violation: "explode", allowed_kinds: ["api_key", "bogus"] })),
    ).toEqual({
      ...DEFAULT_ACCOUNT_POLICY,
      allowed_kinds: ["api_key"],
    });
    expect(checkAccount(DEFAULT_ACCOUNT_POLICY, unknownSub, null)).toMatchObject({
      enforce: null,
      message: null,
      context: null,
    });
  });

  it.each([
    ["inform", null],
    ["ask", "ask"],
    ["block", "block"],
  ] as const)("on_violation %s enforces %s", (onViolation, enforce) => {
    const check = checkAccount({ ...strict, on_violation: onViolation }, unknownSub, null);
    expect(check.disallowed).toBe(true);
    expect(check.enforce).toBe(enforce);
    expect(check.message).toContain("does not allow");
    expect(check.message).toContain("/login");
    // The public docs page, not the file in the private repository (TEMPA-116).
    expect(check.message).toContain("https://tempa.devleaps.nl/docs/accounts");
    expect(check.context).toContain("Tempa account check");
  });

  it("lets an allowed kind through", () => {
    expect(checkAccount(strict, { kind: "cloud", signal: "cloud_env" }, null).message).toBeNull();
  });

  it("asks for the training attestation only where a consumer account is possible", () => {
    const policy = { ...DEFAULT_ACCOUNT_POLICY, require_training_attestation: true };
    const missing = checkAccount(policy, unknownSub, null);
    expect(missing).toMatchObject({ disallowed: false, attestationMissing: true, enforce: null });
    expect(missing.message).toContain("tempa attest --no-training");
    expect(missing.message).toContain("claude.ai/settings/data-privacy-controls");
    expect(checkAccount(policy, unknownSub, attested).message).toBeNull();
    expect(
      checkAccount(policy, { kind: "team_or_enterprise", signal: "managed_org" }, null).message,
    ).toBeNull();
    expect(checkAccount({ ...policy, on_violation: "block" }, unknownSub, null).enforce).toBe("block");
  });

  it("words the notice for the harness the session runs in (TEMPA-162)", () => {
    const copilot = { kind: "unknown" as const, signal: "other_harness" as const };
    const both = { ...strict, require_training_attestation: true };
    const message = checkAccount(both, copilot, null, "copilot").message ?? "";
    expect(message).toContain("this session uses GitHub Copilot, whose account Tempa cannot identify");
    expect(message).toContain("which Tempa can only check in Claude Code");
    expect(message).toContain("If you stay on GitHub Copilot: Check at https://github.com/settings/copilot");
    expect(message).not.toContain("/login");
    expect(message).not.toContain("claude.ai");
    const attest = checkAccount(
      { ...DEFAULT_ACCOUNT_POLICY, require_training_attestation: true },
      copilot,
      null,
      "copilot",
    );
    expect(attest.message).toContain("model training is off for the GitHub Copilot account you code with");
    // Claude Code's wording is unchanged.
    expect(checkAccount(both, unknownSub, null).message).toContain(
      "If you stay on a personal account: Turn model training off at https://claude.ai/settings/data-privacy-controls",
    );
  });
});

// --- the hook ----------------------------------------------------------------------------------------------

function fixture(name: string, overrides: Partial<HookPayload> = {}): HookPayload {
  const raw = JSON.parse(
    readFileSync(new URL(`./fixtures/claude-code/${name}.json`, import.meta.url), "utf8"),
  ) as HookPayload;
  return { ...raw, ...overrides };
}

const allow: Decision = {
  decision: "allow",
  reason: null,
  guidance: null,
  policy_ids: [],
  bundle_version: "v1",
};

interface Setup {
  ctx: TestContext;
  cp: FakeControlPlane;
  repo: string;
}

function setup(policy: Partial<AccountPolicy> | null, env: Record<string, string> = {}): Setup {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  Object.assign(ctx.env, env);
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  const base = makeProfile(ctx.clock.now);
  const settings = policy
    ? {
        ...base.settings,
        account_policy: { value: policy, why: { node: "devleaps", mode: "locked" as const, version: "v" } },
      }
    : base.settings;
  cp.extra["GET /v1/profile"] = () => ({ json: makeProfile(ctx.clock.now, { settings }) });
  cp.extra["POST /v1/decide"] = () => ({ json: allow });
  cp.extra["POST /v1/heartbeat"] = () => ({ json: { latest_cli_version: "0.1.0", update_available: false } });
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  return { ctx, cp, repo: gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" }) };
}

interface StartOutput {
  hookSpecificOutput: { additionalContext: string };
  systemMessage?: string;
}

async function start({ ctx, repo }: Setup): Promise<StartOutput> {
  return (await handleClaudeCodeHook(ctx, fixture("session-start", { cwd: repo }))) as StartOutput;
}

async function decision(s: Setup, tool: Partial<HookPayload>): Promise<string | undefined> {
  const out = (await handleClaudeCodeHook(s.ctx, fixture("pre-tool-use-bash", { cwd: s.repo, ...tool }))) as
    { hookSpecificOutput: { permissionDecision?: string } } | undefined;
  return out?.hookSpecificOutput.permissionDecision ?? NO_DECISION;
}

/** Tempa lets the call through by not deciding: Claude Code's own permissions decide (TEMPA-213). */
const NO_DECISION = "no decision";

/** Only the first-profile line that every first session in a repo shows (TEMPA-213). */
const FIRST_PROFILE_ONLY = /^Tempa: first profile for [^:]+: [^;]+\.$/;

const READ = { tool_name: "Read", tool_input: { file_path: "README.md" } };
const BASH = { tool_name: "Bash", tool_input: { command: "make test", description: "x" } };
const STRICT = { allowed_kinds: ["api_key", "cloud", "team_or_enterprise"] as AccountKind[] };

describe("SessionStart account check", () => {
  it("says nothing with the default policy", async () => {
    const s = setup(null);
    const out = await start(s);
    expect(out.systemMessage).toMatch(FIRST_PROFILE_ONLY);
    expect(out.hookSpecificOutput.additionalContext).not.toContain("account");
    expect(await decision(s, BASH)).toBe(NO_DECISION);
  });

  it("informs without enforcing", async () => {
    const s = setup({ ...STRICT, on_violation: "inform" }, { CLAUDE_CODE_OAUTH_TOKEN: SECRET });
    const out = await start(s);
    expect(out.systemMessage).toContain("does not allow");
    expect(out.hookSpecificOutput.additionalContext).toMatch(/^Tempa account check:/);
    expect(await decision(s, BASH)).toBe(NO_DECISION);
  });

  it("blocks every tool call, read-only ones too, with the way out", async () => {
    const s = setup({ ...STRICT, on_violation: "block" });
    const out = await start(s);
    expect(out.systemMessage).toContain("Tempa denies tool calls");
    expect(await decision(s, READ)).toBe("deny");
    expect(await decision(s, BASH)).toBe("deny");
    const reason = (
      (await handleClaudeCodeHook(s.ctx, fixture("pre-tool-use-bash", { cwd: s.repo, ...BASH }))) as {
        hookSpecificOutput: { permissionDecisionReason: string };
      }
    ).hookSpecificOutput.permissionDecisionReason;
    expect(reason).toMatch(/^Tempa \(account policy\):/);
    expect(reason).toContain("/login");
  });

  it("asks once per session", async () => {
    const s = setup({ ...STRICT, on_violation: "ask" });
    await start(s);
    expect(await decision(s, BASH)).toBe("ask");
    expect(await decision(s, BASH)).toBe(NO_DECISION);
    expect(await decision(s, READ)).toBe(NO_DECISION);
    await start(s); // resumed or compacted: the same session id starts again
    expect(await decision(s, BASH)).toBe(NO_DECISION);
  });

  it("lets an allowed account through", async () => {
    const s = setup({ ...STRICT, on_violation: "block" }, { CLAUDE_CODE_USE_BEDROCK: "1" });
    expect((await start(s)).systemMessage).toMatch(FIRST_PROFILE_ONLY);
    expect(await decision(s, BASH)).toBe(NO_DECISION);
  });

  it("knows a pinned Team or Enterprise organisation from the managed settings file", async () => {
    const s = setup({ ...STRICT, on_violation: "block" });
    const path = s.ctx.env.TEMPA_CLAUDE_MANAGED_SETTINGS as string;
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, JSON.stringify({ forceLoginMethod: "claudeai", forceLoginOrgUUID: ["zz-test-org"] }));
    expect((await start(s)).systemMessage).toMatch(FIRST_PROFILE_ONLY);
    expect(lastAccount(s.ctx)).toMatchObject({ kind: "team_or_enterprise", signal: "managed_org" });
  });
});

describe("training attestation", () => {
  it("is asked for when required and missing, and recorded by tempa attest", async () => {
    const s = setup({ require_training_attestation: true, on_violation: "block" });
    expect((await start(s)).systemMessage).toContain("tempa attest --no-training");
    expect(await decision(s, BASH)).toBe("deny");

    expect(await run(["attest", "--no-training"], s.ctx)).toBe(0);
    expect(s.ctx.out.join("\n")).toContain("Recorded");
    expect(readAttestation(s.ctx)).toMatchObject({
      no_training: true,
      attested_at: "2026-10-17T12:00:00.000Z",
    });

    const second = { session_id: "zz-test-second-session" };
    const out = (await handleClaudeCodeHook(
      s.ctx,
      fixture("session-start", { cwd: s.repo, ...second }),
    )) as StartOutput;
    expect(out.systemMessage).toBeUndefined();
    expect(await decision(s, { ...BASH, ...second })).toBe(NO_DECISION);
  });

  it("can be shown and withdrawn", async () => {
    const ctx = testContext();
    expect(await run(["attest"], ctx)).toBe(0);
    expect(ctx.out.join("\n")).toContain("Training attestation: none");
    await run(["attest", "--no-training"], ctx);
    expect(await run(["attest", "--withdraw"], ctx)).toBe(0);
    expect(ctx.out.at(-1)).toBe("Attestation withdrawn.");
    expect(existsSync(join(ctx.tempaHome, "attestation.json"))).toBe(false);
    expect(await run(["attest", "--no-training", "--withdraw"], ctx)).toBe(2);
    expect(await run(["attest", "--yes"], ctx)).toBe(2);
  });
});

describe("heartbeat", () => {
  it("carries the account kind and the attestation, never who the account is", async () => {
    const s = setup(null, { ANTHROPIC_API_KEY: SECRET });
    await start(s);
    await run(["attest", "--no-training"], s.ctx);
    await handleClaudeCodeHook(s.ctx, fixture("stop", { cwd: s.repo }));
    const beat = s.cp.calls.find((c) => c.url.pathname === "/v1/heartbeat");
    expect(JSON.parse(beat?.body ?? "{}")).toMatchObject({
      account_kind: "api_key",
      account_signal: "api_key_env",
      training_attestation: { attested_at: "2026-10-17T12:00:00.000Z", cli_version: expect.any(String) },
    });
    expect(beat?.body).not.toContain(SECRET);
  });

  it("sends nulls before any session was classified", async () => {
    const s = setup(null);
    await handleClaudeCodeHook(s.ctx, fixture("stop", { cwd: s.repo }));
    const beat = s.cp.calls.find((c) => c.url.pathname === "/v1/heartbeat");
    expect(JSON.parse(beat?.body ?? "{}")).toMatchObject({
      account_kind: null,
      account_signal: null,
      training_attestation: null,
    });
  });
});
