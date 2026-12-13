import { afterEach, describe, expect, it, vi } from "vitest";
import { countedPage, recordVisit } from "./funnel";

const BROWSER = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 Safari/605.1.15";

function headers(values: Record<string, string> = {}): Headers {
  return new Headers({ "user-agent": BROWSER, ...values });
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("funnel analytics (TEMPA-108)", () => {
  it("counts a person's view of a funnel page", () => {
    expect(countedPage("GET", "/pricing", headers())).toBe("pricing");
    expect(countedPage("GET", "/signup", headers())).toBe("signup");
    // The home page: the middleware passes "/home" for a visitor's "/" as well (TEMPA-101).
    expect(countedPage("GET", "/home", headers())).toBe("home");
  });

  it("does not count the Kubernetes probes", () => {
    expect(countedPage("GET", "/home", headers({ "user-agent": "kube-probe/1.31" }))).toBeNull();
  });

  it("does not count other pages, other methods, prefetches or robots", () => {
    expect(countedPage("GET", "/login", headers())).toBeNull();
    expect(countedPage("GET", "/pricing/x", headers())).toBeNull();
    expect(countedPage("HEAD", "/pricing", headers())).toBeNull();
    expect(countedPage("GET", "/pricing", headers({ "next-router-prefetch": "1" }))).toBeNull();
    expect(countedPage("GET", "/pricing", headers({ purpose: "prefetch" }))).toBeNull();
    expect(countedPage("GET", "/pricing", headers({ "sec-purpose": "prefetch;prerender" }))).toBeNull();
    expect(countedPage("GET", "/pricing", headers({ "user-agent": "Googlebot/2.1" }))).toBeNull();
    expect(countedPage("GET", "/pricing", headers({ "user-agent": "curl/8.7.1" }))).toBeNull();
    expect(countedPage("GET", "/pricing", new Headers())).toBeNull();
  });

  it("sends only the page with this server's funnel token, and never fails the page over a count", async () => {
    vi.stubEnv("TEMPA_API_URL", "http://api.test");
    vi.stubEnv("TEMPA_WEB_FUNNEL_TOKEN", "zz-test-funnel-token");
    const fetchImpl = vi.fn<typeof fetch>(async () => new Response(null, { status: 204 }));
    await recordVisit("pricing", fetchImpl);
    const [url, init] = fetchImpl.mock.calls[0]!;
    expect(String(url)).toBe("http://api.test/v1/funnel/visits");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ page: "pricing" });
    const sent = init?.headers as Record<string, string>;
    expect(sent.authorization).toBe("Bearer zz-test-funnel-token");
    expect(Object.keys(sent).map((h) => h.toLowerCase())).not.toContain("user-agent");

    const failing = vi.fn<typeof fetch>(async () => {
      throw new Error("down");
    });
    await expect(recordVisit("signup", failing)).resolves.toBeUndefined();
  });

  it("does not call tempa-api without a funnel token (TEMPA-234)", async () => {
    vi.stubEnv("TEMPA_API_URL", "http://api.test");
    vi.stubEnv("TEMPA_WEB_FUNNEL_TOKEN", "");
    const fetchImpl = vi.fn<typeof fetch>(async () => new Response(null, { status: 204 }));
    await recordVisit("pricing", fetchImpl);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});
