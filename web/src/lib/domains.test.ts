import { describe, expect, it } from "vitest";
import type { TenantDomain } from "./api-types";
import { matchCall } from "./api";
import { checkMessage, joinSummary, looksLikeDomain } from "./domains";

const domain: TenantDomain = {
  domain: "acme.com",
  status: "verified",
  join_policy: "join",
  default_node: "team-data",
  record: { type: "TXT", name: "_tempa-verification.acme.com", value: "tempa-verification=abc" },
  verified_at: "2026-11-01T10:00:00Z",
  checked_at: "2026-11-01T10:00:00Z",
  check_error: null,
  created_by: "owner@acme.com",
  created_at: "2026-11-01T09:00:00Z",
};

describe("joinSummary", () => {
  it("says what a sign-in does now", () => {
    expect(joinSummary(domain)).toBe("People with a verified address here join as developer on team-data.");
    expect(joinSummary({ ...domain, join_policy: "approval" })).toBe(
      "People with a verified address here ask to join on team-data.",
    );
    expect(joinSummary({ ...domain, status: "lapsed" })).toBe(
      "People will join as developer on team-data once the domain is verified.",
    );
    expect(joinSummary({ ...domain, join_policy: "off" })).toBe("Joining is off.");
  });
});

describe("checkMessage", () => {
  it.each([
    ["match", "acme.com is verified."],
    ["missing", "No TXT record at _tempa-verification.acme.com yet"],
    ["mismatch", "none with the value Tempa gave"],
    ["error", "The DNS lookup failed (timeout). Nothing changed"],
  ] as const)("%s", (result, text) => {
    expect(checkMessage({ domain, check: { result, detail: "timeout" } })).toContain(text);
  });
});

describe("looksLikeDomain", () => {
  it.each([
    ["acme.com", true],
    ["@acme.com", true],
    ["mail.acme.co.uk", true],
    ["acme", false],
    ["ann@acme.com", false],
    ["https://acme.com", false],
    ["acme .com", false],
  ])("%s", (value, ok) => {
    expect(looksLikeDomain(value)).toBe(ok);
  });
});

describe("the domain calls", () => {
  it("take a domain name as one path segment", () => {
    expect(matchCall("POST", "/v1/tenant/domains/acme.com/verify")).toEqual({
      name: "verifyDomain",
      params: { domain: "acme.com" },
    });
    expect(matchCall("PATCH", "/v1/tenant/domains/acme.com")?.name).toBe("setDomainPolicy");
    expect(matchCall("DELETE", "/v1/tenant/domains/acme.com")?.name).toBe("removeDomain");
    expect(matchCall("POST", "/v1/tenant/domains/..%2Fx/verify")).toBeNull();
  });
});
