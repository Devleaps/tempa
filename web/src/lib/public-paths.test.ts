import { describe, expect, it } from "vitest";
import { isPublicPath } from "./public-paths";

describe("paths without a session", () => {
  it("lets security.txt and the sign-in through (TEMPA-129)", () => {
    for (const path of [
      "/.well-known/security.txt",
      "/login",
      "/api/auth/callback",
      "/invite/abc",
      "/status", // the public status page (TEMPA-131)
      "/robots.txt", // search engines (TEMPA-100)
      "/sitemap.xml",
      "/home", // the public home page (TEMPA-101)
      "/why", // the positioning pages (TEMPA-103)
      "/why/security",
      "/docs", // the public docs (TEMPA-104)
      "/docs/install",
      "/security", // the trust pages (TEMPA-107)
      "/privacy/collected", // what Tempa collects (TEMPA-292), without signing in
      "/contact", // the contact form (TEMPA-109)
      "/api/contact",
      "/api/branding/client-a/logo-dark", // a client's logo on its sign-in page (#676)
    ]) {
      expect(isPublicPath(path), path).toBe(true);
    }
  });

  it("lets the public pages of the build's modules through, exactly", () => {
    // A hosted service's trust pages are a module's (TEMPA-107): public only when the build has them.
    expect(isPublicPath("/sub-processors", ["/sub-processors", "/legal"])).toBe(true);
    expect(isPublicPath("/legal", ["/sub-processors", "/legal"])).toBe(true);
    expect(isPublicPath("/sub-processors", [])).toBe(false);
    expect(isPublicPath("/legal", [])).toBe(false);
    expect(isPublicPath("/offers", ["/offers"])).toBe(true);
    expect(isPublicPath("/offers", [])).toBe(false);
    expect(isPublicPath("/offers/x", ["/offers"])).toBe(false);
  });

  it("keeps every page and the BFF behind the session", () => {
    for (const path of [
      "/",
      "/operator",
      "/operator/incidents",
      "/api/tempa/v1/me",
      "/api/tempa/v1/status",
      "/.well-known/other",
      "/invite",
      "/robots.txt.bak",
      "/sitemap.xml/x",
      "/homework",
      "/whyever",
      "/docsx",
      "/security/x",
      "/privacy", // only the public page below it; the tenant's Privacy page is /audit/privacy
      "/privacy/collected/x",
      "/legal/terms",
      "/api/contacts",
    ]) {
      expect(isPublicPath(path), path).toBe(false);
    }
  });
});
