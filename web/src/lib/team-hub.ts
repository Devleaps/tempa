/**
 * The team hub on a node's page (gap audit 5.4 step 6): which parts the viewer sees and the links to the rest
 * of the console for that node. Pure, so every role is tested. The API decides what each part holds; these
 * only spare a call that would answer 403.
 */
import type { RoleBinding } from "./api-types";
import { NAV_ITEMS, type NavIcon } from "./nav";
import { BLURBS } from "./overview";
import { canOnPath } from "./permissions";

export interface HubSections {
  /** Tiles for the node's subtree: adoption, decisions, devices, exception requests. */
  tiles: boolean;
  /** The people with a role on the node itself. */
  people: boolean;
  /** The devices whose owner's default team is in the subtree, with their sync state. */
  devices: boolean;
}

/** The roles `GET /v1/overview?node=` counts for (the API's TEAM_ROLES): who acts on a team's numbers. */
const TEAM_ROLES = new Set(["team_lead", "node_admin", "platform_owner"]);

export function hubSections(roles: RoleBinding[], path: string): HubSections {
  const on = (permission: Parameters<typeof canOnPath>[1]) => canOnPath(roles, permission, path);
  return {
    tiles: roles.some((b) => TEAM_ROLES.has(b.role)) && (on("kpi.read") || on("device.read")),
    people: on("member.read"),
    devices: on("device.read"),
  };
}

export interface TeamLink {
  label: string;
  href: string;
  note: string;
}

/** The sections a team's hub links to, by their icon in the navigation, so a moved page moves the link too. */
const HUB_LINKS: readonly NavIcon[] = ["guardrails", "context", "dashboard", "config"];

/**
 * Guardrails, Context, Insights and Changes with `?node=` for this node, each only when the viewer holds what
 * its navigation item needs on the node.
 */
export function teamLinks(roles: RoleBinding[], node: string, path: string): TeamLink[] {
  return HUB_LINKS.flatMap((icon) => {
    const item = NAV_ITEMS.find((i) => i.icon === icon);
    if (!item?.needs || !canOnPath(roles, item.needs, path)) return [];
    return [
      {
        label: item.label,
        href: `${item.href}?${new URLSearchParams({ node })}`,
        note: BLURBS[item.href] ?? "",
      },
    ];
  });
}
