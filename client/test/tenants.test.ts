// One person in several tenants (TEMPA-066): one login per tenant on a laptop, and each repo uses its tenant.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { describe, expect, it } from "vitest";

import { authedRequest } from "../src/auth.js";
import { readCachedProfile } from "../src/cache.js";
import { run } from "../src/cli.js";
import { writeUserConfig } from "../src/config.js";
import {
  UNKNOWN_TENANT,
  credentialsPath,
  defaultTenant,
  deleteCredentials,
  listLogins,
  loadCredentials,
  loginFor,
  readStore,
  tenantOf,
} from "../src/credentials.js";
import type { ExecFn } from "../src/doctor.js";
import { runChecks } from "../src/doctor.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { Upstream } from "../src/mcp/upstream.js";
import { repoContext } from "../src/sync.js";
import { emit, flush } from "../src/telemetry/events.js";
import { telemetryToken } from "../src/telemetry/token.js";
import {
  isRootOnly,
  loginForRepo,
  pickTenant,
  remoteKey,
  resolveRepoTenant,
  tenantForRepo,
} from "../src/tenants.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { ENDPOINT, FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo } from "./profiles.js";

const ACME_REPO = "git@github.com:acme/app.git";
const DEVLEAPS_REPO = "git@github.com:Devleaps/shop.git";

function writeJson(path: string, value: unknown) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, JSON.stringify(value));
}

function jwt(claims: Record<string, unknown>): string {
  const part = (v: unknown) => Buffer.from(JSON.stringify(v)).toString("base64url");
  return `${part({ alg: "HS256" })}.${part(claims)}.sig`;
}

/** Logged in to devleaps (the default, the sign-in's own tenant) and to acme; acme registered its repo. */
function twoTenants(): { ctx: TestContext; cp: FakeControlPlane } {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
  cp.memberOf = ["devleaps", "acme"];
  cp.registries = { acme: ["github.com/acme/app"], devleaps: ["github.com/devleaps/shop"] };
  ctx.fetch = cp.fetch;
  seedLogin(ctx, cp);
  seedLogin(ctx, cp, "acme");
  return { ctx, cp };
}

function calls(cp: FakeControlPlane, path: string): FakeRequest[] {
  return cp.calls.filter((c) => c.url.pathname === path);
}

// --- the credential store ---------------------------------------------------------------------------------

describe("credentials per tenant", () => {
  const v1 = (access_token: string) => ({
    endpoint: ENDPOINT,
    api_url: `${ENDPOINT}/v1`,
    token_endpoint: `${ENDPOINT}/v1/device/token`,
    access_token,
    refresh_token: "trt_old",
    expires_at: "2026-10-17T13:00:00.000Z",
    device_id: "dev-old",
    user: { id: "u-1", email: "dev@example.com" },
    logged_in_at: "2026-10-01T00:00:00.000Z",
  });

  it("reads a single-login file from an older CLI, naming its tenant from the token", () => {
    const ctx = testContext();
    writeUserConfig(ctx, { endpoint: ENDPOINT }); // what that CLI's `tempa login --endpoint` saved
    writeJson(credentialsPath(ctx), v1(jwt({ tid: "devleaps", sub: "u-1" })));
    expect(loadCredentials(ctx)).toMatchObject({ device_id: "dev-old", tenant: "devleaps" });
    expect(defaultTenant(ctx)).toBe("devleaps");
    expect(loginFor(ctx, "devleaps")?.refresh_token).toBe("trt_old");

    const opaque = testContext();
    writeUserConfig(opaque, { endpoint: ENDPOINT });
    writeJson(credentialsPath(opaque), v1("not-a-jwt"));
    expect(tenantOf(loadCredentials(opaque)!)).toBe(UNKNOWN_TENANT);
  });

  it("keeps the default login at the top level, so an older CLI still reads it", () => {
    const { ctx } = twoTenants();
    const file = JSON.parse(readFileSync(credentialsPath(ctx), "utf8")) as Record<string, unknown>;
    expect(file).toMatchObject({ tenant: "devleaps", device_id: "dev-1", access_token: "at-1" });
    expect(Object.keys(file.tenants as object)).toEqual(["acme"]);
    expect((file.tenants as Record<string, { device_id: string }>).acme?.device_id).toBe("dev-acme");
    expect(listLogins(ctx).map(tenantOf)).toEqual(["devleaps", "acme"]);
    expect(loadCredentials(ctx, "acme")?.device_id).toBe("dev-acme");
    expect(loadCredentials(ctx, "nope")?.device_id).toBe("dev-1"); // unknown tenant: the default login
    expect(loginFor(ctx, "nope")).toBeUndefined();
  });

  it("migrates an old file when a second tenant logs in", () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    writeJson(credentialsPath(ctx), v1(jwt({ tid: "devleaps" })));
    seedLogin(ctx, cp, "acme");
    const store = readStore(ctx);
    expect(store.default).toBe("devleaps");
    expect(Object.keys(store.logins).sort()).toEqual(["acme", "devleaps"]);
    expect(store.logins.devleaps?.refresh_token).toBe("trt_old");
  });

  it("refreshes one tenant's tokens without touching the other's", async () => {
    const { ctx, cp } = twoTenants();
    const devleaps = loginFor(ctx, "devleaps");
    ctx.clock.now += 3600_000; // both access tokens expired
    cp.extra["GET /v1/thing"] = (req) => ({ json: { tenant: cp.tenantOf(req) } });
    const res = await authedRequest<{ tenant: string }>(ctx, "/thing", { tenant: "acme" });
    expect(res.body.tenant).toBe("acme");
    expect(loginFor(ctx, "acme")?.access_token).toBe("at-3");
    expect(loginFor(ctx, "devleaps")).toEqual(devleaps);
    expect(defaultTenant(ctx)).toBe("devleaps");
  });

  it("forgets one tenant, and a login to another endpoint comes next to them (TEMPA-113)", () => {
    const { ctx } = twoTenants();
    expect(deleteCredentials(ctx, "devleaps")).toBe(true);
    expect(defaultTenant(ctx)).toBe("acme");
    expect(deleteCredentials(ctx, "devleaps")).toBe(false);

    const other = new FakeControlPlane(ctx.clock, "https://other.example.test");
    seedLogin(ctx, other); // also makes it the default endpoint
    expect(listLogins(ctx).map((c) => [tenantOf(c), c.endpoint])).toEqual([
      ["devleaps", "https://other.example.test"],
    ]);
    expect(listLogins(ctx, ENDPOINT).map(tenantOf)).toEqual(["acme"]);
  });
});

// --- login, status, logout --------------------------------------------------------------------------------

describe("tempa login --tenant", () => {
  function loginSetup() {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    cp.pendingPolls = 0;
    cp.memberOf = ["devleaps", "acme", "globex"];
    ctx.fetch = cp.fetch;
    return { ctx, cp };
  }

  it("logs in to the sign-in's tenant and lists the person's other tenants", async () => {
    const { ctx } = loginSetup();
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
    expect(ctx.out).toContain("Logged in as dev@example.com to tenant devleaps (device dev-1).");
    expect(ctx.out).toContain("You also belong to:");
    expect(ctx.out).toContain("  acme (ACME)");
    expect(ctx.out.at(-1)).toContain("tempa login --tenant <id>");
  });

  it("adds a login for the chosen tenant next to the default one", async () => {
    const { ctx, cp } = loginSetup();
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
    ctx.out.length = 0;
    expect(await run(["login", "--tenant", "acme"], ctx)).toBe(0);
    const polls = calls(cp, "/v1/device/token");
    expect(polls.at(-1)?.form.get("tenant")).toBe("acme");
    expect(ctx.out.at(-1)).toBe("Logged in as dev@example.com to tenant acme (device dev-acme).");
    expect(defaultTenant(ctx)).toBe("devleaps");
    expect(listLogins(ctx).map(tenantOf)).toEqual(["devleaps", "acme"]);
    // Listing the others only follows a plain login.
    expect(ctx.out.join("\n")).not.toContain("You also belong to");
  });

  it("refuses a tenant the person does not belong to", async () => {
    const { ctx } = loginSetup();
    expect(await run(["login", "--endpoint", ENDPOINT, "--tenant", "initech"], ctx)).toBe(1);
    expect(ctx.err.at(-1)).toContain("not a member of tenant initech");
    expect(listLogins(ctx)).toEqual([]);
  });

  it("says so when the control plane cannot choose a tenant yet", async () => {
    const { ctx, cp } = loginSetup();
    cp.legacy = true;
    expect(await run(["login", "--endpoint", ENDPOINT, "--tenant", "acme"], ctx)).toBe(0);
    expect(ctx.err.join("\n")).toContain("does not support choosing a tenant");
  });

  it("status shows every login, logout --tenant removes one", async () => {
    const { ctx } = twoTenants();
    expect(await run(["status"], ctx)).toBe(0);
    expect(ctx.out).toContain("Tenant:       devleaps (default)");
    expect(ctx.out).toContain("Other tenants:");
    expect(ctx.out).toContain("  acme: logged in as dev@example.com (device dev-acme, team team-platform)");

    ctx.out.length = 0;
    expect(await run(["logout", "--tenant", "acme"], ctx)).toBe(0);
    expect(ctx.out.at(-1)).toBe("Logged out of tenant acme. Default tenant: devleaps.");
    expect(listLogins(ctx).map(tenantOf)).toEqual(["devleaps"]);
    expect(await run(["logout", "--tenant", "acme"], ctx)).toBe(0);
    expect(ctx.out.at(-1)).toBe("Not logged in to tenant acme.");
  });
});

// --- which tenant a repo uses -----------------------------------------------------------------------------

describe("repo to tenant", () => {
  const repoOf = (remote: string | null) => ({ key: remoteKey(remote), remote });

  it("picks deterministically", () => {
    expect(pickTenant([], "devleaps")).toEqual({ tenant: "devleaps", how: "default" });
    expect(pickTenant(["acme"], "devleaps")).toEqual({ tenant: "acme", how: "registered" });
    expect(pickTenant(["globex", "acme"], "devleaps")).toEqual({
      tenant: "acme",
      how: "ambiguous",
      candidates: ["acme", "globex"],
    });
    expect(pickTenant(["acme", "devleaps"], "devleaps").tenant).toBe("devleaps");
  });

  it("asks each tenant once, caches the answer and falls back to the default tenant", async () => {
    const { ctx, cp } = twoTenants();
    expect((await resolveRepoTenant(ctx, repoOf(ACME_REPO)))?.tenant).toBe("acme");
    expect(
      calls(cp, "/v1/repos/resolve")
        .map((c) => cp.tenantOf(c))
        .sort(),
    ).toEqual(["acme", "devleaps"]);
    expect(tenantForRepo(ctx, "github.com/acme/app")).toBe("acme");
    await resolveRepoTenant(ctx, repoOf(ACME_REPO));
    expect(calls(cp, "/v1/repos/resolve")).toHaveLength(2); // cached

    const unknown = await resolveRepoTenant(ctx, repoOf("git@github.com:someone/else.git"));
    expect(unknown).toMatchObject({ tenant: "devleaps", how: "default" });
    expect(await resolveRepoTenant(ctx, repoOf(null))).toMatchObject({ tenant: "devleaps", how: "default" });
    // A day later the tenants are asked again.
    ctx.clock.now += 25 * 3600_000;
    cp.registries.acme = [];
    expect((await resolveRepoTenant(ctx, repoOf(ACME_REPO)))?.tenant).toBe("devleaps");
  });

  it("does not ask anyone with one login, and does not cache a partial answer", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    expect(await resolveRepoTenant(ctx, repoOf(ACME_REPO))).toMatchObject({ how: "only-login" });
    expect(calls(cp, "/v1/repos/resolve")).toHaveLength(0);

    const two = twoTenants();
    const realFetch = two.ctx.fetch;
    two.ctx.fetch = (input, init) =>
      new Headers(init?.headers).get("authorization") === `Bearer ${loginFor(two.ctx, "acme")?.access_token}`
        ? Promise.reject(new TypeError("fetch failed"))
        : realFetch(input, init);
    expect(await resolveRepoTenant(two.ctx, repoOf(ACME_REPO))).toMatchObject({ tenant: "devleaps" });
    expect(tenantForRepo(two.ctx, "github.com/acme/app")).toBe("devleaps"); // nothing cached: the default
    two.ctx.fetch = realFetch;
    expect((await resolveRepoTenant(two.ctx, repoOf(ACME_REPO)))?.tenant).toBe("acme");
  });

  it("treats a control plane from before TEMPA-066 as registering nothing", async () => {
    const { ctx, cp } = twoTenants();
    cp.legacy = true;
    expect(await resolveRepoTenant(ctx, repoOf(ACME_REPO))).toMatchObject({
      tenant: "devleaps",
      how: "default",
    });
  });

  it("warns about a repo in two tenants until one is chosen with sync --tenant", async () => {
    const { ctx, cp } = twoTenants();
    cp.registries.devleaps = ["github.com/acme/app"];
    cp.extra["GET /v1/profile"] = (req) => ({
      json: cp.profileFor(req),
      headers: { "X-Tempa-Node": cp.tenantOf(req), "X-Tempa-Matched-By": "repo" },
    });
    const dir = gitRepo(tempDir(), { origin: ACME_REPO });
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(ctx.out).toContain("Tenant devleaps (registered in several of your tenants)");
    expect(ctx.err.join("\n")).toContain(
      "registered in several of your tenants (acme, devleaps); using devleaps",
    );

    ctx.out.length = 0;
    ctx.err.length = 0;
    expect(await run(["sync", "--repo", dir, "--tenant", "acme"], ctx)).toBe(0);
    expect(ctx.out).toContain("Tenant acme (chosen with --tenant)");
    expect(cp.tenantOf(calls(cp, "/v1/profile").at(-1)!)).toBe("acme");
    expect(readCachedProfile(ctx, "github.com/acme/app")?.meta.tenant).toBe("acme");
    // The choice stays, for plain syncs and hooks alike.
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(ctx.out).toContain("Tenant acme (chosen with --tenant)");
    expect(ctx.err.join("\n")).not.toContain("registered in several");
    expect(tenantForRepo(ctx, "github.com/acme/app")).toBe("acme");

    expect(await run(["sync", "--repo", dir, "--tenant", "initech"], ctx)).toBe(1);
    expect(ctx.err.at(-1)).toContain("tempa login --tenant initech");
  });

  it("logging out of a tenant forgets its repos and cached profiles", async () => {
    const { ctx, cp } = twoTenants();
    cp.extra["GET /v1/profile"] = (req) => ({ json: cp.profileFor(req) });
    const dir = gitRepo(tempDir(), { origin: ACME_REPO });
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(readCachedProfile(ctx, "github.com/acme/app")?.meta.tenant).toBe("acme");
    expect(await run(["logout", "--tenant", "acme"], ctx)).toBe(0);
    expect(readCachedProfile(ctx, "github.com/acme/app")).toBeUndefined();
    expect(tenantForRepo(ctx, "github.com/acme/app")).toBe("devleaps");
  });
});

// --- hooks and the MCP proxy use the repo's tenant --------------------------------------------------------

describe("hooks and the MCP proxy", () => {
  function hookSetup() {
    const { ctx, cp } = twoTenants();
    const decisions: string[] = [];
    cp.extra["GET /v1/profile"] = (req) => ({ json: cp.profileFor(req) });
    cp.extra["POST /v1/decide"] = (req) => {
      decisions.push(cp.tenantOf(req));
      return {
        json: { decision: "allow", reason: null, guidance: null, policy_ids: [], bundle_version: "v1" },
      };
    };
    const beats: string[] = [];
    cp.extra["POST /v1/heartbeat"] = (req) => {
      beats.push(cp.tenantOf(req));
      return { json: {} };
    };
    return { ctx, cp, decisions, beats };
  }

  const payload = (cwd: string, event: string, extra: Partial<HookPayload> = {}): HookPayload =>
    ({
      session_id: "s-1",
      transcript_path: "",
      cwd,
      hook_event_name: event,
      ...extra,
    }) as HookPayload;

  it("decides each repo's tool calls with that repo's tenant", async () => {
    const { ctx, decisions } = hookSetup();
    const acme = gitRepo(tempDir(), { origin: ACME_REPO });
    const devleaps = gitRepo(tempDir(), { origin: DEVLEAPS_REPO });
    for (const dir of [acme, devleaps]) {
      await handleClaudeCodeHook(
        ctx,
        payload(dir, "SessionStart", { source: "startup" } as Partial<HookPayload>),
      );
      await handleClaudeCodeHook(
        ctx,
        payload(dir, "PreToolUse", { tool_name: "Bash", tool_input: { command: "make test" } }),
      );
    }
    expect(decisions).toEqual(["acme", "devleaps"]);
  });

  it("sends a heartbeat per tenant", async () => {
    const { ctx, beats } = hookSetup();
    const acme = gitRepo(tempDir(), { origin: ACME_REPO });
    const devleaps = gitRepo(tempDir(), { origin: DEVLEAPS_REPO });
    await resolveRepoTenant(ctx, repoContext(acme));
    for (const dir of [acme, devleaps, acme]) await handleClaudeCodeHook(ctx, payload(dir, "Stop"));
    expect(beats).toEqual(["acme", "devleaps"]);
  });

  it("asks for an MCP session with the repo's tenant", async () => {
    const { ctx, cp } = hookSetup();
    const sessions: string[] = [];
    cp.extra["POST /v1/mcp/session"] = (req) => {
      sessions.push(cp.tenantOf(req));
      return { status: 403, json: { detail: "not in your profile" } };
    };
    await resolveRepoTenant(ctx, repoContext(gitRepo(tempDir(), { origin: ACME_REPO })));
    const upstream = new Upstream(
      ctx,
      { name: "acme-docs", url: "https://x", auth: "none" } as never,
      ACME_REPO,
    );
    await expect(upstream.connect()).rejects.toThrow();
    expect(sessions).toEqual(["acme"]);
  });
});

// --- strict mode: client context stays in its client (TEMPA-290) -------------------------------------------

describe("strict mode for unregistered repos", () => {
  const OTHER_REPO = "git@github.com:globex/app.git";
  const OTHER = "github.com/globex/app";

  /**
   * Two logins; `strict` tenants answer strict_repos. Every call a repo can cause is recorded as its tenant, with
   * `:root` when it asked for the root rule; a root profile comes back as tempa-api serves it (no MCP, no
   * telemetry, matched by root).
   */
  function strictSetup(strict: string[] = ["acme"]) {
    const { ctx, cp } = twoTenants();
    for (const tenant of strict) cp.strictTenants.add(tenant);
    const seen: Record<string, string[]> = { profile: [], decide: [], heartbeat: [], token: [], mcp: [] };
    const who = (req: FakeRequest) =>
      `${cp.tenantOf(req)}${req.headers.get("x-tempa-root-only") === "1" ? ":root" : ""}`;
    cp.extra["GET /v1/profile"] = (req) => {
      seen.profile!.push(who(req));
      const root = req.headers.get("x-tempa-root-only") === "1";
      const off = { enabled: false, log_prompts: false, log_tool_details: false };
      return {
        json: cp.profileFor(req, root ? { mcp: [], telemetry: off } : {}),
        headers: { "X-Tempa-Node": cp.tenantOf(req), "X-Tempa-Matched-By": root ? "root" : "repo" },
      };
    };
    cp.extra["POST /v1/decide"] = (req) => {
      seen.decide!.push(who(req));
      return {
        json: { decision: "allow", reason: null, guidance: null, policy_ids: [], bundle_version: "v1" },
      };
    };
    cp.extra["POST /v1/heartbeat"] = (req) => {
      seen.heartbeat!.push(who(req));
      return { json: {} };
    };
    cp.extra["POST /v1/telemetry/token"] = (req) => {
      seen.token!.push(who(req));
      return { status: 503, json: { detail: "not configured" } };
    };
    cp.extra["POST /v1/mcp/session"] = (req) => {
      seen.mcp!.push(who(req));
      return { status: 403, json: { detail: "not in your profile" } };
    };
    return { ctx, cp, seen };
  }

  const hook = (cwd: string, event: string, extra: Partial<HookPayload> = {}): HookPayload =>
    ({ session_id: "s-1", transcript_path: "", cwd, hook_event_name: event, ...extra }) as HookPayload;

  const start = (cwd: string) => hook(cwd, "SessionStart", { source: "startup" } as Partial<HookPayload>);

  const bash = (cwd: string) =>
    hook(cwd, "PreToolUse", { tool_name: "Bash", tool_input: { command: "make test" } });

  type StartOutput = { systemMessage?: string; hookSpecificOutput: { additionalContext: string } };

  it("picks the default tenant's root rule for a repo none or several registered", () => {
    expect(pickTenant([], "devleaps", true)).toEqual({ tenant: "devleaps", how: "unregistered" });
    expect(pickTenant(["acme"], "devleaps", true)).toEqual({ tenant: "acme", how: "registered" });
    expect(pickTenant(["globex", "acme"], "devleaps", true)).toEqual({
      tenant: "devleaps",
      how: "unregistered",
      candidates: ["acme", "globex"],
    });
  });

  it.each([["acme"], ["devleaps"]])(
    "with %s strict, an unregistered repo gets the default tenant's root rule: guardrails, no MCP or telemetry",
    async (strictTenant) => {
      const { ctx, cp, seen } = strictSetup([strictTenant]);
      const dir = gitRepo(tempDir(), { origin: OTHER_REPO });
      const said = (await handleClaudeCodeHook(ctx, start(dir))) as StartOutput;
      expect(said.systemMessage).toContain(`${OTHER} is not registered in any of your tenants`);
      expect(said.systemMessage).toContain("only the top-level rules of devleaps apply here");
      expect(said.systemMessage).toContain("'tempa doctor' says more");
      expect(await resolveRepoTenant(ctx, repoContext(dir))).toMatchObject({
        tenant: "devleaps",
        how: "unregistered",
      });
      expect(loginForRepo(ctx, OTHER)).toEqual({ endpoint: ENDPOINT, tenant: "devleaps", rootOnly: true });
      const cached = readCachedProfile(ctx, OTHER);
      expect(cached?.meta).toMatchObject({ tenant: "devleaps", matched_by: "root" });
      expect(cached?.profile.mcp).toEqual([]);

      // Tool calls: still decided, with the root rule.
      await handleClaudeCodeHook(ctx, bash(dir));
      await handleClaudeCodeHook(ctx, hook(dir, "Stop"));
      // No company context and no telemetry for a repo the tenant may not own.
      await expect(telemetryToken(ctx, OTHER_REPO)).rejects.toThrow(/no MCP tools or telemetry/);
      const upstream = new Upstream(
        ctx,
        { name: "docs", url: "https://x", auth: "none" } as never,
        OTHER_REPO,
      );
      await expect(upstream.connect()).rejects.toThrow(/no MCP tools or telemetry/);
      emit(ctx, "work.changed", { key: "GLOBEX-1" }, { repo: OTHER });
      expect((await flush(ctx)).dropped).toBeGreaterThanOrEqual(1);

      expect(seen).toEqual({
        profile: ["devleaps:root"],
        decide: ["devleaps:root"],
        heartbeat: ["devleaps"],
        token: [],
        mcp: [],
      });

      // A registered repo still uses its own tenant, whole.
      const acme = gitRepo(tempDir(), { origin: ACME_REPO });
      await handleClaudeCodeHook(ctx, start(acme));
      await handleClaudeCodeHook(ctx, bash(acme));
      expect(seen.profile).toEqual(["devleaps:root", "acme"]);
      expect(seen.decide).toEqual(["devleaps:root", "acme"]);
      expect(calls(cp, "/v1/repos/resolve").length).toBeGreaterThan(0);
    },
  );

  it("tempa sync names the tenant whose root applies, replaces a team profile, and doctor gives a hint", async () => {
    const { ctx, cp, seen } = strictSetup([]);
    const dir = gitRepo(tempDir(), { origin: OTHER_REPO });
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(readCachedProfile(ctx, OTHER)?.meta.matched_by).toBe("repo"); // setting off: the default team

    cp.strictTenants.add("acme");
    ctx.out.length = 0;
    seen.token!.length = 0;
    // Before the next sync, the hooks no longer use the team profile cached before.
    await resolveRepoTenant(ctx, { key: OTHER, remote: OTHER_REPO }, { refresh: true });
    expect(isRootOnly(ctx, OTHER)).toBe(true);
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    const out = ctx.out.join("\n");
    expect(out).toContain("Tenant devleaps (strict mode: its top-level rules only)");
    expect(out).toContain(`${OTHER} is not registered in any of your tenants`);
    expect(readCachedProfile(ctx, OTHER)?.meta.matched_by).toBe("root");
    expect(seen.profile).toEqual(["devleaps", "devleaps:root"]);

    const noHarness: ExecFn = () => Promise.resolve({ code: null, stdout: "", stderr: "ENOENT" });
    const checks = await runChecks(ctx, { exec: noHarness, repoDir: dir });
    const tenant = checks.find((c) => c.name === "Tenant");
    expect(tenant).toMatchObject({
      status: "warn",
      fix: expect.stringContaining("tempa sync --tenant <id>"),
    });
    expect(tenant?.detail).toContain("only the top-level rules of devleaps");
    expect(seen.token).toEqual([]);
  });

  it("an ambiguous remote gets the root rule until one is chosen with sync --tenant", async () => {
    const { ctx, cp, seen } = strictSetup();
    cp.registries.devleaps = ["github.com/acme/app"];
    const dir = gitRepo(tempDir(), { origin: ACME_REPO });
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    const said = ctx.out.join("\n");
    expect(said).toContain("registered in several of your tenants (acme, devleaps)");
    expect(said).toContain("only the top-level rules of devleaps apply here");
    expect(said).toContain("tempa sync --tenant <id>");
    expect(seen.profile).toEqual(["devleaps:root"]);
    await handleClaudeCodeHook(ctx, bash(dir));
    expect(seen.decide).toEqual(["devleaps:root"]);

    expect(await run(["sync", "--repo", dir, "--tenant", "acme"], ctx)).toBe(0);
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(seen.profile).toEqual(["devleaps:root", "acme", "acme"]);
    expect(tenantForRepo(ctx, "github.com/acme/app")).toBe("acme");
    expect(isRootOnly(ctx, "github.com/acme/app")).toBe(false);
    await handleClaudeCodeHook(ctx, bash(dir));
    expect(seen.decide).toEqual(["devleaps:root", "acme"]);
  });

  it("with the setting off, an unregistered or ambiguous repo uses the default team as before", async () => {
    const { ctx, cp, seen } = strictSetup([]);
    cp.registries.devleaps = ["github.com/acme/app"];
    const other = gitRepo(tempDir(), { origin: OTHER_REPO });
    const ambiguous = gitRepo(tempDir(), { origin: ACME_REPO });
    for (const dir of [other, ambiguous]) {
      await handleClaudeCodeHook(ctx, start(dir));
      await handleClaudeCodeHook(ctx, bash(dir));
    }
    expect(seen.profile).toEqual(["devleaps", "devleaps"]);
    expect(seen.decide).toEqual(["devleaps", "devleaps"]);
    expect(await resolveRepoTenant(ctx, repoContext(other))).toMatchObject({ how: "default" });
    expect(await resolveRepoTenant(ctx, repoContext(ambiguous))).toMatchObject({ how: "ambiguous" });
    expect(isRootOnly(ctx, OTHER)).toBe(false);
  });

  it("gives a directory outside git, and a repo a tenant cannot answer for, the root rule once strict mode is known", async () => {
    const { ctx, seen } = strictSetup();
    await resolveRepoTenant(ctx, repoContext(gitRepo(tempDir(), { origin: ACME_REPO }))); // learns acme is strict
    const outside = tempDir();
    const said = (await handleClaudeCodeHook(ctx, start(outside))) as StartOutput;
    expect(said.systemMessage).toContain("This directory is not registered in any of your tenants");
    expect(seen.profile).toEqual(["devleaps:root"]);

    const realFetch = ctx.fetch;
    ctx.fetch = (input, init) =>
      new Headers(init?.headers).get("authorization") === `Bearer ${loginFor(ctx, "acme")?.access_token}`
        ? Promise.reject(new TypeError("fetch failed"))
        : realFetch(input, init);
    const dir = gitRepo(tempDir(), { origin: OTHER_REPO });
    expect(await resolveRepoTenant(ctx, repoContext(dir))).toMatchObject({ how: "unregistered" });
    expect(loginForRepo(ctx, OTHER)?.rootOnly).toBe(true); // nothing cached: the root rule still
  });

  it("does not apply with one login: there is no other tenant to keep apart", async () => {
    const ctx = testContext();
    ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
    const cp = new FakeControlPlane(ctx.clock, undefined, [TEST_SIGNING_KEY]);
    cp.strictTenants.add("devleaps");
    cp.extra["GET /v1/profile"] = (req) => ({ json: cp.profileFor(req) });
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    const dir = gitRepo(tempDir(), { origin: OTHER_REPO });
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(readCachedProfile(ctx, OTHER)?.meta.tenant).toBe("devleaps");
    expect(calls(cp, "/v1/repos/resolve")).toHaveLength(0);
    expect(isRootOnly(ctx, OTHER)).toBe(false);
  });
});
