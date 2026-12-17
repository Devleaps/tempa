import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { sameOriginPost } from "./origin";

const SITE = "https://tempa.test";

function post(headers: Record<string, string>): NextRequest {
  return new NextRequest(`${SITE}/api/x`, { method: "POST", headers });
}

beforeEach(() => {
  vi.stubEnv("TEMPA_WEB_URL", SITE);
});

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("sameOriginPost", () => {
  it.each([
    [{ origin: SITE }],
    [{ origin: SITE, "sec-fetch-site": "same-origin" }],
    [{ origin: "null", "sec-fetch-site": "same-origin" }],
    [{ "sec-fetch-site": "same-origin" }],
  ])("accepts a post from this app's pages: %j", (headers) => {
    expect(sameOriginPost(post(headers))).toBe(true);
  });

  it.each([
    [{}],
    [{ origin: "null" }],
    [{ origin: "https://evil.example.com" }],
    [{ origin: "https://evil.example.com", "sec-fetch-site": "same-origin" }],
    [{ origin: "https://tempa.test.evil.example.com", "sec-fetch-site": "same-origin" }],
    [{ origin: "null", "sec-fetch-site": "cross-site" }],
    [{ origin: "null", "sec-fetch-site": "same-site" }],
    [{ origin: "null", "sec-fetch-site": "none" }],
    [{ origin: SITE, "sec-fetch-site": "cross-site" }],
    [{ "sec-fetch-site": "cross-site" }],
  ])("refuses anything else: %j", (headers) => {
    expect(sameOriginPost(post(headers))).toBe(false);
  });
});
