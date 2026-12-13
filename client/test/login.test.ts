import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";

import { AuthError, authedRequest, settleRefreshes } from "../src/auth.js";
import { run } from "../src/cli.js";
import { DEFAULT_ENDPOINT, resolveEndpoint } from "../src/config.js";
import { managedConfigPath } from "../src/context.js";
import { credentialsPath, loadCredentials } from "../src/credentials.js";
import type { TestContext } from "./helpers.js";
import { ENDPOINT, FakeControlPlane, testContext, expectMode } from "./helpers.js";

function writeJson(path: string, value: unknown) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, JSON.stringify(value));
}

describe("endpoint resolution", () => {
  it("defaults to tempa.devleaps.nl", () => {
    const ctx = testContext();
    expect(resolveEndpoint(ctx)).toEqual({ endpoint: DEFAULT_ENDPOINT, source: "default" });
  });

  it("uses ~/.tempa/config.json, then the flag over it", () => {
    const ctx = testContext();
    writeJson(join(ctx.tempaHome, "config.json"), { endpoint: "https://user.example.test/" });
    expect(resolveEndpoint(ctx)).toEqual({ endpoint: "https://user.example.test", source: "user-config" });
    expect(resolveEndpoint(ctx, "https://flag.example.test")).toEqual({
      endpoint: "https://flag.example.test",
      source: "flag",
    });
  });

  it("lets the MDM-managed file win over the flag and the user config", () => {
    const ctx = testContext();
    writeJson(join(ctx.tempaHome, "config.json"), { endpoint: "https://user.example.test" });
    writeJson(ctx.managedConfigPath, { endpoint: "https://mdm.example.test" });
    expect(resolveEndpoint(ctx)).toEqual({ endpoint: "https://mdm.example.test", source: "managed" });
    expect(resolveEndpoint(ctx, "https://flag.example.test")).toEqual({
      endpoint: "https://mdm.example.test",
      source: "managed",
      ignoredFlag: "https://flag.example.test",
    });
  });

  it("knows the managed file locations and the test override", () => {
    expect(managedConfigPath("darwin", {})).toBe("/Library/Application Support/Tempa/config.json");
    expect(managedConfigPath("linux", {})).toBe("/etc/tempa/config.json");
    expect(managedConfigPath("linux", { TEMPA_MANAGED_CONFIG: "/x/config.json" })).toBe("/x/config.json");
  });

  it("refuses plain http for remote hosts but allows localhost", () => {
    const ctx = testContext();
    expect(() => resolveEndpoint(ctx, "http://tempa.example.test")).toThrow(/https/);
    expect(resolveEndpoint(ctx, "http://127.0.0.1:8000").endpoint).toBe("http://127.0.0.1:8000");
  });
});

async function loggedIn() {
  const ctx = testContext();
  const cp = new FakeControlPlane(ctx.clock);
  ctx.fetch = cp.fetch;
  expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
  return { ctx, cp };
}

describe("tempa login", () => {
  it("runs the device flow and stores the tokens with mode 0600", async () => {
    const { ctx, cp } = await loggedIn();
    const creds = loadCredentials(ctx);
    expect(creds).toMatchObject({
      endpoint: ENDPOINT,
      api_url: `${ENDPOINT}/v1`,
      access_token: "at-1",
      refresh_token: "trt_1",
      device_id: "dev-1",
      user: { email: "dev@example.com" },
    });
    expectMode(credentialsPath(ctx), 0o600);
    expectMode(ctx.tempaHome, 0o700);
    // discovery first, then the code request with the device's name and os
    expect(cp.calls[0]?.url.pathname).toBe("/.well-known/tempa.json");
    const codeRequest = cp.calls[1];
    expect(codeRequest?.form.get("client_id")).toBe("tempa-cli");
    expect(codeRequest?.form.get("os")).toBe("linux");
    expect(codeRequest?.form.get("device_name")).toBeTruthy();
    // the URL is always printed and opened in the browser
    expect(ctx.out.join("\n")).toContain(`${ENDPOINT}/device`);
    expect(ctx.out.join("\n")).toContain("ABCD-EFGH");
    expect(ctx.opened).toEqual([`${ENDPOINT}/device?user_code=ABCD-EFGH`]);
    expect(ctx.out.at(-1)).toBe("Logged in as dev@example.com to tenant devleaps (device dev-1).");
    // the flag is remembered for the next commands
    expect(resolveEndpoint(ctx)).toEqual({ endpoint: ENDPOINT, source: "user-config" });
  });

  it("waits longer after slow_down", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    cp.slowDownOnce = true;
    cp.pendingPolls = 1;
    const sleeps: number[] = [];
    ctx.sleep = async (ms) => {
      sleeps.push(ms);
      ctx.clock.now += ms;
    };
    ctx.fetch = cp.fetch;
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
    expect(sleeps).toEqual([5000, 10000, 10000]);
  });

  it("stops when the code expires", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock);
    cp.pendingPolls = 1000;
    ctx.fetch = cp.fetch;
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(1);
    expect(ctx.err.at(-1)).toContain("expired");
    expect(loadCredentials(ctx)).toBeUndefined();
  });

  it("reports an unreachable endpoint", async () => {
    const ctx = testContext();
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(1);
    expect(ctx.err.at(-1)).toContain("Cannot reach https://tempa.example.test: ECONNREFUSED");
  });
});

/** The token endpoint takes `ms` to answer (real time): long enough for a hook to give up on it. */
function slowTokenEndpoint(ctx: TestContext, ms: number): void {
  const answer = ctx.fetch;
  ctx.fetch = async (input, init) => {
    if (String(input).endsWith("/v1/device/token")) await new Promise((resolve) => setTimeout(resolve, ms));
    return answer(input, init);
  };
}

describe("token refresh", () => {
  it("refreshes before expiry and stores the rotated refresh token", async () => {
    const { ctx, cp } = await loggedIn();
    ctx.clock.now += 3600 * 1000 - 30_000; // 30 s left: inside the margin
    const res = await authedRequest<{ email: string }>(ctx, "/me");
    expect(res.body.email).toBe("dev@example.com");
    expect(loadCredentials(ctx)).toMatchObject({ access_token: "at-2", refresh_token: "trt_2" });
    expect(cp.refresh.get("trt_1")).toBe("used");
  });

  it("refreshes once on a 401 for an expired token", async () => {
    const { ctx, cp } = await loggedIn();
    cp.access.set("at-1", ctx.clock.now); // the server thinks it expired already
    const res = await authedRequest<{ email: string }>(ctx, "/me");
    expect(res.status).toBe(200);
    expect(loadCredentials(ctx)?.access_token).toBe("at-2");
  });

  it("never spends the same refresh token twice when hooks refresh in parallel", async () => {
    const { ctx, cp } = await loggedIn();
    ctx.clock.now += 3600 * 1000;
    const results = await Promise.all([
      authedRequest(ctx, "/me"),
      authedRequest(ctx, "/me"),
      authedRequest(ctx, "/me"),
    ]);
    expect(results.map((r) => r.status)).toEqual([200, 200, 200]);
    const refreshes = cp.calls.filter((c) => c.form.get("grant_type") === "refresh_token");
    expect(refreshes).toHaveLength(1);
  });

  it("stores the tokens of a refresh the hook stopped waiting for, before it exits", async () => {
    const { ctx } = await loggedIn();
    ctx.clock.now += 3600 * 1000;
    slowTokenEndpoint(ctx, 60);
    const request = authedRequest(ctx, "/me");
    await new Promise((resolve) => setTimeout(resolve, 10)); // the hook's deadline: it answers and leaves
    expect(loadCredentials(ctx)?.refresh_token).toBe("trt_1");
    await settleRefreshes(2000);
    expect(loadCredentials(ctx)).toMatchObject({ access_token: "at-2", refresh_token: "trt_2" });
    expect(existsSync(join(ctx.tempaHome, "credentials.lock"))).toBe(false);
    await request;
  });

  it("releases the refresh lock when the token endpoint stays silent past the wait", async () => {
    const { ctx } = await loggedIn();
    ctx.clock.now += 3600 * 1000;
    slowTokenEndpoint(ctx, 150);
    const request = authedRequest(ctx, "/me");
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(existsSync(join(ctx.tempaHome, "credentials.lock"))).toBe(true);
    await settleRefreshes(20);
    expect(existsSync(join(ctx.tempaHome, "credentials.lock"))).toBe(false);
    expect(loadCredentials(ctx)?.refresh_token).toBe("trt_1");
    await request; // not a hook process: the test lets the refresh end
  });

  it("shows the revocation message verbatim", async () => {
    const { ctx, cp } = await loggedIn();
    cp.revoked = true;
    const err = await authedRequest(ctx, "/me").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(AuthError);
    expect((err as AuthError).message).toBe(
      "This device was revoked by an admin on 2026-10-17. Run 'tempa login' to connect it again.",
    );
    ctx.clock.now += 3600 * 1000;
    const viaRefresh = await authedRequest(ctx, "/me").catch((e: unknown) => e);
    expect((viaRefresh as AuthError).kind).toBe("revoked");
    expect((viaRefresh as AuthError).message).toContain("revoked by an admin");
  });
});

describe("tempa status and logout", () => {
  it("shows endpoint, user, device id and login state", async () => {
    const { ctx } = await loggedIn();
    ctx.out.length = 0;
    expect(await run(["status"], ctx)).toBe(0);
    const text = ctx.out.join("\n");
    expect(text).toContain(`Endpoint:     ${ENDPOINT} (~/.tempa/config.json)`);
    expect(text).toContain("Login:        logged in");
    expect(text).toContain("User:         dev@example.com");
    expect(text).toContain("Device:       dev-1");
    expect(text).toContain("Default team: team-platform");
  });

  it("says when it could not verify the login", async () => {
    const { ctx } = await loggedIn();
    ctx.fetch = () => Promise.reject(new TypeError("fetch failed"));
    ctx.out.length = 0;
    expect(await run(["status"], ctx)).toBe(0);
    expect(ctx.out.join("\n")).toContain("control plane unreachable");
  });

  it("shows a suspended organisation and keeps the login (TEMPA-055)", async () => {
    const { ctx, cp } = await loggedIn();
    const suspended = {
      status: 403,
      json: { detail: "This Tempa organisation is suspended. Ask your Tempa administrator." },
    };
    cp.extra["GET /v1/me"] = () => suspended;
    ctx.out.length = 0;
    expect(await run(["status"], ctx)).toBe(0);
    const text = ctx.out.join("\n");
    expect(text).toContain("your organisation is suspended");
    expect(text).toContain("This Tempa organisation is suspended. Ask your Tempa administrator.");
    expect(loadCredentials(ctx)).toBeDefined();

    // The refresh is refused the same way: still a suspension, never a lost login.
    const fetchCp = ctx.fetch;
    ctx.fetch = (input, init) =>
      String(input).endsWith("/v1/device/token")
        ? Promise.resolve(
            new Response(
              JSON.stringify({ error: "access_denied", error_description: suspended.json.detail }),
              {
                status: 403,
                headers: { "content-type": "application/json" },
              },
            ),
          )
        : fetchCp(input, init);
    ctx.clock.now += 3600 * 1000;
    ctx.out.length = 0;
    expect(await run(["status"], ctx)).toBe(0);
    expect(ctx.out.join("\n")).toContain("your organisation is suspended");
    expect(loadCredentials(ctx)).toBeDefined();
  });

  it("exits 1 when logged out, and after a revocation", async () => {
    const { ctx, cp } = await loggedIn();
    cp.revoked = true;
    expect(await run(["status"], ctx)).toBe(1);
    expect(ctx.out.join("\n")).toContain("device revoked");
    ctx.out.length = 0;
    expect(await run(["logout"], ctx)).toBe(0);
    expect(loadCredentials(ctx)).toBeUndefined();
    expect(await run(["status"], ctx)).toBe(1);
    expect(ctx.out.join("\n")).toContain("not logged in");
  });

  it("flags credentials for another endpoint", async () => {
    const { ctx } = await loggedIn();
    writeJson(ctx.managedConfigPath, { endpoint: "https://other.example.test" });
    expect(await run(["status"], ctx)).toBe(1);
    expect(ctx.out.join("\n")).toContain(
      "Logged in to https://tempa.example.test, not to https://other.example.test",
    );
  });
});
