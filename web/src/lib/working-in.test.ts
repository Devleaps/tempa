import { describe, expect, it, vi } from "vitest";
import type { MyTenants } from "./api-types";
import {
  currentTenantName,
  heldTenants,
  openInClient,
  switchLanding,
  tenantErrorText,
  workingIn,
} from "./working-in";

// Working in another tenant (TEMPA-252): a partner admin of `partner` opens its client `client-a`.

const tenants: MyTenants = {
  current: "client-a",
  signin: "partner",
  tenants: [
    { id: "client-a", name: "Client A", roles: ["auditor"], current: true, signin: false },
    { id: "client-b", name: "Client B", roles: [], current: false, signin: false },
    { id: "partner", name: "Partner BV", roles: ["partner_admin"], current: false, signin: true },
  ],
};

describe("workingIn", () => {
  it("names the client and the partner when a partner's person works in its client", () => {
    expect(
      workingIn({ tenant: "client-a", signin_tenant: "partner", tenant_partner: "partner" }, tenants),
    ).toEqual({
      tenant: { id: "client-a", name: "Client A" },
      home: { id: "partner", name: "Partner BV" },
      asPartner: true,
    });
  });

  it("is not as partner in a tenant another partner manages, or none", () => {
    expect(
      workingIn({ tenant: "client-a", signin_tenant: "partner", tenant_partner: "other" }, tenants)
        ?.asPartner,
    ).toBe(false);
    expect(
      workingIn({ tenant: "client-a", signin_tenant: "partner", tenant_partner: null }, tenants)?.asPartner,
    ).toBe(false);
  });

  it("is nothing in the viewer's own tenant, for a login without one, or before /v1/me answered", () => {
    expect(
      workingIn({ tenant: "partner", signin_tenant: "partner", tenant_partner: null }, tenants),
    ).toBeNull();
    expect(
      workingIn({ tenant: "client-a", signin_tenant: null, tenant_partner: "partner" }, tenants),
    ).toBeNull();
    expect(workingIn(null, tenants)).toBeNull();
  });

  it("falls back to the ids when the person's tenants are unknown", () => {
    const shown = workingIn(
      { tenant: "client-a", signin_tenant: "partner", tenant_partner: "partner" },
      null,
    );
    expect(shown?.tenant.name).toBe("client-a");
    expect(shown?.home.name).toBe("partner");
  });
});

describe("currentTenantName (the side menu)", () => {
  it("is the name of the tenant the viewer works in", () => {
    expect(currentTenantName({ tenant: "client-a" }, tenants)).toBe("Client A");
    expect(currentTenantName({ tenant: "partner" }, tenants)).toBe("Partner BV");
  });

  it("is the id without the tenants, and nothing without either", () => {
    expect(currentTenantName({ tenant: "acme" }, null)).toBe("acme");
    expect(currentTenantName(null, tenants)).toBe("Client A");
    expect(currentTenantName(null, null)).toBeNull();
  });
});

describe("heldTenants", () => {
  it("lists only the tenants with a role, so a revoked client asks for a grant again", () => {
    expect(heldTenants(tenants)).toEqual(["client-a", "partner"]);
    expect(heldTenants(null)).toEqual([]);
  });
});

describe("Open in client", () => {
  it("switches at once where the viewer holds a role", async () => {
    const grant = vi.fn(async () => ({}));
    const switchTo = vi.fn();
    await openInClient({ held: true, grant, switchTo });
    expect(grant).not.toHaveBeenCalled();
    expect(switchTo).toHaveBeenCalledOnce();
  });

  it("grants first, then switches, where the viewer holds none", async () => {
    const order: string[] = [];
    await openInClient({
      held: false,
      grant: async () => order.push("grant"),
      switchTo: () => order.push("switch"),
    });
    expect(order).toEqual(["grant", "switch"]);
  });

  it("does not switch when the grant is refused", async () => {
    const switchTo = vi.fn();
    await expect(
      openInClient({ held: false, grant: () => Promise.reject(new Error("403")), switchTo }),
    ).rejects.toThrow("403");
    expect(switchTo).not.toHaveBeenCalled();
  });

  it("lands on the Overview only when asked, and nowhere else", () => {
    expect(switchLanding("overview")).toBe("/?view=overview");
    expect(switchLanding(null)).toBe("/");
    expect(switchLanding("https://evil.example.com")).toBe("/");
  });
});

describe("tenantErrorText (the Overview)", () => {
  it("says why a switch failed", () => {
    expect(tenantErrorText("not_member")).toContain("no role in that tenant");
    expect(tenantErrorText("cross_site")).toContain("did not come from this page");
    expect(tenantErrorText("failed")).toContain("could not reach");
  });

  it("treats an unknown code as a failure, and no code as nothing", () => {
    expect(tenantErrorText("<script>")).toBe(tenantErrorText("failed"));
    expect(tenantErrorText(undefined)).toBeNull();
    expect(tenantErrorText("")).toBeNull();
    expect(tenantErrorText(["not_member", "x"])).toBeNull();
  });
});
