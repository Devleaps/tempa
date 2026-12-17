import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { TenantPlan } from "@/lib/api-types";
import { PlanNotice } from "./plan-notice";

const OVER: TenantPlan = {
  tenant: "acme",
  plan: {
    id: "free",
    name: "Free",
    description: "",
    public: true,
    price: {
      currency: "EUR",
      per_developer_month: "0.00",
      per_developer_month_billed_monthly: null,
      minimum_developers: null,
      minimum_year: null,
      from: false,
    },
    entitlements: {},
    assigned: false,
  },
  catalogue: { version: 1, status: "proposal", decided_by: "TEMPA-070", note: "" },
  entitlements: [],
  over: ["developers"],
  notices: [
    { key: "developers", message: "Developers: 9 active developers per month; the Free plan includes 5." },
  ],
  enforcement: "soft",
};

describe("PlanNotice (TEMPA-075)", () => {
  it("tells the platform owner what is over, that nothing stops, and where the plan is", () => {
    const html = renderToStaticMarkup(<PlanNotice status={OVER} />);
    expect(html).toContain('role="status"');
    expect(html).toContain("over its Free plan");
    expect(html).toContain("the Free plan includes 5");
    expect(html).toContain("Nothing stops");
    expect(html).toContain('href="/settings/plan"');
  });

  it("renders nothing within the plan", () => {
    expect(renderToStaticMarkup(<PlanNotice status={{ ...OVER, over: [], notices: [] }} />)).toBe("");
    expect(renderToStaticMarkup(<PlanNotice status={null} />)).toBe("");
  });
});
