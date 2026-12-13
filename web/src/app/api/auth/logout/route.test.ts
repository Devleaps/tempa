import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ACCESS_TOKEN_COOKIE,
  REFRESH_TOKEN_COOKIE,
  SESSION_COOKIE,
  encodeSession,
  encodeToken,
} from "@/lib/session";
import { POST } from "./route";

const logout = vi.hoisted(() => vi.fn(async () => ({ revoked: true })));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof ApiModule>()),
  createApiClient: () => ({ logout }),
}));
import type * as ApiModule from "@/lib/api";

const SITE = "https://tempa.test";

function post(headers: Record<string, string>, via: "tempa" | "entra" = "tempa"): NextRequest {
  const session = encodeSession({ sub: "s", name: "Ann", email: "ann@example.com", accessExpiresAt: 0, via });
  const cookie = [
    `${SESSION_COOKIE}=${session}`,
    `${ACCESS_TOKEN_COOKIE}=${encodeToken("access")}`,
    `${REFRESH_TOKEN_COOKIE}=${encodeToken("refresh")}`,
  ].join("; ");
  return new NextRequest(`${SITE}/api/auth/logout`, { method: "POST", headers: { cookie, ...headers } });
}

beforeEach(() => {
  vi.stubEnv("TEMPA_WEB_URL", SITE);
  logout.mockClear();
});

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("POST /api/auth/logout (TEMPA-229)", () => {
  it("ends a Tempa sign-in server-side, then drops the cookies", async () => {
    const response = await POST(post({ origin: SITE, "sec-fetch-site": "same-origin" }));
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(`${SITE}/login?signed_out=1`);
    expect(logout).toHaveBeenCalledTimes(1);
    expect(response.headers.get("set-cookie")).toContain(`${REFRESH_TOKEN_COOKIE}=;`);
  });

  it("has no Tempa session to end for a Microsoft sign-in", async () => {
    await POST(post({ origin: SITE, "sec-fetch-site": "same-origin" }, "entra"));
    expect(logout).not.toHaveBeenCalled();
  });

  it("refuses a post from another site", async () => {
    for (const headers of <Record<string, string>[]>[
      { origin: "https://evil.example.com" },
      { origin: "null", "sec-fetch-site": "cross-site" },
    ]) {
      const response = await POST(post(headers));
      expect(response.status, JSON.stringify(headers)).toBe(403);
    }
    expect(logout).not.toHaveBeenCalled();
  });
});
