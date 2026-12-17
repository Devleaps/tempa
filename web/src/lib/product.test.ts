import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import {
  HARNESSES,
  PRODUCT,
  contactUrl,
  isProductionSite,
  robotsFor,
  siteUrl,
  sitemapFor,
  sourceUrl,
} from "./product";

// The core on its own: no module's public pages, whatever the overlay brought into this build.
vi.mock("@/generated/module-pages", () => ({ MODULE_PUBLIC_PAGES: [] }));

describe("product name and domain (TEMPA-100)", () => {
  it("is Tempa by Devleaps on tempa.devleaps.nl", () => {
    expect(PRODUCT.name).toBe("Tempa");
    expect(PRODUCT.fullName).toBe("Tempa by Devleaps");
    expect(PRODUCT.domain).toBe("tempa.devleaps.nl");
  });

  it("names the web manifest the same", () => {
    const manifest = JSON.parse(
      readFileSync(new URL("../../public/site.webmanifest", import.meta.url), "utf8"),
    );
    expect(manifest).toMatchObject({ name: PRODUCT.fullName, short_name: PRODUCT.name });
  });

  it("claims only the harnesses the capability matrix supports (TEMPA-101)", () => {
    const matrix = JSON.parse(
      readFileSync(new URL("../../../api/tempa_api/harnesses.json", import.meta.url), "utf8"),
    ) as { harnesses: { id: string; name: string; support: string }[] };
    expect(HARNESSES.map((h) => h.id).sort()).toEqual(matrix.harnesses.map((h) => h.id).sort());
    for (const harness of matrix.harnesses) {
      const ours = HARNESSES.find((h) => h.id === harness.id)!;
      expect(ours.name, harness.id).toBe(harness.name);
      expect(ours.supported, harness.id).toBe(harness.support === "supported");
    }
  });

  it("takes the site URL from TEMPA_WEB_URL, else the product domain", () => {
    expect(siteUrl({ TEMPA_WEB_URL: "https://tempa.dev.example.com/" })).toBe(
      "https://tempa.dev.example.com",
    );
    expect(siteUrl({ TEMPA_WEB_URL: "http://localhost:3100" })).toBe("http://localhost:3100");
    expect(siteUrl({})).toBe("https://tempa.devleaps.nl");
    expect(siteUrl({ TEMPA_WEB_URL: "not a url" })).toBe("https://tempa.devleaps.nl");
    expect(siteUrl({ TEMPA_WEB_URL: "javascript:alert(1)" })).toBe("https://tempa.devleaps.nl");
  });

  it("knows the production site by its host", () => {
    expect(isProductionSite("https://tempa.devleaps.nl")).toBe(true);
    expect(isProductionSite("https://tempa.dev.example.com")).toBe(false);
    expect(isProductionSite("http://localhost:3100")).toBe(false);
  });

  it("keeps the contact link to https and mailto", () => {
    expect(contactUrl({ TEMPA_WEB_CONTACT_URL: "mailto:sales@example.com" })).toBe(
      "mailto:sales@example.com",
    );
    expect(contactUrl({ TEMPA_WEB_CONTACT_URL: "http://example.com" })).toBe("mailto:hello@devleaps.nl");
  });

  it("links the open-source repository only when an https URL is configured", () => {
    expect(sourceUrl({})).toBeNull();
    expect(sourceUrl({ TEMPA_WEB_SOURCE_URL: "  " })).toBeNull();
    expect(sourceUrl({ TEMPA_WEB_SOURCE_URL: "http://github.com/Devleaps/tempa" })).toBeNull();
    expect(sourceUrl({ TEMPA_WEB_SOURCE_URL: "javascript:alert(1)" })).toBeNull();
    expect(sourceUrl({ TEMPA_WEB_SOURCE_URL: " https://github.com/Devleaps/tempa " })).toBe(
      "https://github.com/Devleaps/tempa",
    );
  });
});

describe("robots.txt and sitemap.xml (TEMPA-100)", () => {
  it("lets search engines see the public pages of the production site only", () => {
    const robots = robotsFor("https://tempa.devleaps.nl");
    const rule = Array.isArray(robots.rules) ? robots.rules[0]! : robots.rules;
    expect(rule.disallow).toBe("/");
    expect(rule.allow).toEqual(expect.arrayContaining(["/why", "/status"]));
    expect(rule.allow).not.toContain("/pricing"); // pricing is not public for now
    for (const path of ["/", "/login", "/operator", "/v1/"]) expect(rule.allow).not.toContain(path);
    expect(robots.sitemap).toBe("https://tempa.devleaps.nl/sitemap.xml");
  });

  it("allows the home page as an exact match only (TEMPA-101)", () => {
    const robots = robotsFor("https://tempa.devleaps.nl");
    const rule = Array.isArray(robots.rules) ? robots.rules[0]! : robots.rules;
    expect(rule.allow).toContain("/$");
    expect(sitemapFor("https://tempa.devleaps.nl")[0]).toEqual({ url: "https://tempa.devleaps.nl/" });
  });

  it("keeps every other host out of the index", () => {
    const robots = robotsFor("https://tempa.dev.example.com");
    expect(robots.rules).toEqual({ userAgent: "*", disallow: "/" });
    expect(robots.sitemap).toBeUndefined();
  });

  it("lists the public pages with absolute URLs", () => {
    const urls = sitemapFor("https://tempa.devleaps.nl").map((entry) => entry.url);
    expect(urls).toContain("https://tempa.devleaps.nl/why");
    expect(urls).toContain("https://tempa.devleaps.nl/status");
    expect(urls).not.toContain("https://tempa.devleaps.nl/pricing");
    expect(urls.some((url) => url.includes("/login"))).toBe(false);
  });
});
