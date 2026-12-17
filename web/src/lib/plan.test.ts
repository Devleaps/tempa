import { describe, expect, it } from "vitest";
import type { PlanPrice, TenantPlan } from "./api-types";
import { planNotices, planRefLabel } from "./plan";

const PRICE: PlanPrice = {
  currency: "EUR",
  per_developer_month: "12.00",
  per_developer_month_billed_monthly: "15.00",
  minimum_developers: null,
  minimum_year: null,
  from: false,
};

describe("plan notices (TEMPA-075)", () => {
  const status = (over: Partial<TenantPlan>): TenantPlan => ({
    tenant: "acme",
    plan: {
      id: "free",
      name: "Free",
      description: "",
      public: true,
      price: PRICE,
      entitlements: {},
      assigned: false,
    },
    catalogue: { version: 1, status: "proposal", decided_by: null, note: "" },
    entitlements: [],
    over: [],
    ...over,
  });

  it("has nothing to say within the plan, or to an older tempa-api", () => {
    expect(planNotices(null)).toBeNull();
    expect(planNotices(status({}))).toBeNull();
    expect(planNotices(status({ over: ["developers"] }))).toBeNull(); // no notices field
  });

  it("lists what is over and says that sessions keep working", () => {
    const notices = planNotices(
      status({
        over: ["developers"],
        notices: [{ key: "developers", message: "Developers: 9; the Free plan includes 5." }],
        enforcement: "soft",
      }),
    );
    expect(notices?.items).toEqual(["Developers: 9; the Free plan includes 5."]);
    expect(notices?.consequence).toContain("Nothing stops");
    const hard = planNotices(
      status({ over: ["developers"], notices: [{ key: "developers", message: "x" }], enforcement: "hard" }),
    );
    expect(hard?.consequence).toContain("New invites wait");
  });
});

describe("plan helpers (TEMPA-071)", () => {
  it("labels the plan that applies, and the default one", () => {
    expect(planRefLabel({ id: "team", name: "Team", assigned: true })).toBe("Team");
    expect(planRefLabel({ id: "free", name: "Free", assigned: false })).toBe("Free (default)");
    expect(planRefLabel(null)).toBe("—");
    expect(planRefLabel(undefined)).toBe("—");
  });
});
