import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { tenantErrorText } from "@/lib/working-in";
import { TenantBanner, TenantSwitchError } from "./working-in";

// The band while working in another tenant, and the switch error on the Overview (TEMPA-252).

describe("TenantBanner", () => {
  const working = {
    tenant: { id: "client-a", name: "Client A" },
    home: { id: "partner", name: "Partner BV" },
    asPartner: true,
  };

  it("says which client the viewer works in, as partner, with one click back to the partner", () => {
    const html = renderToStaticMarkup(<TenantBanner working={working} />);
    expect(html).toContain('role="region"');
    expect(html).toMatch(/Working in <strong[^>]*>Client A<\/strong> as partner/);
    expect(html).toMatch(
      /<form action="\/api\/tenant" method="post"><button type="submit"[^>]*>Back to Partner BV</,
    );
    // Back posts no tenant: /api/tenant returns the session to the sign-in's own tenant.
    expect(html).not.toContain('name="tenant"');
  });

  it("leaves out 'as partner' in a tenant the viewer is a member of otherwise", () => {
    const html = renderToStaticMarkup(<TenantBanner working={{ ...working, asPartner: false }} />);
    expect(html).not.toContain("as partner");
    expect(html).toContain("Back to Partner BV");
  });

  it("escapes a tenant's name", () => {
    const html = renderToStaticMarkup(
      <TenantBanner working={{ ...working, tenant: { id: "x", name: "<img src=x onerror=alert(1)>" } }} />,
    );
    expect(html).not.toContain("<img");
  });
});

describe("TenantSwitchError", () => {
  it("shows why the switch failed as an alert", () => {
    const html = renderToStaticMarkup(<TenantSwitchError text={tenantErrorText("not_member")} />);
    expect(html).toContain('role="alert"');
    expect(html).toContain("no role in that tenant");
  });

  it("shows nothing without an error", () => {
    expect(renderToStaticMarkup(<TenantSwitchError text={null} />)).toBe("");
  });
});
