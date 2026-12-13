import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { POST } from "./route";

const SITE = "https://tempa.test";

function post(fields: Record<string, string>, origin: string | null = SITE, fetchSite?: string): NextRequest {
  const headers: Record<string, string> = {
    "content-type": "application/x-www-form-urlencoded",
    "x-forwarded-for": "198.51.100.7",
  };
  if (origin) headers.origin = origin;
  if (fetchSite) headers["sec-fetch-site"] = fetchSite;
  return new NextRequest(`${SITE}/api/contact`, { method: "POST", headers, body: new URLSearchParams(fields) });
}

const FIELDS = {
  request_id: "6f1c2c56-8f43-4c4b-9a35-1a3f1c0b2a11",
  kind: "demo",
  name: "Ada Example",
  email: "ada@example.com",
  company: "Example BV",
  website: "",
};

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>;

beforeEach(() => {
  vi.stubEnv("TEMPA_WEB_URL", SITE);
  vi.stubEnv("TEMPA_API_URL", "http://api.test");
  fetchMock = vi.fn<typeof fetch>(async () => Response.json({ received: true }, { status: 202 }));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("POST /api/contact (TEMPA-109)", () => {
  it("forwards the request to tempa-api and thanks the visitor, with nothing of theirs in the URL", async () => {
    const response = await POST(post(FIELDS));
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(`${SITE}/contact?sent=1`);
    expect(response.headers.get("set-cookie")).toBeNull();
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(String(url)).toBe("http://api.test/v1/contact");
    expect((init?.headers as Record<string, string>)["x-forwarded-for"]).toBe("198.51.100.7");
    expect(JSON.parse(String(init?.body))).toMatchObject({ name: "Ada Example", kind: "demo" });
  });

  it("refuses a post from another site without forwarding it", async () => {
    const response = await POST(post(FIELDS, "https://evil.example.com"));
    expect(response.headers.get("location")).toBe(`${SITE}/contact?error=cross_site`);
    expect(fetchMock).not.toHaveBeenCalled();
    await POST(post(FIELDS, null));
    expect(fetchMock).not.toHaveBeenCalled();
    for (const [origin, site] of [
      ["https://evil.example.com", "cross-site"],
      ["null", "cross-site"],
      ["null", "same-site"],
      [null, "cross-site"],
      ["null", undefined],
    ] as const) {
      const refused = await POST(post(FIELDS, origin, site));
      expect(refused.headers.get("location")).toBe(`${SITE}/contact?error=cross_site`);
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("accepts a same-origin post whose Origin the browser sent as null", async () => {
    const response = await POST(post(FIELDS, "null", "same-origin"));
    expect(response.headers.get("location")).toBe(`${SITE}/contact?sent=1`);
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("sends an incomplete form back without asking tempa-api", async () => {
    const response = await POST(post({ ...FIELDS, email: "" }));
    expect(response.headers.get("location")).toBe(`${SITE}/contact?error=invalid`);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("tells the visitor when tempa-api limits, is off or cannot deliver", async () => {
    for (const [status, error] of [
      [429, "rate_limited"],
      [503, "unavailable"],
      [502, "failed"],
    ] as const) {
      fetchMock.mockResolvedValueOnce(Response.json({ detail: "x" }, { status }));
      const response = await POST(post(FIELDS));
      expect(response.headers.get("location")).toBe(`${SITE}/contact?error=${error}`);
    }
  });
});
