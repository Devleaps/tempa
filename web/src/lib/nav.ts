/**
 * The sections of tempa-web and who sees them, from one registry (TEMPA-319): the core's items here and the
 * active modules' items from `GET /v1/me` (`menu`). A core item shows only when the viewer's roles allow it and
 * the installation has its feature (TEMPA-320); the API hands over only the module items the viewer may see.
 */
import type { ModuleMenuItem, RoleBinding } from "./api-types";
import { hasPermission, scopesFor, type Permission } from "./permissions";

/** The menu's icons; a module names one of these, anything else gets the generic module icon. */
export const NAV_ICONS = [
  "settings",
  "home",
  "tree",
  "people",
  "dashboard",
  "work",
  "audit",
  "fleet",
  "config",
  "library",
  "partner",
  "operator",
  "start",
  "devices",
  "apps",
  "decisions",
  "exceptions",
  "bell",
  "servers",
  "profile",
  "evidence",
  "privacy",
  "trails",
  "guardrails",
  "context",
  "setup",
  "module",
] as const;

export type NavIcon = (typeof NAV_ICONS)[number];

/** A heading in the side menu with its items under it, after the items without a group (Set up, Overview). */
export type NavGroup = "organisation" | "agents" | "insights" | "evidence" | "modules" | "admin" | "me";

/**
 * The groups in the order of the side menu, with their headings (gap audit 5.4, #620). A module's item goes in
 * the group its `section` names; Modules holds those whose section is none of these.
 */
export const NAV_GROUPS: readonly { id: NavGroup; label: string }[] = [
  { id: "organisation", label: "Organisation" },
  { id: "agents", label: "What agents get" },
  { id: "insights", label: "Insights" },
  { id: "evidence", label: "Evidence" },
  { id: "modules", label: "Modules" },
  { id: "admin", label: "Admin" },
  { id: "me", label: "Me" },
];

/** What the installation runs, from `GET /v1/me` (TEMPA-320, TEMPA-319); absent from an older tempa-api. */
export interface Installation {
  features?: readonly string[];
  menu?: readonly ModuleMenuItem[];
}

/**
 * Does the installation have this feature (TEMPA-320)? Features come from its modules (`Module.features`,
 * docs/modules.md). An older tempa-api reports none: everything shows, as before.
 */
export function hasFeature(installation: Installation, feature: string): boolean {
  return installation.features === undefined || installation.features.includes(feature);
}

/** The modules' items as menu items: in their section's group (Modules for any other), with a known icon. */
export function moduleNavItems(menu: readonly ModuleMenuItem[]): NavItem[] {
  const groups = new Set<string>(NAV_GROUPS.map((g) => g.id));
  const icons = new Set<string>(NAV_ICONS);
  return menu.map((item) => ({
    href: item.href,
    label: item.label,
    icon: icons.has(item.icon) ? (item.icon as NavIcon) : "module",
    needs: null,
    module: item.module,
    readOnly: item.read_only,
    group: groups.has(item.section) ? (item.section as NavGroup) : "modules",
  }));
}

export interface NavItem {
  href: string;
  label: string;
  icon: NavIcon;
  /** Shown when the viewer holds this permission on some node. Null: every admin. */
  needs: Permission | null;
  /** Shown to the installation's operators only (`operator` from /v1/me, TEMPA-057), whatever their roles. */
  operator?: true;
  /** Shown to everyone signed in, developers included; `needs` is then only what makes the viewer an admin. */
  everyone?: true;
  /** Shown only to holders of one of these on the tenant node itself (the whole tenant), not on a subtree. */
  tenantWide?: readonly Permission[];
  /**
   * In a group under its own heading (`NAV_GROUPS`): Organisation, What agents get, Insights, Evidence
   * (TEMPA-288) and Admin for those whose roles include the item; Me (TEMPA-277), the viewer's own things, for
   * everyone signed in.
   */
  group?: NavGroup;
  /** Me group only: left out for a viewer with this permission, who has the same page in the main menu. */
  hiddenWith?: Permission;
  /** How many things wait there (open exception requests, TEMPA-278); shown when above zero. */
  badge?: number;
  /** Shown only when the installation has this feature (TEMPA-320), which a module brings. */
  feature?: string;
  /** The module that added the item (TEMPA-319); the API already checked its licence, feature and roles. */
  module?: string;
  /** The module's licence ended: its pages only read (TEMPA-323). */
  readOnly?: boolean;
}

/** Holds the permission on the tenant node itself: the whole tenant, not a part of the tree. */
export function onTenant(roles: RoleBinding[], permission: Permission): boolean {
  return scopesFor(roles, permission).some((path) => !path.includes("."));
}

/** A platform owner of the whole tenant: its settings, limits and login policy. */
export function tenantOwner(roles: RoleBinding[]): boolean {
  return onTenant(roles, "tenant.settings");
}

/** May read the evidence report: platform owners and auditors of the whole tenant (TEMPA-288). */
export function evidenceReader(roles: RoleBinding[]): boolean {
  return onTenant(roles, "evidence.read");
}

/** May read the decision trails: auditors and platform owners of the whole tenant (#678). */
export function trailReader(roles: RoleBinding[]): boolean {
  return onTenant(roles, "decision_trail.read");
}

/** The decision trails, the agent's history per session and per pull request. */
export const DECISION_TRAILS_HREF = "/evidence/decision-trails";

/** The decision trail check on pull requests. */
export const TRAIL_CHECKS_HREF = "/evidence/trail-checks";

/** Its settings: the Git hosts whose pull requests are checked, for platform owners of the whole tenant. */
export const TRAIL_CHECK_SETTINGS_HREF = "/settings/trail-check";

/** The evidence report on AI use and governance (TEMPA-134). It was `/audit/evidence` (next.config.ts). */
export const EVIDENCE_HREF = "/evidence";

/** What the tenant's telemetry keeps per node (TEMPA-292), for the same readers as the report. */
export const PRIVACY_HREF = "/evidence/privacy";

/** The audit log (TEMPA-020). It was `/audit`. */
export const AUDIT_HREF = "/evidence/audit";

/** The tree of units, teams and repos; a node's page is `/teams/<id>`. They were `/tree` and `/nodes/<id>`. */
export const TEAMS_HREF = "/teams";

/** The devices running the CLI. It was `/fleet`. */
export const DEVICES_HREF = "/devices";

/** Adoption and decisions per team (the KPI dashboard). It was `/dashboard`. */
export const INSIGHTS_HREF = "/insights";

/** The work board; without work.read, the viewer's own work. It was `/work`. */
export const WORK_HREF = "/insights/work";

/** The starter library and the pack subscriptions (TEMPA-121), for now the Standards and skills item. */
export const LIBRARY_HREF = "/catalogue/library";

/** Drafts, approvals, versions, rollout and source: the Changes item keeps the `/config` URLs. */
export const CHANGES_HREF = "/config";

/** The first-run checklist (TEMPA-106) on a page of its own, first in the menu while it is open. */
export const SETUP_HREF = "/setup";

/** May manage the tenant's e-mail domains. */
export function domainOwner(roles: RoleBinding[]): boolean {
  return onTenant(roles, "domain.manage");
}

/** The Settings section: limits, sign-in and domains (the viewer's connected apps are everyone's). */
export const SETTINGS_HREF = "/settings";

/** The install guide per harness: every signed-in person's first stop, and where admins send their people. */
export const GET_STARTED_HREF = "/get-started";

/** The viewer's own effective profile per repo, with the why (TEMPA-258). */
export const MY_PROFILE_HREF = "/me";

/** The viewer's own devices (TEMPA-277). */
export const MY_DEVICES_HREF = "/me/devices";

/** The viewer's own notification settings (TEMPA-279). */
export const MY_NOTIFICATIONS_HREF = "/me/notifications";

/** The viewer's own recent denies, with Ask for an exception (TEMPA-278). */
export const MY_DECISIONS_HREF = "/me/decisions";

/** The MCP clients connected as the viewer (TEMPA-099). Every member's are under Settings, for platform owners. */
export const MY_CONNECTIONS_HREF = "/me/connections";

/** The MCP servers the viewer signs in to themselves, such as the second brain (TEMPA-283). */
export const MY_SERVERS_HREF = "/me/servers";

/** The tenant's MCP endpoints and which nodes get which tools (gap audit step 8), for config.read. */
export const CONTEXT_HREF = "/context";

/** Every member's connected apps, for platform owners of the whole tenant. */
export const TENANT_CONNECTIONS_HREF = "/settings/connections";

/** What guards tool calls, per node, in one read (gap audit 5.4 step 7): for whoever reads the config. */
export const GUARDRAILS_HREF = "/guardrails";

/** The exception requests an approver may decide (TEMPA-278), a sub-page of Guardrails. It was `/exceptions`. */
export const EXCEPTIONS_HREF = "/guardrails/exceptions";

/** The asks report (#679), a sub-page of Guardrails: for whoever reads the decisions (`kpi.read`). */
export const ASKS_HREF = "/guardrails/asks";

/** The items with the open exception requests' count as the Guardrails item's badge. */
export function withExceptionBadge(items: NavItem[], open: number): NavItem[] {
  return items.map((item) => (item.href === GUARDRAILS_HREF ? { ...item, badge: open } : item));
}

/**
 * Every item but the Me group's, in the order of the side menu within each group (gap audit 5.4). Where the
 * audit's new page is not built yet, the item opens the page that has it today: Standards and skills the
 * library.
 */
export const NAV_ITEMS: readonly NavItem[] = [
  // Everyone has an overview: an admin's sections, or a developer's setup status with the next step.
  { href: "/", label: "Overview", icon: "home", needs: null, everyone: true },
  // Organisation: the tree with its teams and repos, who holds which role, and their devices.
  { href: TEAMS_HREF, label: "Teams and repos", icon: "tree", needs: "tree.read", group: "organisation" },
  { href: "/people", label: "People", icon: "people", needs: "member.read", group: "organisation" },
  { href: DEVICES_HREF, label: "Devices", icon: "fleet", needs: "device.read", group: "organisation" },
  // What agents get. The starter library (TEMPA-121) and the pack subscriptions: browsing needs no role, the
  // page config.read.
  {
    href: LIBRARY_HREF,
    label: "Standards and skills",
    icon: "library",
    needs: "config.read",
    group: "agents",
  },
  // The policies, fail mode, kill switches and kill list in force (read-only), for whoever reads the config;
  // the exception requests (TEMPA-278) are its sub-page, for approvers.
  {
    href: GUARDRAILS_HREF,
    label: "Guardrails",
    icon: "guardrails",
    needs: "config.read",
    group: "agents",
  },
  // The tenant's MCP endpoints and which teams get which tools (gap audit step 8); edits stay in Changes.
  { href: CONTEXT_HREF, label: "Context", icon: "context", needs: "config.read", group: "agents" },
  // Config's tabs: overview, drafts and approvals, versions, rollout and safety, source and publishing.
  { href: CHANGES_HREF, label: "Changes", icon: "config", needs: "config.read", group: "agents" },
  // Insights. With work.read the work board shows the viewer's part of the tree; without it, it is My work.
  {
    href: INSIGHTS_HREF,
    label: "Adoption and decisions",
    icon: "dashboard",
    needs: "kpi.read",
    group: "insights",
  },
  { href: WORK_HREF, label: "Work", icon: "work", needs: "work.read", group: "insights" },
  // Evidence (TEMPA-288): the audit log, and the Privacy page (TEMPA-292) for readers of the whole tenant's.
  // The evidence report itself is the evidence module's menu item (TEMPA-324).
  { href: AUDIT_HREF, label: "Audit log", icon: "audit", needs: "audit.read", group: "evidence" },
  // What the agents did, per session and per pull request: for its readers of the whole tenant's.
  {
    href: DECISION_TRAILS_HREF,
    label: "Decision trails",
    icon: "trails",
    needs: "decision_trail.read",
    tenantWide: ["decision_trail.read"],
    group: "evidence",
  },
  // Whether every commit of a pull request has one, for the same readers.
  {
    href: TRAIL_CHECKS_HREF,
    label: "Pull request checks",
    icon: "guardrails",
    needs: "decision_trail.read",
    tenantWide: ["decision_trail.read"],
    group: "evidence",
  },
  {
    href: PRIVACY_HREF,
    label: "Privacy",
    icon: "privacy",
    needs: "evidence.read",
    tenantWide: ["evidence.read"],
    group: "evidence",
  },
  // Admin. The account settings of the whole tenant: limits, sign-in and domains.
  {
    href: SETTINGS_HREF,
    label: "Settings",
    icon: "settings",
    needs: "tenant.settings",
    tenantWide: ["tenant.settings", "domain.manage"],
    group: "admin",
  },
  {
    href: "/operator",
    label: "Operator console",
    icon: "operator",
    needs: null,
    operator: true,
    group: "admin",
  },
];

/**
 * The Me group (TEMPA-277), below the sections for everyone signed in: what is the viewer's own, My profile
 * (TEMPA-258) first.
 */
export const ME_ITEMS: readonly NavItem[] = [
  { href: MY_PROFILE_HREF, label: "My profile", icon: "profile", needs: null, group: "me" },
  { href: MY_DEVICES_HREF, label: "My devices", icon: "devices", needs: null, group: "me" },
  // Your own denies, with Ask for an exception (TEMPA-278, part of TEMPA-259).
  { href: MY_DECISIONS_HREF, label: "My decisions", icon: "decisions", needs: null, group: "me" },
  { href: MY_NOTIFICATIONS_HREF, label: "Notifications", icon: "bell", needs: null, group: "me" },
  // Without work.read the work board shows only your own work.
  { href: WORK_HREF, label: "My work", icon: "work", needs: null, group: "me", hiddenWith: "work.read" },
  { href: GET_STARTED_HREF, label: "Get started", icon: "start", needs: null, group: "me" },
  { href: MY_CONNECTIONS_HREF, label: "Connected apps", icon: "apps", needs: null, group: "me" },
  // The viewer's own sign-ins, for everyone: Context, under What agents get, is the tenant's endpoints.
  { href: MY_SERVERS_HREF, label: "MCP servers", icon: "servers", needs: null, group: "me" },
];

/** Set up, first in the menu while the tenant's first-run checklist is open (gap audit 5.4). */
export const SETUP_ITEM: NavItem = {
  href: SETUP_HREF,
  label: "Set up",
  icon: "setup",
  needs: "tenant.settings",
};

/**
 * Is the first-run checklist open for this viewer: they may see it (the tenant's platform owners) and it is
 * neither complete nor hidden. Null (not loaded, or a failed read) is closed.
 */
export function setupOpen(
  roles: RoleBinding[],
  onboarding: { complete: boolean; dismissed: boolean } | null,
): boolean {
  return tenantOwner(roles) && onboarding !== null && !onboarding.complete && !onboarding.dismissed;
}

/** The items with Set up first while the checklist is open. */
export function withSetUp(items: NavItem[], open: boolean): NavItem[] {
  return open ? [SETUP_ITEM, ...items] : items;
}

/** True when the viewer has any admin permission at all (a developer-only viewer has none). */
export function isAdmin(roles: RoleBinding[]): boolean {
  return NAV_ITEMS.some((item) => item.needs !== null && hasPermission(roles, item.needs));
}

/** The modules' items the viewer gets: as the API handed them over, past the console's own path guard. */
export function moduleItemsFor(roles: RoleBinding[], installation: Installation = {}): NavItem[] {
  // The evidence report, for instance, is for readers of the whole tenant's only.
  return moduleNavItems(installation.menu ?? []).filter((item) => allowedPath(item.href, roles));
}

/**
 * The items for the viewer in the order the side menu shows them: the Overview, then each group of
 * `NAV_GROUPS` with the items the viewer's roles include, the Me group last. The operator console only for
 * operators, even without any tenant role. Everyone gets the overview and the Me group. A core item whose feature
 * the installation lacks is left out (TEMPA-320); the modules' items (TEMPA-319) join their groups as the API
 * handed them over.
 */
export function navFor(roles: RoleBinding[], operator = false, installation: Installation = {}): NavItem[] {
  const admin = isAdmin(roles);
  const sections = NAV_ITEMS.filter((item) => {
    if (item.feature && !hasFeature(installation, item.feature)) return false;
    if (item.operator) return operator;
    if (item.everyone) return true;
    if (!admin) return false;
    return item.needs === null || holds(roles, item);
  });
  const me = ME_ITEMS.filter((item) => !item.hiddenWith || !hasPermission(roles, item.hiddenWith));
  const all = [...sections, ...me, ...moduleItemsFor(roles, installation)];
  return [
    ...all.filter((item) => !item.group),
    ...NAV_GROUPS.flatMap((group) => all.filter((item) => item.group === group.id)),
  ];
}

/**
 * Whether the console shows in the navigation: for operators, and for one of the operators whose sign-in did
 * not prove MFA (`operator_refused`, TEMPA-173), so the console says why instead of disappearing.
 */
export function operatorConsoleShown(me: { operator?: boolean; operator_refused?: string | null }): boolean {
  return me.operator === true || Boolean(me.operator_refused);
}

/** What decides the viewer's landing page: the fields of /v1/me it reads. */
export interface LandingViewer extends Installation {
  roles: RoleBinding[];
  operator?: boolean;
  operator_refused?: string | null;
}

/**
 * The page `/` sends the viewer to (TEMPA-289); `/` itself is the Overview. The most powerful role on the
 * widest scope wins, so only a viewer with a single kind of role lands elsewhere: an operator with no tenant
 * role on the operator console, a developer on My profile, a role that administers nothing in the core on the
 * first module page it gets (a menu item), an auditor of the whole tenant on the evidence report, a team lead of
 * exactly one team on that team's hub (gap audit 5.4 step 6). Any other admin role in the tenant, two of these,
 * or a team lead of several teams keeps the Overview.
 */
export function landingFor(me: LandingViewer): string {
  // A developer role grants nothing to administer: it does not count against a landing page.
  const kinds = new Set(me.roles.map((b) => b.role).filter((role) => role !== "developer"));
  if (operatorConsoleShown(me)) return kinds.size === 0 ? "/operator" : "/";
  if (kinds.size === 0) return MY_PROFILE_HREF;
  if (kinds.size > 1) return "/";
  if (!isAdmin(me.roles)) return moduleItemsFor(me.roles, me)[0]?.href ?? "/";
  // The evidence report is the evidence module's (TEMPA-324): without it the auditor keeps the Overview.
  if (kinds.has("auditor"))
    return evidenceReader(me.roles) && hasFeature(me, "evidence_report") ? EVIDENCE_HREF : "/";
  if (kinds.has("team_lead")) return teamHub(me.roles) ?? "/";
  return "/";
}

/** The hub of the one team a team lead leads, or null when they lead several. */
function teamHub(roles: RoleBinding[]): string | null {
  const teams = new Set(roles.filter((b) => b.role === "team_lead").map((b) => b.node));
  if (teams.size !== 1) return null;
  const [team] = teams;
  return `${TEAMS_HREF}/${encodeURIComponent(team!)}`;
}

/** The Overview past the landing redirect, for a viewer whose `/` goes elsewhere (TEMPA-289). */
export const OVERVIEW_HREF = "/?view=overview";

/** Where `/` redirects the viewer, or null to show the Overview: always for `?view=overview`. */
export function rootRedirect(me: LandingViewer, view: string | string[] | undefined): string | null {
  if (view === "overview") return null;
  const landing = landingFor(me);
  return landing === "/" ? null : landing;
}

/** The items with the Overview linked past the redirect when the viewer lands elsewhere, so it stays reachable. */
export function withOverviewLink(items: NavItem[], landing: string): NavItem[] {
  if (landing === "/") return items;
  return items.map((item) => (item.href === "/" ? { ...item, href: OVERVIEW_HREF } : item));
}

/** The nav item that owns a path, for aria-current: the one with the longest matching href. */
export function activeHref(pathname: string, items: readonly NavItem[]): string | null {
  // An href may carry a query (the Overview past the redirect): the path decides.
  const owner = (href: string) => {
    const path = href.split("?")[0]!;
    return path === "/" ? pathname === "/" : isUnder(pathname, path);
  };
  const owners = items.filter((i) => owner(i.href)).map((i) => i.href);
  return owners.sort((a, b) => b.length - a.length)[0] ?? null;
}

/** Does the viewer hold what the item needs: on the tenant node for a tenant-wide item, else anywhere. */
function holds(roles: RoleBinding[], item: NavItem): boolean {
  if (item.tenantWide) return item.tenantWide.some((permission) => onTenant(roles, permission));
  return item.needs !== null && hasPermission(roles, item.needs);
}

function isUnder(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** Is this page one the viewer may open? Used to answer a deep link with a clear state, not a 403 later. */
export function allowedPath(pathname: string, roles: RoleBinding[], operator = false): boolean {
  if (isUnder(pathname, "/operator")) return operator;
  // A node's page, under Teams and repos: whoever may read a profile, as before the move from `/nodes/<id>`.
  if (pathname.startsWith(`${TEAMS_HREF}/`)) return hasPermission(roles, "profile.read");
  if (pathname === SETUP_HREF) return tenantOwner(roles);
  // The exception requests, under Guardrails: for approvers only, as before.
  if (isUnder(pathname, EXCEPTIONS_HREF)) return hasPermission(roles, "config.approve");
  // The asks report, under Guardrails: whoever reads the policy decisions (#679).
  if (isUnder(pathname, ASKS_HREF)) return hasPermission(roles, "kpi.read");
  // The evidence report, the evidence module's page (TEMPA-324): readers of the whole tenant's, as the API.
  if (pathname === EVIDENCE_HREF) return evidenceReader(roles);
  // Everyone may open the Me group's pages: their devices, their own work, Get started, their connected apps.
  if (activeHref(pathname, ME_ITEMS)) return true;
  // Every member's connected apps is for platform owners, but it used to be everyone's own list: the page sends
  // anyone else to their own connected apps, so old links and bookmarks keep working.
  if (pathname === TENANT_CONNECTIONS_HREF) return true;
  const href = activeHref(pathname, NAV_ITEMS);
  const item = NAV_ITEMS.find((i) => i.href === href);
  if (!item) return true;
  if (item.everyone) return true;
  return item.needs === null ? isAdmin(roles) : holds(roles, item);
}
