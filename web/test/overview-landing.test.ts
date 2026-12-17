/** The landing page per role on `/` (TEMPA-289): who is redirected where, and who keeps the Overview. */
import { renderToStaticMarkup } from "react-dom/server";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Me, ModuleMenuItem, Role, RoleBinding } from "@/lib/api-types";
import { navFor, operatorConsoleShown, landingFor, withOverviewLink } from "@/lib/nav";
import { sanitizeNext } from "@/lib/session";

const viewer = vi.hoisted(() => ({ current: null as Me | null }));

class Redirected extends Error {
  constructor(readonly to: string) {
    super(`redirect to ${to}`);
  }
}

vi.mock("next/navigation", () => ({
  redirect: (to: string) => {
    throw new Redirected(to);
  },
  usePathname: () => "/",
  useRouter: () => ({ push: () => undefined, refresh: () => undefined }),
}));

vi.mock("@/lib/server-api", () => ({
  getViewer: async () => viewer.current,
  // Every read fails: the page shows what it can without data, which is enough to see what it renders.
  load: async () => ({ error: new Error("not in this test") }),
}));

const { default: OverviewPage } = await import("@/app/(app)/page");

function bind(role: Role, path = "devleaps"): RoleBinding {
  return { role, path, node: path.split(".").pop()! };
}

function me(roles: RoleBinding[], extra: Partial<Me> = {}): Me {
  return {
    user_id: "u-1",
    email: "dev@example.com",
    name: "Dana Example",
    tenant: "devleaps",
    default_node: null,
    roles,
    ...extra,
  };
}

/** Open `/` (with `?view=` when given): the path it redirects to, or the page's HTML. */
async function open(who: Me, view?: string): Promise<{ redirect: string } | { html: string }> {
  viewer.current = who;
  try {
    const page = await OverviewPage({ searchParams: Promise.resolve(view ? { view } : {}) });
    return { html: renderToStaticMarkup(page as ReactElement) };
  } catch (err) {
    if (err instanceof Redirected) return { redirect: err.to };
    throw err;
  }
}

/** A module's admin page for a role the core has none for, as the API hands it over in `/v1/me`. */
const CLIENTS: ModuleMenuItem = {
  module: "clients",
  section: "admin",
  label: "Clients",
  href: "/clients",
  icon: "partner",
  read_only: false,
};
const partner = { menu: [CLIENTS] };

describe("the landing page on / (TEMPA-289)", () => {
  beforeEach(() => {
    viewer.current = null;
  });

  it("redirects a role the core has no admin page for to the module page it gets", async () => {
    expect(await open(me([bind("partner_admin")], partner))).toEqual({ redirect: "/clients" });
  });

  it("redirects an operator with no tenant role to the operator console", async () => {
    expect(await open(me([], { operator: true }))).toEqual({ redirect: "/operator" });
  });

  it("redirects a developer to My profile and an auditor of the whole tenant to the evidence report", async () => {
    expect(await open(me([bind("developer", "devleaps.team-data")]))).toEqual({ redirect: "/me" });
    expect(await open(me([bind("auditor")]))).toEqual({ redirect: "/evidence" });
  });

  it("shows the Overview to admins and to combinations of roles", async () => {
    for (const who of [
      me([bind("platform_owner")]),
      me([bind("team_lead", "devleaps.team-platform"), bind("standards_owner")]),
      me([bind("partner_admin"), bind("platform_owner")], partner),
      me([bind("platform_owner")], { operator: true }),
    ]) {
      const result = await open(who);
      expect(result, JSON.stringify(who.roles)).toHaveProperty("html");
    }
  });

  it("shows the Overview to every role through the navigation's Overview link", async () => {
    for (const who of [
      me([bind("developer", "devleaps.team-data")]),
      me([bind("auditor")]),
      me([bind("partner_admin")], partner),
      me([], { operator: true }),
      me([bind("platform_owner")]),
    ]) {
      const items = withOverviewLink(navFor(who.roles, operatorConsoleShown(who), who), landingFor(who));
      const href = items.find((i) => i.label === "Overview")!.href;
      const view = new URL(href, "https://tempa.example.com").searchParams.get("view") ?? undefined;
      const result = await open(who, view);
      expect(result, JSON.stringify(who.roles)).toHaveProperty("html");
      expect("html" in result && result.html).toContain("Overview");
    }
  });

  it("no longer tells a viewer with a module page, or an operator, there is nothing to administer", async () => {
    const partnerAdmin = await open(me([bind("partner_admin")], partner), "overview");
    expect("html" in partnerAdmin && partnerAdmin.html).not.toContain("Nothing to administer here");
    expect("html" in partnerAdmin && partnerAdmin.html).toContain("Open Clients");
    const operator = await open(me([], { operator: true }), "overview");
    expect("html" in operator && operator.html).not.toContain("Nothing to administer here");
    const developer = await open(me([bind("developer", "devleaps.team-data")]), "overview");
    expect("html" in developer && developer.html).toContain("Nothing to administer here");
  });

  it("leaves a deep link alone: a next target after sign-in is not /, so it never meets the landing", () => {
    for (const next of ["/people", "/devices?filter=stale", "/teams/team-platform", "/?view=overview"]) {
      expect(sanitizeNext(next)).toBe(next);
    }
  });
});
