import { createHash } from "node:crypto";
import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getAccessToken } from "@/lib/auth";
import { CONNECT_COOKIE } from "@/lib/mcp-servers";
import { POST } from "./route";

vi.mock("@/lib/auth", () => ({
  getAccessToken: vi.fn(async () => "user-token"),
  getSession: vi.fn(async () => ({ tenant: "devleaps" })),
}));

const SITE = "https://tempa.test";
const SAME = { origin: SITE, "sec-fetch-site": "same-origin" };

function post(body: unknown, headers: Record<string, string> = SAME): NextRequest {
  return new NextRequest(`${SITE}/api/me/servers/connect`, {
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
}

let calls: { url: string; init: RequestInit }[] = [];
let answer: { status: number; body: unknown } = { status: 200, body: {} };

beforeEach(() => {
  vi.stubEnv("TEMPA_WEB_URL", SITE);
  vi.stubEnv("TEMPA_API_URL", "http://tempa-api.internal:8000");
  calls = [];
  answer = {
    status: 200,
    body: { endpoint: "company-docs", authorize_url: "https://atlas.example.com/oauth/authorize?state=s" },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify(answer.body), {
        status: answer.status,
        headers: { "content-type": "application/json" },
      });
    }),
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("POST /api/me/servers/connect", () => {
  it("binds this browser to the flow and answers where to sign in", async () => {
    const response = await POST(post({ endpoint: "company-docs" }));
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({
      authorize_url: "https://atlas.example.com/oauth/authorize?state=s",
    });
    const cookie = response.cookies.get(CONNECT_COOKIE);
    expect(cookie?.httpOnly).toBe(true);
    expect(cookie?.path).toBe("/v1/connections/callback");
    expect(cookie?.sameSite).toBe("lax");
    // tempa-api gets only the cookie's hash, with the person's own token.
    expect(calls[0]?.url).toBe("http://tempa-api.internal:8000/v1/me/connections/company-docs/start");
    const sent = JSON.parse(String(calls[0]?.init.body)) as { binding_hash: string };
    expect(sent.binding_hash).toBe(
      createHash("sha256")
        .update(cookie?.value ?? "")
        .digest("hex"),
    );
    expect(new Headers(calls[0]?.init.headers).get("authorization")).toBe("Bearer user-token");
  });

  it("refuses another site, an odd endpoint name and a signed-out browser", async () => {
    expect(
      (await POST(post({ endpoint: "company-docs" }, { origin: "https://evil.example.com" }))).status,
    ).toBe(403);
    expect((await POST(post({ endpoint: "../admin" }))).status).toBe(400);
    vi.mocked(getAccessToken).mockResolvedValueOnce(null);
    expect((await POST(post({ endpoint: "company-docs" }))).status).toBe(401);
    expect(calls).toEqual([]);
  });

  it("never sends the browser to a non-https address", async () => {
    answer.body = { endpoint: "company-docs", authorize_url: "javascript:alert(1)" };
    const response = await POST(post({ endpoint: "company-docs" }));
    expect(response.status).toBe(502);
    expect(response.cookies.get(CONNECT_COOKIE)).toBeUndefined();
  });

  it("passes tempa-api's refusal on", async () => {
    answer = { status: 422, body: { detail: "'crm' is not an MCP endpoint people sign in to themselves" } };
    const response = await POST(post({ endpoint: "crm" }));
    expect(response.status).toBe(422);
    expect(((await response.json()) as { detail: string }).detail).toContain("sign in to themselves");
  });
});
