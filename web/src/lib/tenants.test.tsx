import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { TenantSwitcher, switcherValue } from "@/components/tenant-switcher";
import { TENANT_HEADER, createApiClient } from "./api";
import type { MyTenant } from "./api-types";
import { forward } from "./bff";
import {
  decodeLoginTenant,
  decodeSession,
  encodeLoginTenant,
  encodeSession,
  isTenantId,
  sessionTenant,
  withTenant,
  type Session,
} from "./session";

// One person in several tenants (TEMPA-066): the session carries the chosen tenant, every call names it.

const SECRET = "x".repeat(40);
const session: Session = {
  sub: "oid",
  name: "Joost",
  email: "consultant@example.com",
  accessExpiresAt: 1,
  via: "entra",
};

const tenants: MyTenant[] = [
  { id: "acme", name: "Acme", roles: ["team_lead"], current: false, signin: false },
  { id: "devleaps", name: "Devleaps", roles: ["platform_owner"], current: true, signin: true },
];

function okFetch(body: unknown = {}) {
  return vi.fn<(url: string | URL | Request, init?: RequestInit) => Promise<Response>>(
    async () =>
      new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } }),
  );
}

describe("the session's tenant", () => {
  it("round-trips, and switching back drops it", () => {
    const inAcme = withTenant(session, "acme");
    expect(decodeSession(encodeSession(inAcme, SECRET), SECRET)).toEqual({ ...session, tenant: "acme" });
    expect(withTenant(inAcme, "")).toEqual(session);
    expect(withTenant(inAcme, null)).toEqual(session);
  });

  it("never carries something that is not a tenant id", () => {
    for (const bad of ["../acme", "", "a b", "x".repeat(65), 42, null]) expect(isTenantId(bad)).toBe(false);
    expect(isTenantId("acme-corp.eu_1")).toBe(true);
    const forged = encodeSession({ ...session, tenant: "../x" } as Session, SECRET);
    expect(decodeSession(forged, SECRET)?.tenant).toBeUndefined();
    expect(withTenant(session, "a b")).toEqual(session);
  });
});

describe("choosing the tenant at sign-in (TEMPA-113)", () => {
  it("carries /login?tenant= signed through the Entra round trip", () => {
    const cookie = encodeLoginTenant("acme", SECRET);
    expect(cookie).not.toBeNull();
    expect(decodeLoginTenant(cookie, SECRET)).toBe("acme");
    expect(encodeLoginTenant("../acme", SECRET)).toBeNull();
    expect(encodeLoginTenant(undefined, SECRET)).toBeNull();
    // Forged or tampered: no tenant.
    expect(decodeLoginTenant("acme", SECRET)).toBeNull();
    expect(decodeLoginTenant(`${cookie}x`, SECRET)).toBeNull();
    expect(decodeLoginTenant(encodeLoginTenant("acme", "y".repeat(40)), SECRET)).toBeNull();
  });

  it("keeps the tenant in the session unless it is the sign-in's own", () => {
    expect(sessionTenant({ tenant: "devleaps", signin_tenant: "devleaps" })).toBeNull();
    expect(sessionTenant({ tenant: "acme", signin_tenant: "devleaps" })).toBe("acme");
    // No tenant of its own (a directory no tenant claims): always named.
    expect(sessionTenant({ tenant: "acme", signin_tenant: null })).toBe("acme");
  });
});

describe("calls name the tenant", () => {
  it("the server-side client sends X-Tempa-Tenant when the session chose one", async () => {
    const fetch = okFetch();
    await createApiClient({ baseUrl: "http://api", token: "tok", tenant: "acme", fetch }).myTenants();
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("http://api/v1/me/tenants");
    expect((init?.headers as Record<string, string>)[TENANT_HEADER]).toBe("acme");

    const plain = okFetch();
    await createApiClient({ baseUrl: "http://api", token: "tok", fetch: plain }).me();
    expect((plain.mock.calls[0]![1]?.headers as Record<string, string>)[TENANT_HEADER]).toBeUndefined();
  });

  it("the BFF proxy forwards the session's tenant", async () => {
    const fetch = okFetch({ members: [] });
    const request = {
      method: "GET",
      path: "/v1/nodes/team-data/members",
      origin: null,
      contentType: null,
      body: null,
    };
    const context = { apiBase: "http://api", token: "tok", expectedOrigin: "https://tempa.example", fetch };
    await forward(request, { ...context, tenant: "acme" });
    expect((fetch.mock.calls[0]![1]?.headers as Record<string, string>)[TENANT_HEADER]).toBe("acme");
    await forward(request, { ...context, tenant: null });
    expect((fetch.mock.calls[1]![1]?.headers as Record<string, string>)[TENANT_HEADER]).toBeUndefined();
  });
});

describe("the tenant switcher", () => {
  it("is shown only to people in several tenants", () => {
    expect(renderToStaticMarkup(<TenantSwitcher tenants={tenants.slice(1)} current="devleaps" />)).toBe("");
    const html = renderToStaticMarkup(<TenantSwitcher tenants={tenants} current="acme" />);
    expect(html).toContain('action="/api/tenant"');
    expect(html).toContain('<option value="acme" selected="">Acme</option>');
    expect(html).toContain('<option value="">Devleaps (your sign-in)</option>');
  });

  it("offers a suspended tenant but does not let you switch into it (TEMPA-055)", () => {
    const suspended: MyTenant[] = [{ ...tenants[0]!, status: "suspended" }, tenants[1]!];
    const html = renderToStaticMarkup(<TenantSwitcher tenants={suspended} current="devleaps" />);
    expect(html).toContain('<option value="acme" disabled="">Acme (suspended)</option>');
  });

  it("selects the sign-in's own tenant as the empty choice", () => {
    expect(switcherValue(tenants, "devleaps")).toBe("");
    expect(switcherValue(tenants, "acme")).toBe("acme");
    expect(switcherValue(tenants, "gone")).toBe("");
  });
});
