import { NextRequest, type NextFetchEvent } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BASELINE_POLICY } from "./lib/csp";
import { ACCESS_TOKEN_COOKIE, SESSION_COOKIE, encodeSession, encodeToken } from "./lib/session";
import { middleware } from "./middleware";

// The core on its own: no module's public pages, whatever the overlay brought into this build.
vi.mock("@/generated/module-pages", () => ({ MODULE_PUBLIC_PAGES: [] }));

const BROWSER = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 Safari/605.1.15";

function run(path: string, userAgent: string, cookie?: string) {
  const waitUntil = vi.fn();
  const headers: Record<string, string> = { "user-agent": userAgent };
  if (cookie) headers.cookie = cookie;
  const request = new NextRequest(`http://localhost${path}`, { headers });
  return { response: middleware(request, { waitUntil } as unknown as NextFetchEvent), waitUntil };
}

/** The cookies of a signed-in admin (an Entra sign-in whose access token is still fresh). */
function signedIn(): string {
  const session = encodeSession({
    sub: "u-1",
    name: "Ada Example",
    email: "ada@example.com",
    accessExpiresAt: Date.now() + 30 * 60_000,
    via: "entra",
  });
  return `${SESSION_COOKIE}=${session}; ${ACCESS_TOKEN_COOKIE}=${encodeToken("access-token")}`;
}

const PUBLIC_PAGES = [
  "/",
  "/home",
  "/login",
  "/why",
  "/why/eu",
  "/docs",
  "/docs/install",
  "/security",
  "/sub-processors",
  "/privacy/collected",
  "/legal",
  "/contact",
  "/status",
  "/invite/some-token",
  "/.well-known/security.txt",
  "/api/health",
];
const ADMIN_PAGES = [
  "/",
  "/setup",
  "/teams",
  "/teams/acme",
  "/people",
  "/devices",
  "/insights",
  "/insights/work",
  "/evidence",
  "/evidence/audit",
  "/evidence/privacy",
  "/guardrails/exceptions",
  "/config",
  "/config/drafts/d-1",
  "/catalogue/library",
  "/invite",
  "/choose-tenant",
  "/settings/connections",
  "/me/connections",
  "/me/devices",
  "/partner",
  "/partner/clients/acme",
  "/operator",
  "/operator/tenants/acme",
  "/operator/health",
  "/api/tempa/v1/me",
];

function nonceOf(policy: string | null): string | undefined {
  return policy?.match(/'nonce-([^']+)'/)?.[1];
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("the Content-Security-Policy on every page (TEMPA-175)", () => {
  it.each(PUBLIC_PAGES)("public %s: reported with a nonce, framing refused", async (path) => {
    const answer = await run(path, BROWSER).response;
    expect(answer.headers.get("content-security-policy")).toBe(BASELINE_POLICY);
    expect(nonceOf(answer.headers.get("content-security-policy-report-only"))).toBeTruthy();
  });

  it.each(ADMIN_PAGES)("admin %s, signed in: enforced with the nonce Next.js renders", async (path) => {
    vi.stubEnv("TEMPA_WEB_CSP_MODE", "enforce");
    const answer = await run(path, BROWSER, signedIn()).response;
    expect(answer.status).toBe(200);
    const policy = answer.headers.get("content-security-policy");
    expect(policy).toContain("script-src 'self' 'nonce-");
    expect(policy).toContain("frame-ancestors 'none'");
    expect(answer.headers.get("content-security-policy-report-only")).toBeNull();
    // The same policy goes on to the rendering as a request header: Next.js takes the nonce from it.
    const forwarded = answer.headers.get("x-middleware-request-content-security-policy");
    expect(nonceOf(forwarded)).toBe(nonceOf(policy));
  });

  it.each(ADMIN_PAGES.filter((p) => p !== "/"))(
    "admin %s, signed out: the redirect carries it too",
    async (path) => {
      vi.stubEnv("TEMPA_WEB_CSP_MODE", "enforce");
      const answer = await run(path, BROWSER).response;
      expect([307, 401]).toContain(answer.status);
      expect(nonceOf(answer.headers.get("content-security-policy"))).toBeTruthy();
    },
  );

  it("uses a new nonce for every request", async () => {
    const first = await run("/login", BROWSER).response;
    const second = await run("/login", BROWSER).response;
    const a = nonceOf(first.headers.get("content-security-policy-report-only"));
    expect(a).toBeTruthy();
    expect(a).not.toBe(nonceOf(second.headers.get("content-security-policy-report-only")));
  });
});

describe("the middleware at / (TEMPA-101)", () => {
  it("answers a Kubernetes probe of / at once, without the home page or a count", async () => {
    const { response, waitUntil } = run("/", "kube-probe/1.31");
    const answer = await response;
    expect(answer.status).toBe(200);
    expect(await answer.json()).toEqual({ status: "ok" });
    expect(answer.headers.get("x-middleware-rewrite")).toBeNull();
    expect(waitUntil).not.toHaveBeenCalled();
  });

  it("sends a signed-out visitor of / to the sign-in: the core has no home page (a module may bring one)", async () => {
    const { response, waitUntil } = run("/", BROWSER);
    const answer = await response;
    expect(answer.headers.get("x-middleware-rewrite")).toBeNull();
    expect(answer.status).toBe(307);
    expect(answer.headers.get("location")).toContain("/login");
    expect(waitUntil).not.toHaveBeenCalled();
  });

  it("still sends a probe of another page through the gate", async () => {
    const answer = await run("/tree", "kube-probe/1.31").response;
    expect(answer.status).toBe(307);
    expect(answer.headers.get("location")).toContain("/login");
  });
});
