import { describe, expect, it } from "vitest";
import {
  loginErrorPage,
  moduleLinks,
  publicAction,
  signupStartPage,
  slotComponents,
  trustPages,
  whyPages,
  type ModuleSlots,
} from "./module-slots";
import { WHY_PAGES, type WhyPage } from "./positioning";
import { TRUST_PAGES } from "./trust";

// Explicit slots throughout: the build's own (MODULE_SLOTS) depend on the modules the overlay brought.
const Card = () => null;
const Other = () => null;

const REPORTS: ModuleSlots = {
  people: Card,
  operatorLinks: [{ href: "/operator/reports", label: "Reports", feature: "reports" }],
  settingsLinks: [{ href: "/settings/reports", label: "Reports" }],
  loginErrorPages: { reports_closed: "/reports/closed" },
};
const NOTES: ModuleSlots = {
  people: Other,
  publicAction: async () => ({ href: "/notes", label: "Take notes", external: false }),
};

describe("module slots", () => {
  it("are empty without modules: no card, tab, call to action or login page of a module", async () => {
    expect(slotComponents("people", [])).toEqual([]);
    expect(moduleLinks("operatorLinks", {}, [])).toEqual([]);
    expect(await publicAction([])).toEqual({
      href: "/contact?kind=demo",
      label: "Apply for access",
      external: false,
    });
    expect(loginErrorPage("reports_closed", [])).toBeNull();
  });

  it("render every module's component of a slot, in the order of the modules", () => {
    expect(slotComponents("people", [REPORTS, NOTES])).toEqual([Card, Other]);
    expect(slotComponents("operatorTenant", [REPORTS, NOTES])).toEqual([]);
  });

  it("show a module's tab only where the installation has its feature", () => {
    expect(moduleLinks("operatorLinks", { features: ["reports"] }, [REPORTS])).toHaveLength(1);
    expect(moduleLinks("operatorLinks", { features: [] }, [REPORTS])).toEqual([]);
    expect(moduleLinks("settingsLinks", { features: [] }, [REPORTS])).toEqual([
      { href: "/settings/reports", label: "Reports" },
    ]);
  });

  it("take a module's call to action, and the core's when the module fails", async () => {
    expect(await publicAction([REPORTS, NOTES])).toEqual({
      href: "/notes",
      label: "Take notes",
      external: false,
    });
    const failing: ModuleSlots = { publicAction: () => Promise.reject(new Error("down")) };
    expect((await publicAction([failing])).href).toBe("/contact?kind=demo");
  });

  it("send a sign-in refusal a module explains to its page, any other to the login page", () => {
    expect(loginErrorPage("reports_closed", [REPORTS])).toBe("/reports/closed");
    expect(loginErrorPage("no_organisation", [REPORTS])).toBeNull();
    expect(loginErrorPage("toString", [REPORTS])).toBeNull();
    expect(loginErrorPage(null, [REPORTS])).toBeNull();
  });

  it("send a sign-in to create an organisation that cannot start back to a module's page, else to /login", () => {
    expect(signupStartPage([])).toBe("/login");
    expect(signupStartPage([NOTES, { signupPage: "/join" }])).toBe("/join");
  });

  it("list the core's trust pages, then each module's, and only the core's without modules", () => {
    const core = trustPages([]);
    expect(core).toEqual(TRUST_PAGES);
    const terms = { href: "/terms", label: "Terms" };
    expect(trustPages([REPORTS, { trustPages: [terms] }])).toEqual([...TRUST_PAGES, terms]);
  });

  it("list the core's positioning pages, then each module's, never replacing a core page", () => {
    expect(whyPages([])).toEqual(WHY_PAGES);
    const page = (slug: string): WhyPage => ({ slug, label: slug, title: slug, lead: "", sections: [] });
    const hosted = page("hosted");
    expect(whyPages([REPORTS, { whyPages: [hosted, page("security")] }])).toEqual([...WHY_PAGES, hosted]);
  });
});
