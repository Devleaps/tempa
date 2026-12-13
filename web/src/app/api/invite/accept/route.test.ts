import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { INVITE_COOKIE, encodeInviteCookie } from "@/lib/invite";
import { POST } from "./route";

vi.mock("@/lib/auth", () => ({
  getAccessToken: vi.fn(async () => null),
  getSession: vi.fn(async () => null),
}));

const SITE = "https://tempa.test";
const TOKEN = `tinv_${"a".repeat(43)}`;

/** The accept form's post as a browser sends it: `origin` null when the page set no referrer. */
function post(headers: Record<string, string>, cookie: string = encodeInviteCookie(TOKEN)): NextRequest {
  return new NextRequest(`${SITE}/api/invite/accept`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded", cookie: `${INVITE_COOKIE}=${cookie}`, ...headers },
    body: "",
  });
}

beforeEach(() => {
  vi.stubEnv("TEMPA_WEB_URL", SITE);
});

afterEach(() => {
  vi.unstubAllEnvs();
});

// Signed out, so a request that passes the origin check goes on to sign-in instead of being refused.
const SIGN_IN = `${SITE}/login?next=/invite`;
const REFUSED = `${SITE}/invite?error=cross_site`;

describe("POST /api/invite/accept", () => {
  it("accepts the form post from the invite page with its own origin", async () => {
    const response = await POST(post({ origin: SITE, "sec-fetch-site": "same-origin" }));
    expect(response.headers.get("location")).toBe(SIGN_IN);
  });

  it("accepts a same-origin form post whose Origin the browser sent as null", async () => {
    const response = await POST(post({ origin: "null", "sec-fetch-site": "same-origin" }));
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(SIGN_IN);
  });

  it("refuses a post from another site", async () => {
    for (const headers of <Record<string, string>[]>[
      { origin: "https://evil.example.com" },
      { origin: "https://evil.example.com", "sec-fetch-site": "cross-site" },
      { origin: "null", "sec-fetch-site": "cross-site" },
      { origin: "null", "sec-fetch-site": "same-site" },
      { "sec-fetch-site": "cross-site" },
      { origin: "null" },
      {},
    ]) {
      const response = await POST(post(headers));
      expect(response.headers.get("location"), JSON.stringify(headers)).toBe(REFUSED);
    }
  });

  // TEMPA-230: an invite cookie this app did not sign (planted by another host, edited) is no invite.
  it("refuses an unsigned or edited invite cookie", async () => {
    const same = { origin: SITE, "sec-fetch-site": "same-origin" };
    const signed = encodeInviteCookie(TOKEN);
    for (const cookie of [TOKEN, `${TOKEN}.forged`, `tinv_${"b".repeat(43)}${signed.slice(signed.indexOf("."))}`]) {
      const response = await POST(post(same, cookie));
      expect(response.headers.get("location"), cookie).toBe(`${SITE}/invite?error=not_found`);
    }
  });
});
