import { NextRequest, type NextFetchEvent } from "next/server";
import { describe, expect, it, vi } from "vitest";
import { middleware } from "./middleware";

// A build whose module brings the public home page (the cloud module, Devleaps' own site).
vi.mock("@/generated/module-pages", () => ({ MODULE_PUBLIC_PAGES: ["/home", "/pricing"] }));

const BROWSER = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 Safari/605.1.15";

describe("the middleware at / with a module's home page (TEMPA-101)", () => {
  it("serves a signed-out visitor the home page, and counts the visit", async () => {
    const waitUntil = vi.fn();
    const request = new NextRequest("http://localhost/", { headers: { "user-agent": BROWSER } });
    const answer = await middleware(request, { waitUntil } as unknown as NextFetchEvent);
    expect(answer.headers.get("x-middleware-rewrite")).toMatch(/\/home$/);
    expect(waitUntil).toHaveBeenCalledTimes(1);
  });
});
