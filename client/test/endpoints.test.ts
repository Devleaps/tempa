// Logins for more than one control plane (TEMPA-113): the credentials file keyed by endpoint, then tenant,
// readable by older CLIs; login, status and logout per endpoint; repos pinned to an endpoint.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { readUserConfig, writeUserConfig } from "../src/config.js";
import type { FetchFn } from "../src/context.js";
import {
  credentialsFromTokens,
  credentialsPath,
  defaultTenant,
  listEndpoints,
  listLogins,
  loadCredentials,
  readAll,
  saveCredentials,
  tenantOf,
} from "../src/credentials.js";
import { discoveryCachePath } from "../src/discovery.js";
import { handleClaudeCodeHook } from "../src/hook/handler.js";
import type { HookPayload } from "../src/harness/claude-code.js";
import { loginForRepo } from "../src/tenants.js";
import type { FakeRequest, TestContext } from "./helpers.js";
import { ENDPOINT, FakeControlPlane, seedLogin, tempDir, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY, gitRepo } from "./profiles.js";

const DEV = "https://dev.example.test";
const REPO = "git@github.com:acme/app.git";

function writeJson(path: string, value: unknown) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, JSON.stringify(value));
}

function jwt(claims: Record<string, unknown>): string {
  const part = (v: unknown) => Buffer.from(JSON.stringify(v)).toString("base64url");
  return `${part({ alg: "HS256" })}.${part(claims)}.sig`;
}

function fileOf(ctx: TestContext): Record<string, unknown> {
  return JSON.parse(readFileSync(credentialsPath(ctx), "utf8")) as Record<string, unknown>;
}

/** Two control planes, prd (the default endpoint) and dev, behind one fetch routed by origin. */
function twoEndpoints(): { ctx: TestContext; prd: FakeControlPlane; dev: FakeControlPlane } {
  const ctx = testContext();
  ctx.env.TEMPA_SKIP_CLAUDE_VERSION = "1";
  const prd = new FakeControlPlane(ctx.clock, ENDPOINT, [TEST_SIGNING_KEY]);
  const dev = new FakeControlPlane(ctx.clock, DEV, [TEST_SIGNING_KEY]);
  prd.pendingPolls = 0;
  dev.pendingPolls = 0;
  const route: FetchFn = (input, init) =>
    new URL(String(input)).origin === DEV ? dev.fetch(input, init) : prd.fetch(input, init);
  ctx.fetch = route;
  return { ctx, prd, dev };
}

/** A login stored without the device flow, without touching the default endpoint. */
function store(ctx: TestContext, cp: FakeControlPlane, tenant?: string): void {
  saveCredentials(
    ctx,
    credentialsFromTokens(ctx, cp.issueTokens(tenant), {
      endpoint: cp.endpoint,
      api_url: `${cp.endpoint}/v1`,
      token_endpoint: `${cp.endpoint}/v1/device/token`,
    }),
    { makeDefault: tenant === undefined },
  );
}

const v1 = (endpoint: string, access_token: string, extra: Record<string, unknown> = {}) => ({
  endpoint,
  api_url: `${endpoint}/v1`,
  token_endpoint: `${endpoint}/v1/device/token`,
  access_token,
  refresh_token: `trt_${access_token.length}`,
  expires_at: "2026-10-17T13:00:00.000Z",
  device_id: "dev-old",
  user: { id: "u-1", email: "dev@example.com" },
  logged_in_at: "2026-10-01T00:00:00.000Z",
  ...extra,
});

// --- the credentials file -----------------------------------------------------------------------------------

describe("the credentials file, per endpoint", () => {
  it("migrates a CLI 0.1.x file (one login) and keeps it at the top level", () => {
    const { ctx, dev } = twoEndpoints();
    writeUserConfig(ctx, { endpoint: ENDPOINT });
    writeJson(credentialsPath(ctx), v1(ENDPOINT, jwt({ tid: "devleaps" })));
    store(ctx, dev);
    const file = fileOf(ctx);
    // CLI 0.1.4 reads the top level: still the default endpoint's default login, unchanged.
    expect(file).toMatchObject({ endpoint: ENDPOINT, device_id: "dev-old", tenant: "devleaps" });
    expect(file.tenants).toBeUndefined();
    expect(Object.keys(file.endpoints as object)).toEqual([DEV]);
    expect(file.endpoints).toMatchObject({
      [DEV]: { default: "devleaps", tenants: { devleaps: { endpoint: DEV } } },
    });
    expect(loadCredentials(ctx)?.device_id).toBe("dev-old");
    expect(loadCredentials(ctx, undefined, DEV)?.endpoint).toBe(DEV);
  });

  it("migrates a TEMPA-066 file (tenants) and keeps its layout for the default endpoint", () => {
    const { ctx, dev } = twoEndpoints();
    writeUserConfig(ctx, { endpoint: ENDPOINT });
    writeJson(credentialsPath(ctx), {
      ...v1(ENDPOINT, jwt({ tid: "devleaps" }), { tenant: "devleaps" }),
      tenants: { acme: v1(ENDPOINT, jwt({ tid: "acme" }), { tenant: "acme", device_id: "dev-acme" }) },
    });
    expect(listLogins(ctx).map(tenantOf)).toEqual(["devleaps", "acme"]);
    store(ctx, dev, "acme");
    const file = fileOf(ctx);
    expect(file).toMatchObject({ tenant: "devleaps", device_id: "dev-old" });
    expect(Object.keys(file.tenants as object)).toEqual(["acme"]);
    expect(file.endpoints).toMatchObject({ [DEV]: { default: "acme" } });
    expect(listEndpoints(ctx)).toEqual([ENDPOINT, DEV]);
    expect(listLogins(ctx, DEV).map(tenantOf)).toEqual(["acme"]);
    expect(defaultTenant(ctx)).toBe("devleaps");
  });

  it("reads its own layout back, whatever the default endpoint is now", () => {
    const { ctx, prd, dev } = twoEndpoints();
    writeUserConfig(ctx, { endpoint: ENDPOINT });
    store(ctx, prd);
    store(ctx, prd, "acme");
    store(ctx, dev);
    const before = readAll(ctx);
    // The default endpoint changes: the logins stay, and the next write puts dev's default at the top level.
    writeUserConfig(ctx, { endpoint: DEV });
    expect(readAll(ctx)).toEqual(before);
    expect(loadCredentials(ctx)?.endpoint).toBe(DEV);
    store(ctx, dev, "globex");
    const file = fileOf(ctx);
    expect(file).toMatchObject({ endpoint: DEV, tenant: "devleaps" });
    expect(Object.keys(file.tenants as object)).toEqual(["globex"]);
    expect(Object.keys(file.endpoints as object)).toEqual([ENDPOINT]);
    expect(listLogins(ctx, ENDPOINT).map(tenantOf)).toEqual(["devleaps", "acme"]);
  });

  it("caches discovery per endpoint", async () => {
    const { ctx, prd, dev } = twoEndpoints();
    seedLogin(ctx, prd);
    store(ctx, dev);
    prd.extra["GET /v1/profile"] = (req) => ({ json: prd.profileFor(req) });
    dev.extra["GET /v1/profile"] = (req) => ({ json: dev.profileFor(req) });
    const dir = gitRepo(tempDir(), { origin: REPO });
    expect(await run(["sync", "--repo", dir], ctx)).toBe(0);
    expect(await run(["sync", "--repo", dir, "--endpoint", DEV], ctx)).toBe(0);
    expect(existsSync(discoveryCachePath(ctx, ENDPOINT))).toBe(true);
    expect(existsSync(discoveryCachePath(ctx, DEV))).toBe(true);
  });
});

// --- login, status, logout --------------------------------------------------------------------------------

describe("tempa login --endpoint", () => {
  it("adds a login for a second endpoint without changing the default one", async () => {
    const { ctx, dev } = twoEndpoints();
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
    expect(readUserConfig(ctx).endpoint).toBe(ENDPOINT); // the first login sets the default
    ctx.out.length = 0;
    expect(await run(["login", "--endpoint", DEV, "--tenant", "devleaps"], ctx)).toBe(0);
    expect(readUserConfig(ctx).endpoint).toBe(ENDPOINT);
    expect(ctx.out.join("\n")).toContain(`Your default endpoint stays ${ENDPOINT}`);
    expect(listEndpoints(ctx)).toEqual([ENDPOINT, DEV]);
    // The tenant went with the device code (the page names it) and with the poll (older servers).
    const code = dev.calls.find((c) => c.url.pathname === "/v1/device/code") as FakeRequest;
    expect(code.form.get("tenant")).toBe("devleaps");
    expect(
      dev.calls
        .filter((c) => c.url.pathname === "/v1/device/token")
        .at(-1)
        ?.form.get("tenant"),
    ).toBe("devleaps");

    expect(await run(["login", "--endpoint", DEV, "--default"], ctx)).toBe(0);
    expect(readUserConfig(ctx).endpoint).toBe(DEV);
    expect(fileOf(ctx)).toMatchObject({ endpoint: DEV });
  });

  it("status lists every endpoint and its tenants; logout --endpoint forgets one", async () => {
    const { ctx, prd, dev } = twoEndpoints();
    dev.memberOf = ["devleaps", "acme"];
    seedLogin(ctx, prd);
    store(ctx, dev);
    store(ctx, dev, "acme");
    expect(await run(["status"], ctx)).toBe(0);
    expect(ctx.out).toContain(`Endpoint:     ${ENDPOINT} (~/.tempa/config.json)`);
    expect(ctx.out).toContain("Other endpoints:");
    expect(ctx.out).toContain(`  ${DEV}`);
    expect(ctx.out).toContain(
      "    devleaps (default): logged in as dev@example.com (device dev-1, team team-platform)",
    );
    expect(ctx.out).toContain("    acme: logged in as dev@example.com (device dev-acme, team team-platform)");

    ctx.out.length = 0;
    expect(await run(["logout", "--endpoint", DEV, "--tenant", "acme"], ctx)).toBe(0);
    expect(ctx.out.at(-1)).toBe(`Logged out of tenant acme on ${DEV}. Default tenant: devleaps.`);
    expect(await run(["logout", "--endpoint", DEV], ctx)).toBe(0);
    expect(ctx.out.at(-1)).toBe(`Logged out of ${DEV}.`);
    expect(listEndpoints(ctx)).toEqual([ENDPOINT]);
    expect(loadCredentials(ctx)?.endpoint).toBe(ENDPOINT);
    expect(await run(["logout", "--endpoint", DEV], ctx)).toBe(0);
    expect(ctx.out.at(-1)).toBe(`Not logged in to ${DEV}.`);
    // The last endpoint's logins: a full logout, as before.
    expect(await run(["logout", "--endpoint", ENDPOINT], ctx)).toBe(0);
    expect(ctx.out.at(-1)).toBe(`Logged out. Run 'tempa login' to connect again.`);
    expect(existsSync(credentialsPath(ctx))).toBe(false);
  });
});

// --- repos pinned to an endpoint --------------------------------------------------------------------------

describe("a repo pinned to another endpoint", () => {
  it("syncs, decides and beats with that endpoint's login; other repos stay on the default", async () => {
    const { ctx, prd, dev } = twoEndpoints();
    seedLogin(ctx, prd);
    store(ctx, dev);
    const seen: string[] = [];
    for (const cp of [prd, dev]) {
      cp.extra["GET /v1/profile"] = (req) => {
        seen.push(`profile ${cp.endpoint}`);
        return { json: cp.profileFor(req) };
      };
      cp.extra["POST /v1/decide"] = () => {
        seen.push(`decide ${cp.endpoint}`);
        return {
          json: { decision: "allow", reason: null, guidance: null, policy_ids: [], bundle_version: "v1" },
        };
      };
      cp.extra["POST /v1/heartbeat"] = () => {
        seen.push(`heartbeat ${cp.endpoint}`);
        return { json: {} };
      };
    }
    const pinned = gitRepo(tempDir(), { origin: REPO });
    const plain = gitRepo(tempDir(), { origin: "git@github.com:Devleaps/shop.git" });
    expect(await run(["sync", "--repo", pinned, "--endpoint", DEV], ctx)).toBe(0);
    expect(ctx.out).toContain(`Endpoint ${DEV} (chosen with --endpoint)`);
    expect(loginForRepo(ctx, "github.com/acme/app")).toEqual({ endpoint: DEV, tenant: "devleaps" });
    expect(await run(["sync", "--repo", pinned], ctx)).toBe(0); // the pin stays
    expect(await run(["sync", "--repo", plain], ctx)).toBe(0);
    expect(seen).toEqual([`profile ${DEV}`, `profile ${DEV}`, `profile ${ENDPOINT}`]);

    seen.length = 0;
    const hook = (cwd: string, event: string, extra: Record<string, unknown> = {}) =>
      handleClaudeCodeHook(ctx, {
        session_id: "s",
        transcript_path: "",
        cwd,
        hook_event_name: event,
        ...extra,
      } as HookPayload);
    await hook(pinned, "PreToolUse", { tool_name: "Bash", tool_input: { command: "make test" } });
    await hook(plain, "PreToolUse", { tool_name: "Bash", tool_input: { command: "make test" } });
    await hook(pinned, "Stop");
    await hook(plain, "Stop");
    expect(seen).toEqual([
      `decide ${DEV}`,
      `decide ${ENDPOINT}`,
      `heartbeat ${DEV}`,
      `heartbeat ${ENDPOINT}`,
    ]);

    // Logging out of dev unpins the repo: it falls back to the default endpoint.
    expect(await run(["logout", "--endpoint", DEV], ctx)).toBe(0);
    expect(loginForRepo(ctx, "github.com/acme/app")).toEqual({ endpoint: ENDPOINT, tenant: "devleaps" });
  });

  it("refuses to pin a repo to an endpoint without a login", async () => {
    const { ctx, prd } = twoEndpoints();
    seedLogin(ctx, prd);
    const dir = gitRepo(tempDir(), { origin: REPO });
    expect(await run(["sync", "--repo", dir, "--endpoint", DEV], ctx)).toBe(1);
    expect(ctx.err.at(-1)).toContain(`tempa login --endpoint ${DEV}`);
  });
});
