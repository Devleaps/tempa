import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { POST } from "./route";

vi.mock("@/lib/auth", () => ({
  getAccessToken: vi.fn(async () => null),
  getSession: vi.fn(async () => null),
}));

const SITE = "https://tempa.test";
const params = { params: Promise.resolve({ id: "acme" }) };

function post(headers: Record<string, string>): NextRequest {
  return new NextRequest(`${SITE}/api/operator/tenants/acme/export`, { method: "POST", headers, body: "" });
}

beforeEach(() => {
  vi.stubEnv("TEMPA_WEB_URL", SITE);
});

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("POST /api/operator/tenants/[id]/export", () => {
  // Signed out, so a request that passes the origin check is answered 401 instead of 403.
  it("accepts a same-origin post, also when the browser sent Origin as null", async () => {
    for (const origin of [SITE, "null"]) {
      const response = await POST(post({ origin, "sec-fetch-site": "same-origin" }), params);
      expect(response.status, origin).toBe(401);
    }
  });

  it("refuses a post from another site", async () => {
    for (const headers of <Record<string, string>[]>[
      { origin: "https://evil.example.com" },
      { origin: "null", "sec-fetch-site": "cross-site" },
      { origin: "null", "sec-fetch-site": "same-site" },
      { origin: "null" },
    ]) {
      const response = await POST(post(headers), params);
      expect(response.status, JSON.stringify(headers)).toBe(403);
    }
  });
});
