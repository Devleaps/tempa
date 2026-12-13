import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ModuleSlots } from "@/lib/module-slots";
import { NotOperator, OperatorNav, operatorLinks } from "./operator-nav";

describe("the operator console's tabs", () => {
  const MODULE: ModuleSlots = {
    operatorLinks: [
      { href: "/operator/reports", label: "Reports", feature: "reports" },
      { href: "/operator/notes", label: "Notes" },
    ],
  };

  it("shows the core's tabs without modules", () => {
    expect(operatorLinks({ features: [] }, []).map((l) => l.href)).toEqual([
      "/operator",
      "/operator/health",
      "/operator/mcp-clients",
      "/operator/incidents",
    ]);
  });

  it("adds a module's tabs after the core's, where the installation has their features", () => {
    const hrefs = (features: string[]) => operatorLinks({ features }, [MODULE]).map((l) => l.href);
    expect(hrefs(["reports"]).slice(4)).toEqual(["/operator/reports", "/operator/notes"]);
    expect(hrefs([]).slice(4)).toEqual(["/operator/notes"]);
  });

  it("hides nothing for an older tempa-api that reports no features", () => {
    expect(operatorLinks({}, [MODULE])).toHaveLength(6);
  });

  it("renders the core's tabs", () => {
    const html = renderToStaticMarkup(<OperatorNav current="/operator" installation={{ features: [] }} />);
    expect(html).toContain('href="/operator/health"');
    expect(html).toContain('aria-current="page"');
  });
});

describe("the operator console's closed state (TEMPA-173)", () => {
  it("says why an operator without proven MFA cannot use it, and offers to sign out", () => {
    const html = renderToStaticMarkup(
      <NotOperator reason="Operator actions need a sign-in with multi-factor authentication." />,
    );
    expect(html).toContain("Sign in again with your second factor");
    expect(html).toContain("Operator actions need a sign-in with multi-factor authentication.");
    expect(html).toContain('action="/api/auth/logout"');
  });

  it("stays the plain explanation for everyone else", () => {
    const html = renderToStaticMarkup(<NotOperator reason={null} />);
    expect(html).toContain("For the installation&#x27;s operators");
    expect(html).not.toContain("/api/auth/logout");
  });
});
