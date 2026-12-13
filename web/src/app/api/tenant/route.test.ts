import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { getAccessToken, getSession } from "@/lib/auth";
import { SESSION_COOKIE } from "@/lib/session";
import { POST } from "./route";

vi.mock("@/lib/auth", () => ({
  getAccessToken: vi.fn(async () => null),
  getSession: vi.fn(async () => null),
}));

const login = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof ApiModule>()),
  createApiClient: (options: { tenant?: string }) => ({ login: () => login(options.tenant) }),
}));
import type * as ApiModule from "@/lib/api";

const SITE = "https://tempa.test";

function post(
  headers: Record<string, string>,
  form: Record<string, string> = { tenant: "acme" },
): NextRequest {
  return new NextRequest(`${SITE}/api/tenant`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded", ...headers },
    body: new URLSearchParams(form),
  });
}

const SAME_SITE = { origin: SITE, "sec-fetch-site": "same-origin" };

function signedIn() {
  vi.mocked(getSession).mockResolvedValue({
    sub: "oid",
    name: "Pat",
    email: "pa@partner.example",
    accessExpiresAt: Date.now() + 3_600_000,
    via: "entra",
  });
  vi.mocked(getAccessToken).mockResolvedValue("token");
}

describe("POST /api/tenant, signed in (TEMPA-252)", () => {
  afterEach(() => {
    vi.mocked(getSession).mockResolvedValue(null);
    vi.mocked(getAccessToken).mockResolvedValue(null);
    login.mockReset();
  });

  it("lands Open in client on the client's Overview, past the landing redirect", async () => {
    signedIn();
    login.mockResolvedValue({ tenant: "client-a", signin_tenant: "partner" });
    const response = await POST(post(SAME_SITE, { tenant: "client-a", to: "overview" }));
    expect(login).toHaveBeenCalledWith("client-a");
    expect(response.headers.get("location")).toBe(`${SITE}/?view=overview`);
    expect(response.cookies.get(SESSION_COOKIE)?.value).toBeTruthy();
  });

  it("lands the header switcher and Back on /", async () => {
    signedIn();
    login.mockResolvedValue({ tenant: "partner", signin_tenant: "partner" });
    const response = await POST(post(SAME_SITE, { tenant: "" }));
    expect(login).toHaveBeenCalledWith(undefined);
    expect(response.headers.get("location")).toBe(`${SITE}/`);
  });

  it("goes nowhere else, whatever `to` says", async () => {
    signedIn();
    login.mockResolvedValue({ tenant: "acme", signin_tenant: "partner" });
    const response = await POST(post(SAME_SITE, { tenant: "acme", to: "https://evil.example.com" }));
    expect(response.headers.get("location")).toBe(`${SITE}/`);
  });

  it("sends a refused switch to the Overview with the reason", async () => {
    signedIn();
    login.mockRejectedValue(new ApiError("login", 403, "not a member"));
    const response = await POST(post(SAME_SITE, { tenant: "client-a", to: "overview" }));
    expect(response.headers.get("location")).toBe(`${SITE}/?tenant_error=not_member`);
    expect(response.cookies.get(SESSION_COOKIE)).toBeUndefined();
  });
});

beforeEach(() => {
  vi.stubEnv("TEMPA_WEB_URL", SITE);
});

afterEach(() => {
  vi.unstubAllEnvs();
});

// Signed out, so a request that passes the origin check goes on to sign-in instead of being refused.
const SIGN_IN = `${SITE}/login`;
const REFUSED = `${SITE}/?tenant_error=cross_site`;

describe("POST /api/tenant", () => {
  it("accepts the switcher's post with this app's origin", async () => {
    const response = await POST(post({ origin: SITE, "sec-fetch-site": "same-origin" }));
    expect(response.headers.get("location")).toBe(SIGN_IN);
  });

  it("accepts a same-origin post whose Origin the browser sent as null", async () => {
    const response = await POST(post({ origin: "null", "sec-fetch-site": "same-origin" }));
    expect(response.headers.get("location")).toBe(SIGN_IN);
  });

  it("refuses a post from another site", async () => {
    for (const headers of <Record<string, string>[]>[
      { origin: "https://evil.example.com" },
      { origin: "null", "sec-fetch-site": "cross-site" },
      { origin: "null", "sec-fetch-site": "same-site" },
      { origin: "null" },
    ]) {
      const response = await POST(post(headers));
      expect(response.headers.get("location"), JSON.stringify(headers)).toBe(REFUSED);
    }
  });
});
