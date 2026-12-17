/**
 * Roles and permissions, mirrored from tempa-api (`tempa_api/auth/principal.py`, docs/auth.md). The API is
 * the authority and checks every call; this copy only decides what the UI offers, so a viewer is not shown
 * a section that would answer 403.
 */
import type { Role, RoleBinding, TreeNode } from "./api-types";

export type Permission =
  | "tree.read"
  | "profile.read"
  | "audit.read"
  | "kpi.read"
  | "device.read"
  | "device.revoke"
  | "config.read"
  | "config.rollback"
  | "config.edit"
  | "config.edit_content"
  | "config.publish"
  | "config.tokens"
  | "config.approve"
  | "kill_list.write"
  | "config.kill_switch"
  | "work.read"
  | "tenant.settings"
  | "member.read"
  | "member.write"
  | "tenant.export"
  | "evidence.read"
  | "decision_trail.read"
  | "domain.manage"
  | "tenant.secrets"
  | "partner.manage";

const ALL: Permission[] = [
  "partner.manage",
  "tree.read",
  "profile.read",
  "audit.read",
  "kpi.read",
  "device.read",
  "device.revoke",
  "config.read",
  "config.rollback",
  "config.edit",
  "config.edit_content",
  "config.publish",
  "config.tokens",
  "config.approve",
  "kill_list.write",
  "config.kill_switch",
  "work.read",
  "tenant.settings",
  "member.read",
  "member.write",
  "tenant.export",
  "evidence.read",
  "decision_trail.read",
  "domain.manage",
  "tenant.secrets",
];

export const ROLE_PERMISSIONS: Record<Role, ReadonlySet<Permission>> = {
  platform_owner: new Set(ALL),
  node_admin: new Set([
    "tree.read",
    "profile.read",
    "audit.read",
    "kpi.read",
    "device.read",
    "device.revoke",
    "config.read",
    "config.approve",
    "config.kill_switch",
    "work.read",
    "member.read",
    "member.write",
  ]),
  team_lead: new Set([
    "tree.read",
    "profile.read",
    "kpi.read",
    "device.read",
    "config.read",
    "config.approve",
    "work.read",
    "member.read",
  ]),
  standards_owner: new Set([
    "tree.read",
    "profile.read",
    "config.read",
    "config.edit_content",
    "config.approve",
  ]),
  // evidence.read and decision_trail.read: the evidence report and the decision trails, on the tenant node only
  // (TEMPA-288, #678).
  auditor: new Set([
    "tree.read",
    "profile.read",
    "audit.read",
    "kpi.read",
    "config.read",
    "member.read",
    "evidence.read",
    "decision_trail.read",
  ]),
  developer: new Set(),
  // A partner tenant's client management (TEMPA-168).
  partner_admin: new Set(["partner.manage"]),
};

export const ROLE_LABELS: Record<Role, string> = {
  platform_owner: "Platform owner",
  node_admin: "Node admin",
  team_lead: "Team lead",
  standards_owner: "Standards owner",
  auditor: "Auditor",
  developer: "Developer",
  partner_admin: "Partner admin",
};

/** "team leads, auditors, node admins and platform owners": who has a permission, for explanations. */
export function rolesWith(permission: Permission): string {
  const names = (Object.keys(ROLE_PERMISSIONS) as Role[])
    .filter((r) => ROLE_PERMISSIONS[r].has(permission))
    .map((r) => `${ROLE_LABELS[r].toLowerCase()}s`);
  if (names.length <= 1) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

function grants(role: string, permission: Permission): boolean {
  return ROLE_PERMISSIONS[role as Role]?.has(permission) ?? false;
}

export function hasPermission(roles: RoleBinding[], permission: Permission): boolean {
  return roles.some((b) => grants(b.role, permission));
}

export function isWithin(path: string, scope: string): boolean {
  return path === scope || path.startsWith(`${scope}.`);
}

/** The top-most dotted paths where the viewer has the permission (none nested in another). */
export function scopesFor(roles: RoleBinding[], permission: Permission): string[] {
  const paths = [...new Set(roles.filter((b) => grants(b.role, permission)).map((b) => b.path))].sort(
    (a, b) => a.split(".").length - b.split(".").length || a.localeCompare(b),
  );
  const top: string[] = [];
  for (const path of paths) if (!top.some((t) => isWithin(path, t))) top.push(path);
  return top;
}

export function canOnPath(roles: RoleBinding[], permission: Permission, path: string): boolean {
  return scopesFor(roles, permission).some((scope) => isWithin(path, scope));
}

/** The nodes the viewer may use with this permission (for pickers), in tree order. */
export function nodesWith(nodes: TreeNode[], roles: RoleBinding[], permission: Permission): TreeNode[] {
  const scopes = scopesFor(roles, permission);
  return nodes.filter((n) => scopes.some((s) => isWithin(n.path, s)));
}
