import { describe, expect, it } from "vitest";
import nextConfig from "../next.config";

describe("browser hardening headers (TEMPA-129)", () => {
  it("refuses framing, sniffing and cross-site referrers on every path", async () => {
    const rules = await nextConfig.headers!();
    expect(rules).toHaveLength(1);
    expect(rules[0]!.source).toBe("/:path*");
    const headers = Object.fromEntries(rules[0]!.headers.map((h) => [h.key.toLowerCase(), h.value]));
    // The Content-Security-Policy is per request, with its nonce, from the middleware (TEMPA-175).
    expect(headers).toEqual({
      "x-frame-options": "DENY",
      "x-content-type-options": "nosniff",
      "referrer-policy": "same-origin",
      // TEMPA-230: https only, for a year, subdomains included.
      "strict-transport-security": "max-age=31536000; includeSubDomains",
    });
  });
});
