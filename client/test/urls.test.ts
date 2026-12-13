// TEMPA-237: the CLI follows only https URLs (http only to this machine), the control plane's own addresses only
// on the endpoint's origin, opens only https pages of the control plane, and pins the signing keys at login.

import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { run } from "../src/cli.js";
import { DiscoveryError, parseDiscovery } from "../src/discovery.js";
import { pinnedKeys } from "../src/key-pins.js";
import { Upstream } from "../src/mcp/upstream.js";
import { isSecureUrl, sameOrigin } from "../src/urls.js";
import { ENDPOINT, FakeControlPlane, discoveryDoc, expectMode, seedLogin, testContext } from "./helpers.js";
import { TEST_SIGNING_KEY } from "./profiles.js";

describe("which URLs count as secure", () => {
  it("takes https, and http only to this machine", () => {
    expect(isSecureUrl("https://tempa.example.test/device")).toBe(true);
    expect(isSecureUrl("http://127.0.0.1:8000/v1")).toBe(true);
    expect(isSecureUrl("http://localhost:3000")).toBe(true);
    for (const bad of [
      "http://tempa.example.test",
      "file:///etc/passwd",
      "file://C:/Windows/System32/calc.exe",
      "javascript:alert(1)",
      "not a url",
    ])
      expect(isSecureUrl(bad), bad).toBe(false);
  });

  it("compares origins: scheme, host and port", () => {
    expect(sameOrigin("https://tempa.example.test/v1", "https://tempa.example.test")).toBe(true);
    expect(sameOrigin("https://evil.example.com/v1", "https://tempa.example.test")).toBe(false);
    expect(sameOrigin("http://tempa.example.test/v1", "https://tempa.example.test")).toBe(false);
    expect(sameOrigin("https://tempa.example.test:8443", "https://tempa.example.test")).toBe(false);
  });
});

describe("the discovery document", () => {
  it("is taken when the control plane's addresses are on the endpoint", () => {
    expect(parseDiscovery(discoveryDoc(), ENDPOINT).api_url).toBe(`${ENDPOINT}/v1`);
  });

  it.each([
    ["api_url", "https://evil.example.com/v1"],
    ["token_endpoint", "https://evil.example.com/v1/device/token"],
    ["device_authorization_endpoint", "http://tempa.example.test/v1/device/code"],
    ["mcp_url", "https://evil.example.com/mcp"],
    ["otel_endpoint", "http://collector.example.com/v1/otlp"],
    ["web_url", "file:///tmp/x"],
  ])("is refused with %s %s", (key, value) => {
    expect(() => parseDiscovery({ ...discoveryDoc(), [key]: value }, ENDPOINT)).toThrow(DiscoveryError);
  });
});

describe("tempa login", () => {
  function setup(verification: string) {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock, ENDPOINT, [TEST_SIGNING_KEY]);
    cp.pendingPolls = 0;
    const answer = cp.fetch;
    ctx.fetch = async (input, init) => {
      const res = await answer(input, init);
      if (!String(input).endsWith("/v1/device/code")) return res;
      const body = (await res.json()) as Record<string, unknown>;
      return new Response(JSON.stringify({ ...body, verification_uri_complete: verification }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    };
    return ctx;
  }

  it("opens an https page of the control plane, and pins its signing keys", async () => {
    const ctx = setup(`${ENDPOINT}/device?user_code=ABCD-EFGH`);
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
    expect(ctx.opened).toEqual([`${ENDPOINT}/device?user_code=ABCD-EFGH`]);
    expect(pinnedKeys(ctx, ENDPOINT)).toEqual([TEST_SIGNING_KEY]);
    expectMode(join(ctx.tempaHome, "pinned-keys.json"), 0o600);
  });

  it.each([
    "file:///Applications/Calculator.app",
    "https://evil.example.com/device",
    "http://tempa.example.test/device",
  ])("does not open %s", async (url) => {
    const ctx = setup(url);
    expect(await run(["login", "--endpoint", ENDPOINT], ctx)).toBe(0);
    expect(ctx.opened).toEqual([]);
    expect(ctx.err.join("\n")).toContain(`not opening ${url}`);
  });
});

describe("the MCP proxy's upstream", () => {
  it("refuses an http MCP endpoint", async () => {
    const ctx = testContext();
    const cp = new FakeControlPlane(ctx.clock, ENDPOINT, [TEST_SIGNING_KEY]);
    cp.extra["POST /v1/mcp/session"] = () => ({
      json: {
        endpoint: "brain",
        url: "http://mcp.example.com/brain",
        headers: { Authorization: "Bearer k" },
        tools: null,
        expires_in: 3600,
      },
    });
    ctx.fetch = cp.fetch;
    seedLogin(ctx, cp);
    const why = { node: "devleaps", mode: "open" as const, version: "v" };
    const upstream = new Upstream(
      ctx,
      { name: "brain", url: "http://mcp.example.com/brain", auth: "tempa-device", tools: null, why },
      null,
      () => Promise.reject(new Error("must not connect")),
    );
    await expect(upstream.connect()).rejects.toThrow(/not an https URL; not connecting/);
  });
});
