import { describe, expect, it } from "vitest";
import type { ModuleMenuItem, Role, RoleBinding, TreeNode } from "./api-types";
import { firstSettingsHref, settingsTabs } from "./config-pages";
import {
  DECISION_TRAILS_HREF,
  TRAIL_CHECKS_HREF,
  EVIDENCE_HREF,
  EXCEPTIONS_HREF,
  GUARDRAILS_HREF,
  MY_PROFILE_HREF,
  NAV_GROUPS,
  OVERVIEW_HREF,
  PRIVACY_HREF,
  SETUP_HREF,
  TEAMS_HREF,
  activeHref,
  allowedPath,
  evidenceReader,
  hasFeature,
  isAdmin,
  landingFor,
  moduleNavItems,
  navFor,
  operatorConsoleShown,
  rootRedirect,
  setupOpen,
  trailReader,
  withExceptionBadge,
  withOverviewLink,
  withSetUp,
  type NavGroup,
  type NavItem,
} from "./nav";
import {
  ROLE_PERMISSIONS,
  canOnPath,
  hasPermission,
  isWithin,
  nodesWith,
  rolesWith,
  scopesFor,
} from "./permissions";

function bind(role: Role, path: string): RoleBinding {
  return { role, path, node: path.split(".").pop()! };
}

/** The evidence module's menu item (TEMPA-324), as GET /v1/me hands it over: to platform owners and auditors. */
const REPORT_ITEM: ModuleMenuItem = {
  module: "evidence",
  section: "evidence",
  label: "Evidence report",
  href: "/evidence",
  icon: "evidence",
  read_only: false,
};

/**
 * A module's page for a role the core has no admin page for (the API hands it over to partner admins only): the
 * kind of item a viewer with only that role lands on.
 */
const CLIENTS_ITEM: ModuleMenuItem = {
  module: "clients",
  section: "admin",
  label: "Clients",
  href: "/clients",
  icon: "partner",
  read_only: false,
};

/** The menu on an installation with the evidence module and that module. */
function nav(roles: RoleBinding[], operator = false): NavItem[] {
  const reader = roles.some((b) => b.role === "platform_owner" || b.role === "auditor");
  const holder = roles.some((b) => b.role === "partner_admin");
  return navFor(roles, operator, {
    menu: [...(reader ? [REPORT_ITEM] : []), ...(holder ? [CLIENTS_ITEM] : [])],
  });
}

const hrefs = (roles: RoleBinding[], operator = false) => nav(roles, operator).map((i) => i.href);
const group = (roles: RoleBinding[], id: NavGroup | undefined) =>
  nav(roles)
    .filter((i) => i.group === id)
    .map((i) => i.href);

/** The core's Evidence group: the audit log and, for readers of the whole tenant's, the trails and Privacy. */
const CORE_EVIDENCE = [
  "/evidence/audit",
  "/evidence/decision-trails",
  "/evidence/trail-checks",
  "/evidence/privacy",
];

/** The Evidence group (TEMPA-288) of a reader of the whole tenant's report: the module's report comes last. */
const EVIDENCE = [...CORE_EVIDENCE, "/evidence"];

/**
 * The Me group (TEMPA-277). Own work is in it without work.read (with it, Work is under Insights); the MCP
 * servers are the viewer's own sign-ins, for everyone (Context, under What agents get, is the tenant's).
 */
function me({ work }: { work: boolean }): string[] {
  return [
    "/me",
    "/me/devices",
    "/me/decisions",
    "/me/notifications",
    ...(work ? ["/insights/work"] : []),
    "/get-started",
    "/me/connections",
    "/me/servers",
  ];
}

/** Everything What agents get holds, for a viewer who may approve config. */
const AGENTS = ["/catalogue/library", "/guardrails", "/context", "/config"];

const owner = [bind("platform_owner", "devleaps")];
const nodeAdmin = [bind("node_admin", "devleaps.opco-nl")];
const lead = [bind("team_lead", "devleaps.opco-nl.team-platform")];
const standards = [bind("standards_owner", "devleaps")];
const auditor = [bind("auditor", "devleaps")];
const nlAuditor = [bind("auditor", "devleaps.opco-nl")];
const dev = [bind("developer", "devleaps.opco-nl.team-data")];
const partnerAdmin = [bind("partner_admin", "devleaps")];

describe("the grouped navigation (gap audit 5.4, #620)", () => {
  it("has the groups in order, Me last, under their headings", () => {
    expect(NAV_GROUPS.map((g) => g.label)).toEqual([
      "Organisation",
      "What agents get",
      "Insights",
      "Evidence",
      "Modules",
      "Admin",
      "Me",
    ]);
  });

  it("gives a platform owner every group, the Overview first and Me last", () => {
    expect(nav(owner).map((i) => [i.href, i.label, i.group ?? "top"])).toEqual([
      ["/", "Overview", "top"],
      ["/teams", "Teams and repos", "organisation"],
      ["/people", "People", "organisation"],
      ["/devices", "Devices", "organisation"],
      ["/catalogue/library", "Standards and skills", "agents"],
      ["/guardrails", "Guardrails", "agents"],
      ["/context", "Context", "agents"],
      ["/config", "Changes", "agents"],
      ["/insights", "Adoption and decisions", "insights"],
      ["/insights/work", "Work", "insights"],
      ["/evidence/audit", "Audit log", "evidence"],
      ["/evidence/decision-trails", "Decision trails", "evidence"],
      ["/evidence/trail-checks", "Pull request checks", "evidence"],
      ["/evidence/privacy", "Privacy", "evidence"],
      ["/evidence", "Evidence report", "evidence"],
      ["/settings", "Settings", "admin"],
      ...me({ work: false }).map((href) => [href, expect.any(String), "me"]),
    ]);
    // My profile first in Me (TEMPA-258).
    expect(group(owner, "me")[0]).toBe(MY_PROFILE_HREF);
  });

  it("gives an auditor the evidence and the numbers but not the devices, their own work under Me", () => {
    expect(group(auditor, "organisation")).toEqual(["/teams", "/people"]);
    // Guardrails is read-only, so an auditor reads it too; its exception requests stay with approvers.
    expect(group(auditor, "agents")).toEqual(AGENTS);
    expect(group(auditor, "insights")).toEqual(["/insights"]);
    expect(group(auditor, "evidence")).toEqual(EVIDENCE);
    expect(group(auditor, "admin")).toEqual([]);
    expect(group(auditor, "me")).toEqual(me({ work: true }));
    expect(nav(auditor).find((i) => i.href === "/insights/work")?.label).toBe("My work");
  });

  it("gives a team lead the numbers, the work board and the devices but not the audit log", () => {
    expect(group(lead, "organisation")).toEqual(["/teams", "/people", "/devices"]);
    expect(group(lead, "agents")).toEqual(AGENTS);
    expect(group(lead, "insights")).toEqual(["/insights", "/insights/work"]);
    expect(group(lead, "evidence")).toEqual([]);
    expect(group(lead, "me")).toEqual(me({ work: false }));
    expect(nav(lead).find((i) => i.href === "/insights/work")?.label).toBe("Work");
  });

  it("gives a standards owner the teams and What agents get", () => {
    expect(hrefs(standards)).toEqual(["/", "/teams", ...AGENTS, ...me({ work: true })]);
  });

  it("gives a node admin everything an admin reads, and the audit log without the report", () => {
    expect(group(nodeAdmin, "organisation")).toEqual(["/teams", "/people", "/devices"]);
    expect(group(nodeAdmin, "agents")).toEqual(AGENTS);
    expect(group(nodeAdmin, "insights")).toEqual(["/insights", "/insights/work"]);
    expect(group(nodeAdmin, "evidence")).toEqual(["/evidence/audit"]);
  });

  it("gives a developer the overview and the Me group, and no admin item (TEMPA-277)", () => {
    expect(isAdmin(dev)).toBe(false);
    expect(nav(dev).map((i) => [i.href, i.label, i.group ?? "top"])).toEqual([
      ["/", "Overview", "top"],
      ["/me", "My profile", "me"],
      ["/me/devices", "My devices", "me"],
      ["/me/decisions", "My decisions", "me"],
      ["/me/notifications", "Notifications", "me"],
      ["/insights/work", "My work", "me"],
      ["/get-started", "Get started", "me"],
      ["/me/connections", "Connected apps", "me"],
      ["/me/servers", "MCP servers", "me"],
    ]);
    expect(hrefs([])).toEqual(["/", ...me({ work: true })]);
    for (const path of [
      "/",
      "/me",
      "/me/devices",
      "/me/servers",
      "/get-started",
      "/insights/work",
      "/insights/work/item",
      "/me/connections",
      "/settings/connections",
    ]) {
      expect(allowedPath(path, dev), path).toBe(true);
    }
    for (const path of ["/people", "/devices", "/insights", "/teams", "/evidence/audit", SETUP_HREF]) {
      expect(allowedPath(path, dev), path).toBe(false);
    }
    expect(activeHref("/get-started", nav(dev))).toBe("/get-started");
    expect(activeHref("/me", nav(dev))).toBe("/me");
    expect(activeHref("/insights/work/item", nav(dev))).toBe("/insights/work");
  });

  it("shows each page once: Work and Context in the groups, or under Me", () => {
    for (const roles of [owner, auditor, lead, standards, nodeAdmin, dev, []]) {
      const all = hrefs(roles);
      expect(new Set(all).size, JSON.stringify(roles)).toBe(all.length);
    }
  });

  it("puts every grouped item after the ungrouped ones, in the order of the groups", () => {
    for (const roles of [owner, auditor, lead, dev]) {
      const order = nav(roles, true).map((i) =>
        i.group ? NAV_GROUPS.findIndex((g) => g.id === i.group) + 1 : 0,
      );
      expect(order).toEqual([...order].sort((a, b) => a - b));
    }
  });

  it("unions roles held on different nodes", () => {
    expect(hrefs([bind("standards_owner", "devleaps"), bind("team_lead", "devleaps.opco-sr")])).toContain(
      "/devices",
    );
  });

  it("ignores roles it does not know", () => {
    expect(hrefs([{ role: "wizard" as Role, path: "devleaps", node: "devleaps" }])).toEqual([
      "/",
      ...me({ work: true }),
    ]);
  });

  it("marks the owning item, node pages under Teams and repos, the longest match first", () => {
    const items = nav(owner);
    expect(activeHref("/", items)).toBe("/");
    expect(activeHref("/evidence/audit", items)).toBe("/evidence/audit");
    expect(activeHref("/teams/team-platform", items)).toBe("/teams");
    expect(activeHref("/insights/work/item", items)).toBe("/insights/work");
    expect(activeHref("/insights", items)).toBe("/insights");
    expect(activeHref("/evidencex", items)).toBeNull();
    // A node page without Teams and repos in the menu marks nothing.
    expect(activeHref("/teams/team-data", nav(dev))).toBeNull();
    expect(activeHref("/settings/connections", items)).toBe("/settings");
    expect(activeHref("/me/connections", items)).toBe("/me/connections");
    expect(activeHref("/settings/limits", items)).toBe("/settings");
  });

  it("calls the config item Changes and keeps the drafts and rollout under it, for config.read only", () => {
    const items = nav(owner);
    expect(items.find((i) => i.href === "/config")?.label).toBe("Changes");
    for (const path of ["/config/drafts", "/config/drafts/d-1", "/config/versions", "/config/source"]) {
      expect(activeHref(path, items), path).toBe("/config");
      expect(allowedPath(path, auditor), path).toBe(true);
      expect(allowedPath(path, [bind("developer", "devleaps")]), path).toBe(false);
    }
    expect(hrefs([bind("developer", "devleaps")])).not.toContain("/config");
    expect(allowedPath("/config/rollout", [bind("team_lead", "devleaps.opco-nl")])).toBe(true);
  });

  it("shows Settings to platform owners of the whole tenant only, and connected apps to everyone", () => {
    const subtreeOwner = [bind("platform_owner", "devleaps.opco-nl")];
    expect(group(owner, "admin")).toEqual(["/settings"]);
    expect(hrefs(subtreeOwner)).not.toContain("/settings");
    expect(hrefs([bind("node_admin", "devleaps")])).not.toContain("/settings");
    expect(allowedPath("/settings/limits", owner)).toBe(true);
    expect(allowedPath("/settings/sign-in", subtreeOwner)).toBe(false);
    expect(allowedPath("/settings/limits", auditor)).toBe(false);
    expect(allowedPath("/settings/connections", [bind("developer", "devleaps")])).toBe(true);
    expect(allowedPath("/settings/connections", [])).toBe(true);
    expect(allowedPath("/settings/audit-forwarding", owner)).toBe(true);
    expect(allowedPath("/settings/audit-forwarding", subtreeOwner)).toBe(false);
    expect(allowedPath("/settings/trail-check", subtreeOwner)).toBe(false);
  });

  it("gives domain management to the same people as the tenant settings", () => {
    // The Settings item shows for either; today both belong to platform owners only.
    for (const role of Object.keys(ROLE_PERMISSIONS) as Role[]) {
      expect(ROLE_PERMISSIONS[role].has("domain.manage"), role).toBe(
        ROLE_PERMISSIONS[role].has("tenant.settings"),
      );
    }
  });

  it("puts the operator console under Admin, for operators only, with or without tenant roles", () => {
    expect(hrefs(owner)).not.toContain("/operator");
    expect(
      nav(owner, true)
        .filter((i) => i.group === "admin")
        .map((i) => i.href),
    ).toEqual(["/settings", "/operator"]);
    expect(hrefs([], true)).toEqual(["/", "/operator", ...me({ work: true })]);
    expect(isAdmin([])).toBe(false);
    expect(activeHref("/operator/tenants/acme", nav([], true))).toBe("/operator");
    expect(allowedPath("/operator", owner)).toBe(false);
    expect(allowedPath("/operator/health", [], true)).toBe(true);
  });

  it("puts a module's item in its section, for whom the API hands it to", () => {
    expect(hrefs(partnerAdmin)).toEqual(["/", "/clients", ...me({ work: true })]);
    expect(nav(partnerAdmin).find((i) => i.href === "/clients")?.group).toBe("admin");
    expect(hrefs(owner)).not.toContain("/clients");
    expect(isAdmin(partnerAdmin)).toBe(false);
    // The module's pages check the viewer themselves: the console's guard does not know them.
    expect(allowedPath("/clients/acme", partnerAdmin)).toBe(true);
  });

  it("answers deep links by role", () => {
    expect(allowedPath("/evidence/audit", lead)).toBe(false);
    expect(allowedPath("/insights", lead)).toBe(true);
    expect(allowedPath("/teams", lead)).toBe(true);
    expect(allowedPath("/teams/team-platform", lead)).toBe(true);
    expect(allowedPath("/guardrails/exceptions", lead)).toBe(true);
    expect(allowedPath("/guardrails/exceptions", auditor)).toBe(false);
    expect(allowedPath("/guardrails/exceptions", standards)).toBe(true);
  });

  it("opens Guardrails for whoever reads the config, and refuses a developer (gap audit 5.4 step 7)", () => {
    for (const roles of [owner, nodeAdmin, lead, standards, auditor, nlAuditor]) {
      expect(allowedPath(GUARDRAILS_HREF, roles)).toBe(true);
    }
    expect(allowedPath(GUARDRAILS_HREF, dev)).toBe(false);
    expect(allowedPath(EXCEPTIONS_HREF, dev)).toBe(false);
    expect(hrefs(dev)).not.toContain(GUARDRAILS_HREF);
    // The sub-page belongs to the Guardrails item.
    expect(activeHref(EXCEPTIONS_HREF, nav(owner))).toBe(GUARDRAILS_HREF);
    expect(allowedPath("/catalogue/library", auditor)).toBe(true);
    expect(allowedPath("/devices", auditor)).toBe(false);
    expect(allowedPath("/", dev)).toBe(true);
  });

  it("badges Guardrails with the open exception requests (TEMPA-278)", () => {
    const items = withExceptionBadge(nav(owner), 3);
    expect(items.find((i) => i.href === GUARDRAILS_HREF)).toMatchObject({ label: "Guardrails", badge: 3 });
    expect(items.find((i) => i.href === EXCEPTIONS_HREF)).toBeUndefined();
  });
});

describe("nobody sees more than before the move (gap audit 5.4)", () => {
  /** Old URL to new, as next.config.ts redirects them. */
  const MOVED: Record<string, string> = {
    "/tree": "/teams",
    "/fleet": "/devices",
    "/dashboard": "/insights",
    "/work": "/insights/work",
    "/audit/evidence": "/evidence",
    "/audit/privacy": "/evidence/privacy",
    "/audit": "/evidence/audit",
    "/exceptions": "/guardrails/exceptions",
    "/library": "/catalogue/library",
  };
  const OLD_ME = [
    "/me",
    "/me/devices",
    "/me/decisions",
    "/me/notifications",
    "/get-started",
    "/me/connections",
  ];
  const OLD_ME_SERVERS = [...OLD_ME, "/me/servers"];
  const OLD_ME_WITH_WORK = [...OLD_ME_SERVERS, "/work"];
  const ADMIN = [
    "/",
    "/tree",
    "/people",
    "/dashboard",
    "/work",
    "/fleet",
    "/config",
    "/exceptions",
    "/library",
  ];
  const OLD_EVIDENCE = ["/audit/evidence", "/audit/privacy", "/audit"];

  /** Each viewer with the menu they had before this change, from the earlier tests of this file. */
  const BEFORE: [string, RoleBinding[], boolean, string[]][] = [
    ["platform owner", owner, false, [...ADMIN, "/settings", ...OLD_EVIDENCE, ...OLD_ME_SERVERS]],
    [
      "platform owner and operator",
      owner,
      true,
      [...ADMIN, "/settings", "/operator", ...OLD_EVIDENCE, ...OLD_ME_SERVERS],
    ],
    [
      "auditor",
      auditor,
      false,
      ["/", "/tree", "/people", "/dashboard", "/config", "/library", ...OLD_EVIDENCE, ...OLD_ME_WITH_WORK],
    ],
    [
      "auditor of a part of the tree",
      nlAuditor,
      false,
      ["/", "/tree", "/people", "/dashboard", "/config", "/library", "/audit", ...OLD_ME_WITH_WORK],
    ],
    ["team lead", lead, false, [...ADMIN, ...OLD_ME_SERVERS]],
    ["node admin", nodeAdmin, false, [...ADMIN, "/audit", ...OLD_ME_SERVERS]],
    [
      "standards owner",
      standards,
      false,
      ["/", "/tree", "/config", "/exceptions", "/library", ...OLD_ME_WITH_WORK],
    ],
    ["developer", dev, false, ["/", ...OLD_ME_WITH_WORK]],
    ["operator only", [], true, ["/", "/operator", ...OLD_ME_WITH_WORK]],
    // The module's page that role gets is the API's to hand over (CLIENTS_ITEM).
    ["partner admin", partnerAdmin, false, ["/", "/clients", ...OLD_ME_WITH_WORK]],
  ];

  /**
   * The menu item that opened the exception requests opens the Guardrails page now (step 7), with the requests
   * as its sub-page for approvers; that page is read-only, so whoever reads the config gets it: the auditors
   * are its one addition.
   */
  const MENU: Record<string, string> = { ...MOVED, "/exceptions": GUARDRAILS_HREF };
  const ADDED: Record<string, string[]> = {
    auditor: [GUARDRAILS_HREF],
    "auditor of a part of the tree": [GUARDRAILS_HREF],
  };

  it.each(BEFORE)("gives a %s the same pages, at their new URLs", (who, roles, operator, before) => {
    const moved = new Set([...before.map((href) => MENU[href] ?? href), ...(ADDED[who] ?? [])]);
    // New since: the Context page (gap audit step 8), for config.read, and the decision trails, for their
    // readers of the whole tenant. Everything else is as before.
    if (hasPermission(roles, "config.read")) moved.add("/context");
    if (trailReader(roles)) moved.add(DECISION_TRAILS_HREF).add(TRAIL_CHECKS_HREF);
    expect(new Set(hrefs(roles, operator))).toEqual(moved);
  });
});

describe("Set up while the first-run checklist is open (gap audit 5.4)", () => {
  const open = { complete: false, dismissed: false };

  it("is open for the tenant's platform owners until the checklist is complete or hidden", () => {
    expect(setupOpen(owner, open)).toBe(true);
    expect(setupOpen(owner, { complete: true, dismissed: false })).toBe(false);
    expect(setupOpen(owner, { complete: false, dismissed: true })).toBe(false);
    // Not loaded, or a failed read: closed.
    expect(setupOpen(owner, null)).toBe(false);
  });

  it("is never open for anyone else, whatever the checklist says", () => {
    for (const roles of [[bind("platform_owner", "devleaps.opco-nl")], nodeAdmin, auditor, lead, dev, []]) {
      expect(setupOpen(roles, open)).toBe(false);
    }
  });

  it("comes first in the menu while open, before the Overview, and not at all once closed", () => {
    const items = withSetUp(nav(owner), setupOpen(owner, open));
    expect(items.slice(0, 2).map((i) => [i.href, i.label])).toEqual([
      [SETUP_HREF, "Set up"],
      ["/", "Overview"],
    ]);
    expect(items[0]!.group).toBeUndefined();
    expect(activeHref(SETUP_HREF, items)).toBe(SETUP_HREF);
    expect(withSetUp(nav(owner), false).map((i) => i.href)).not.toContain(SETUP_HREF);
  });

  it("opens only for the tenant's platform owners", () => {
    expect(allowedPath(SETUP_HREF, owner)).toBe(true);
    expect(allowedPath(SETUP_HREF, [bind("platform_owner", "devleaps.opco-nl")])).toBe(false);
    expect(allowedPath(SETUP_HREF, auditor)).toBe(false);
  });
});

describe("the Evidence group (TEMPA-288)", () => {
  const tenantAdmin = [bind("node_admin", "devleaps")];

  it("gives the report, the audit log and the Privacy page to readers of the whole tenant's report", () => {
    expect(
      nav(auditor)
        .filter((i) => i.group === "evidence")
        .map((i) => [i.href, i.label]),
    ).toEqual([
      ["/evidence/audit", "Audit log"],
      ["/evidence/decision-trails", "Decision trails"],
      ["/evidence/trail-checks", "Pull request checks"],
      ["/evidence/privacy", "Privacy"],
      ["/evidence", "Evidence report"],
    ]);
    expect(allowedPath(PRIVACY_HREF, auditor)).toBe(true);
    expect(group(owner, "evidence")).toEqual(EVIDENCE);
    expect(evidenceReader(auditor)).toBe(true);
    expect(allowedPath(EVIDENCE_HREF, auditor)).toBe(true);
    expect(rolesWith("evidence.read")).toBe("platform owners and auditors");
  });

  it("keeps the report from an auditor of a part of the tree and from node admins, as the API does", () => {
    for (const roles of [nlAuditor, tenantAdmin]) {
      expect(group(roles, "evidence")).toEqual(["/evidence/audit"]);
      expect(evidenceReader(roles)).toBe(false);
      expect(allowedPath(EVIDENCE_HREF, roles)).toBe(false);
      expect(allowedPath(PRIVACY_HREF, roles)).toBe(false);
      expect(allowedPath("/evidence/audit", roles)).toBe(true);
    }
  });

  it("shows the decision trails to auditors and platform owners of the whole tenant only", () => {
    for (const roles of [owner, auditor]) {
      expect(group(roles, "evidence")).toContain(DECISION_TRAILS_HREF);
      expect(allowedPath(`${DECISION_TRAILS_HREF}/session`, roles)).toBe(true);
      expect(activeHref(`${DECISION_TRAILS_HREF}/session`, nav(roles))).toBe(DECISION_TRAILS_HREF);
    }
    for (const roles of [nodeAdmin, nlAuditor, lead, standards, dev]) {
      expect(hrefs(roles)).not.toContain(DECISION_TRAILS_HREF);
      expect(allowedPath(DECISION_TRAILS_HREF, roles)).toBe(false);
      expect(hrefs(roles)).not.toContain(TRAIL_CHECKS_HREF);
      expect(allowedPath(TRAIL_CHECKS_HREF, roles)).toBe(false);
      // The page a status links to: tempa-api decides per pull request.
      expect(allowedPath("/checks/abc", roles)).toBe(true);
    }
  });

  it("has no report without the evidence module, and lands its auditor on the Overview (TEMPA-324)", () => {
    expect(navFor(auditor, false, { menu: [] }).map((i) => i.href)).not.toContain(EVIDENCE_HREF);
    expect(navFor(auditor, false, { menu: [] }).filter((i) => i.group === "evidence").length).toBe(
      CORE_EVIDENCE.length,
    );
    expect(landingFor({ roles: auditor, features: [] })).toBe("/");
    expect(landingFor({ roles: auditor, features: ["evidence_report"] })).toBe(EVIDENCE_HREF);
  });

  it("keeps the module's report item from a reader of a part of the tree", () => {
    expect(navFor(nlAuditor, false, { menu: [REPORT_ITEM] }).map((i) => i.href)).not.toContain(EVIDENCE_HREF);
  });

  it("shows no Evidence group to a team lead or a developer", () => {
    for (const roles of [lead, dev]) {
      expect(group(roles, "evidence")).toEqual([]);
      expect(allowedPath(EVIDENCE_HREF, roles)).toBe(false);
      expect(allowedPath(PRIVACY_HREF, roles)).toBe(false);
    }
  });

  it("marks the report as the current page on the report, and the audit log on the log", () => {
    const items = nav(auditor);
    expect(activeHref(EVIDENCE_HREF, items)).toBe(EVIDENCE_HREF);
    expect(activeHref("/evidence/audit", items)).toBe("/evidence/audit");
    expect(activeHref("/evidence/audit", nav(nlAuditor))).toBe("/evidence/audit");
    expect(activeHref(EVIDENCE_HREF, nav(nlAuditor))).toBeNull();
    expect(activeHref(PRIVACY_HREF, items)).toBe(PRIVACY_HREF);
  });
});

describe("the operator console in the navigation (TEMPA-173)", () => {
  it("shows for operators, and for an operator whose sign-in lacks MFA so they see why", () => {
    expect(operatorConsoleShown({ operator: true })).toBe(true);
    expect(operatorConsoleShown({ operator: false, operator_refused: "needs MFA" })).toBe(true);
    expect(operatorConsoleShown({ operator: false, operator_refused: null })).toBe(false);
    expect(operatorConsoleShown({})).toBe(false);
  });
});

describe("scopes", () => {
  const roles = [
    bind("team_lead", "devleaps.opco-nl.team-platform"),
    bind("node_admin", "devleaps.opco-nl"),
    bind("auditor", "devleaps.opco-sr"),
  ];

  it("keeps only the top-most scope per permission", () => {
    expect(scopesFor(roles, "kpi.read")).toEqual(["devleaps.opco-nl", "devleaps.opco-sr"]);
    expect(scopesFor(roles, "audit.read")).toEqual(["devleaps.opco-nl", "devleaps.opco-sr"]);
    expect(scopesFor(roles, "device.revoke")).toEqual(["devleaps.opco-nl"]);
    expect(scopesFor(roles, "config.rollback")).toEqual([]);
  });

  it("matches whole path segments only", () => {
    expect(isWithin("devleaps.opco-nl.team-a", "devleaps.opco-nl")).toBe(true);
    expect(isWithin("devleaps.opco-nlx", "devleaps.opco-nl")).toBe(false);
    expect(canOnPath(roles, "device.read", "devleaps.opco-sr")).toBe(false);
    expect(hasPermission(roles, "config.rollback")).toBe(false);
  });

  it("filters pickers to the permission's scope", () => {
    const node = (path: string): TreeNode => ({
      id: path.split(".").pop()!,
      kind: "team",
      name: path,
      parent: null,
      path,
      repos: [],
    });
    const nodes = ["devleaps", "devleaps.opco-nl", "devleaps.opco-nl.team-platform", "devleaps.opco-sr"].map(
      node,
    );
    expect(
      nodesWith(nodes, [bind("team_lead", "devleaps.opco-nl.team-platform")], "kpi.read").map((n) => n.id),
    ).toEqual(["team-platform"]);
  });

  it("names the roles behind a permission", () => {
    expect(rolesWith("audit.read")).toBe("platform owners, node admins and auditors");
  });
});

describe("the landing page per role (TEMPA-289)", () => {
  type Viewer = Parameters<typeof landingFor>[0];
  const viewer = (roles: RoleBinding[], extra: Partial<Viewer> = {}): Viewer => ({ roles, ...extra });
  const clients = { menu: [CLIENTS_ITEM] };

  const owner = bind("platform_owner", "devleaps");
  const nodeAdmin = bind("node_admin", "devleaps.opco-nl");
  const lead = bind("team_lead", "devleaps.opco-nl.team-platform");
  const standards = bind("standards_owner", "devleaps");
  const auditor = bind("auditor", "devleaps");
  const nlAuditor = bind("auditor", "devleaps.opco-nl");
  const dev = bind("developer", "devleaps.opco-nl.team-data");
  const partnerAdmin = bind("partner_admin", "devleaps");

  it("keeps platform owners, node admins and standards owners on the Overview", () => {
    for (const role of [owner, nodeAdmin, standards]) {
      expect(landingFor(viewer([role])), role.role).toBe("/");
      expect(landingFor(viewer([role, dev])), role.role).toBe("/");
    }
  });

  it("sends a team lead of exactly one team to that team's hub (gap audit 5.4 step 6)", () => {
    expect(landingFor(viewer([lead]))).toBe("/teams/team-platform");
    // A developer role elsewhere grants nothing to administer: still one team.
    expect(landingFor(viewer([lead, dev]))).toBe("/teams/team-platform");
    // The same team twice (a config group and a manual grant) is still one team.
    expect(landingFor(viewer([lead, { ...lead }]))).toBe("/teams/team-platform");
    const odd = bind("team_lead", "devleaps.opco-nl.team a&b");
    expect(landingFor(viewer([odd]))).toBe("/teams/team%20a%26b");
  });

  it("keeps a team lead of several teams, or with a wider role, on the Overview", () => {
    const dataLead = bind("team_lead", "devleaps.opco-nl.team-data");
    expect(landingFor(viewer([lead, dataLead]))).toBe("/");
    expect(landingFor(viewer([lead, nodeAdmin]))).toBe("/");
    expect(landingFor(viewer([lead, owner]))).toBe("/");
    expect(landingFor(viewer([lead], { operator: true }))).toBe("/");
    expect(landingFor(viewer([lead, partnerAdmin], clients))).toBe("/");
  });

  it("shows a team lead's hub under Teams and repos, and never sends it back to /", () => {
    const me = viewer([lead]);
    expect(rootRedirect(me, undefined)).toBe("/teams/team-platform");
    expect(rootRedirect(me, "overview")).toBeNull();
    expect(allowedPath("/teams/team-platform", me.roles)).toBe(true);
    expect(activeHref("/teams/team-platform", nav(me.roles))).toBe(TEAMS_HREF);
  });

  it("sends a developer with no admin role to My profile", () => {
    expect(landingFor(viewer([dev]))).toBe(MY_PROFILE_HREF);
    // Signed in without any role binding: the same, their own things.
    expect(landingFor(viewer([]))).toBe(MY_PROFILE_HREF);
  });

  it("sends an auditor of the whole tenant with no other admin role to the evidence report", () => {
    // The report moved from /audit/evidence (gap audit 5.4): the landing follows it, with no redirect between.
    expect(landingFor(viewer([auditor]))).toBe("/evidence");
    expect(landingFor(viewer([auditor, dev]))).toBe(EVIDENCE_HREF);
    expect(landingFor(viewer([auditor, nlAuditor]))).toBe(EVIDENCE_HREF);
  });

  it("keeps an auditor of a part of the tree, who may not read the report, on the Overview", () => {
    expect(landingFor(viewer([nlAuditor]))).toBe("/");
  });

  it("sends a role the core has no admin page for to the first module page it gets", () => {
    expect(landingFor(viewer([partnerAdmin], clients))).toBe("/clients");
    expect(landingFor(viewer([partnerAdmin, dev], clients))).toBe("/clients");
  });

  it("keeps such a role on the Overview when no module gives it a page", () => {
    expect(landingFor(viewer([partnerAdmin]))).toBe("/");
    expect(landingFor(viewer([partnerAdmin], { menu: [] }))).toBe("/");
  });

  it("sends an operator with no tenant role to the operator console, also one refused for MFA", () => {
    expect(landingFor(viewer([], { operator: true }))).toBe("/operator");
    expect(landingFor(viewer([dev], { operator: true }))).toBe("/operator");
    expect(landingFor(viewer([], { operator_refused: "needs MFA" }))).toBe("/operator");
  });

  it("keeps the Overview for combinations: the most powerful role on the widest scope wins", () => {
    expect(landingFor(viewer([lead, standards]))).toBe("/");
    expect(landingFor(viewer([partnerAdmin, owner], clients))).toBe("/");
    expect(landingFor(viewer([owner], { operator: true }))).toBe("/");
    expect(landingFor(viewer([auditor, lead]))).toBe("/");
    expect(landingFor(viewer([auditor, standards]))).toBe("/");
    // Two landing pages of their own: the Overview links both.
    expect(landingFor(viewer([auditor, partnerAdmin], clients))).toBe("/");
    expect(landingFor(viewer([auditor], { operator: true }))).toBe("/");
    expect(landingFor(viewer([partnerAdmin], { ...clients, operator: true }))).toBe("/");
  });

  const everyone: [string, Viewer][] = [
    ["platform owner", viewer([owner])],
    ["node admin", viewer([nodeAdmin])],
    ["team lead", viewer([lead])],
    ["standards owner", viewer([standards])],
    ["auditor", viewer([auditor])],
    ["auditor of a part", viewer([nlAuditor])],
    ["developer", viewer([dev])],
    ["viewer without roles", viewer([])],
    ["partner admin", viewer([partnerAdmin], clients)],
    ["operator", viewer([], { operator: true })],
    ["operator refused for MFA", viewer([dev], { operator_refused: "needs MFA" })],
    ["team lead and standards owner", viewer([lead, standards])],
    ["partner admin and platform owner", viewer([partnerAdmin, owner], clients)],
    ["operator and platform owner", viewer([owner], { operator: true })],
  ];

  const navOf = (me: Viewer) => withOverviewLink(nav(me.roles, operatorConsoleShown(me)), landingFor(me));

  it.each(everyone)("lands a %s on a page they may open, which redirects no further", (_, me) => {
    const target = landingFor(me);
    if (target === "/") {
      expect(rootRedirect(me, undefined)).toBeNull();
      return;
    }
    expect(rootRedirect(me, undefined)).toBe(target);
    // Only / redirects: a landing page elsewhere is never / again, so there is no loop.
    expect(new URL(target, "https://tempa.example.com").pathname).not.toBe("/");
    expect(allowedPath(target, me.roles, operatorConsoleShown(me))).toBe(true);
    // The landing page is in the viewer's navigation, so they see where they are: a team's hub under Teams.
    const owner = target.startsWith(`${TEAMS_HREF}/`) ? TEAMS_HREF : target;
    expect(activeHref(target, navOf(me))).toBe(owner);
  });

  it.each(everyone)("keeps the Overview reachable from the navigation for a %s", (_, me) => {
    const overview = navOf(me).find((i) => i.label === "Overview");
    expect(overview).toBeDefined();
    const url = new URL(overview!.href, "https://tempa.example.com");
    expect(url.pathname).toBe("/");
    expect(rootRedirect(me, url.searchParams.get("view") ?? undefined)).toBeNull();
    expect(activeHref("/", navOf(me))).toBe(overview!.href);
  });

  it("links the Overview plainly for whoever lands on it, and past the redirect for the others", () => {
    expect(navOf(viewer([owner])).find((i) => i.label === "Overview")?.href).toBe("/");
    expect(navOf(viewer([dev])).find((i) => i.label === "Overview")?.href).toBe(OVERVIEW_HREF);
    expect(rootRedirect(viewer([dev]), "overview")).toBeNull();
    expect(rootRedirect(viewer([dev]), "anything")).toBe(MY_PROFILE_HREF);
  });
});

describe("one menu registry for the core and the modules (TEMPA-319)", () => {
  const reports: ModuleMenuItem = {
    module: "reports",
    section: "evidence",
    label: "Reports",
    href: "/reports",
    icon: "evidence",
    read_only: false,
  };

  it("puts a module's item in the group its section names", () => {
    const items = navFor(owner, false, { menu: [reports] });
    expect(items.filter((i) => i.group === "evidence").map((i) => i.href)).toEqual([
      ...CORE_EVIDENCE,
      "/reports",
    ]);
    expect(items.find((i) => i.href === "/reports")?.module).toBe("reports");
  });

  it("puts an item of another section under Modules, with the module icon for an unknown icon", () => {
    const item = { ...reports, section: "governance", icon: "shield-check" };
    expect(moduleNavItems([item])[0]).toMatchObject({ group: "modules", icon: "module" });
  });

  it("shows exactly the items the API handed over, also to a developer", () => {
    expect(navFor(dev, false, { menu: [] }).some((i) => i.module)).toBe(false);
    expect(navFor(dev, false, { menu: [reports] }).map((i) => i.href)).toContain("/reports");
  });

  it("marks a read-only module's item", () => {
    const items = navFor(owner, false, { menu: [{ ...reports, read_only: true }] });
    expect(items.find((i) => i.href === "/reports")?.readOnly).toBe(true);
  });
});

describe("absent features hide the core's pages (TEMPA-320)", () => {
  it("knows every feature when an older API reports none", () => {
    expect(hasFeature({}, "partners")).toBe(true);
    expect(hasFeature({ features: [] }, "partners")).toBe(false);
  });

  it("opens the core's limits and retention without a module's Settings pages", () => {
    expect(settingsTabs()[0]).toEqual({ href: "/settings/limits", label: "Limits and retention" });
    expect(firstSettingsHref()).toBe("/settings/limits");
    expect(allowedPath("/settings/limits", [bind("platform_owner", "devleaps")])).toBe(true);
  });

  it("opens a module's Settings page first, in place of the core's limits and retention", () => {
    const links = [{ href: "/settings/account", label: "Account" }];
    expect(firstSettingsHref(links)).toBe("/settings/account");
    expect(settingsTabs(links).map((t) => t.href)).toEqual([
      "/settings/account",
      "/settings/sign-in",
      "/settings/connections",
      "/settings/audit-forwarding",
      "/settings/trail-check",
    ]);
  });
});
