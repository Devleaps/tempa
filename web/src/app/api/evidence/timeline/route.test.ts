import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getAccessToken } from "@/lib/auth";
import { GET } from "./route";

vi.mock("@/lib/auth", () => ({
  getAccessToken: vi.fn(async (): Promise<string | null> => null),
  getSession: vi.fn(async () => null),
}));

const API = "https://api.tempa.test";
const ID = "0b5b8a52-6d1e-4c8a-9a51-2f2b5f7d3c11";
const url = (id = ID, format = "text") =>
  new Request(`https://tempa.test/api/evidence/timeline?id=${id}&format=${format}`);

beforeEach(() => {
  vi.stubEnv("TEMPA_API_URL", API);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.mocked(getAccessToken).mockResolvedValue(null);
});

describe("GET /api/evidence/timeline", () => {
  it("refuses a visitor who is not signed in, and an id that is no uuid, without asking tempa-api", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    expect((await GET(url())).status).toBe(401);
    vi.mocked(getAccessToken).mockResolvedValue("viewer-token");
    expect((await GET(url("../tenant/export"))).status).toBe(404);
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    ["text", "txt", "text/plain"],
    ["json", "json", "application/json"],
    ["html", "json", "application/json"],
  ])("downloads %s as a .%s attachment that no browser renders", async (format, extension, type) => {
    vi.mocked(getAccessToken).mockResolvedValue("auditor-token");
    const fetch = vi.fn(async () => new Response("<script>alert(1)</script>", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    const response = await GET(url(ID, format));
    expect(response.headers.get("content-type")).toContain(type);
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(response.headers.get("content-disposition")).toBe(
      `attachment; filename="timeline-${ID}.${extension}"`,
    );
    const [called, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(called).toBe(
      `${API}/v1/decision-trails/${ID}/timeline/export?format=${format === "text" ? "text" : "json"}`,
    );
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer auditor-token");
  });

  it("passes tempa-api's refusal on", async () => {
    vi.mocked(getAccessToken).mockResolvedValue("lead-token");
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "only auditors and platform owners of the whole tenant" }), {
            status: 403,
            headers: { "content-type": "application/json" },
          }),
      ),
    );
    const response = await GET(url());
    expect(response.status).toBe(403);
    expect((await response.json()).detail).toContain("only auditors");
  });
});
