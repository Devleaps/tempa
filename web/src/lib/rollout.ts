/**
 * The Rollout page (TEMPA-091): pure helpers. A staged rollout gives a version to canary nodes first; a kill
 * switch on the tenant or a node serves the last known good version or the minimal profile. tempa-api
 * decides what each node gets (`GET /v1/config/rollout`); these only word it.
 */
import type { KillSwitch, RoleBinding, RolloutNode, RolloutVia } from "./api-types";
import { canOnPath, type Permission } from "./permissions";

export const VIA_LABELS: Record<RolloutVia, string> = {
  live: "live",
  canary: "canary",
  last_good: "kill switch: last good",
  minimal: "kill switch: minimal",
};

export const VIA_TONES: Record<RolloutVia, "neutral" | "ok" | "warn" | "err"> = {
  live: "neutral",
  canary: "ok",
  last_good: "warn",
  minimal: "err",
};

/** Indentation depth of a node in the table: the tenant 0. */
export function depth(node: Pick<RolloutNode, "path">): number {
  return node.path.split(".").length - 1;
}

/** What a kill switch covers, in words. */
export function switchTarget(item: Pick<KillSwitch, "node">): string {
  return item.node ? `${item.node} and its subtree` : "the whole tenant";
}

/** What a kill switch serves, in words. */
export function switchEffect(item: Pick<KillSwitch, "mode" | "fallback">): string {
  if (item.mode === "minimal") return "the minimal profile: nothing from the config, every tool call asked";
  return `version ${item.fallback?.ref ?? "?"}, the last known good one`;
}

/** The nodes a viewer may put a kill switch on (`config.kill_switch` on the node's path), with the tenant
 * first when they may switch it all. */
export function switchableNodes(
  nodes: RolloutNode[],
  roles: RoleBinding[],
  permission: Permission = "config.kill_switch",
): RolloutNode[] {
  return nodes.filter((n) => canOnPath(roles, permission, n.path));
}

/** Canary nodes to pick for a staged publish: the tenant (a path without a dot) is every node, so it is never
 * one. */
export function canaryChoices<T extends { path?: string | readonly string[] }>(nodes: readonly T[]): T[] {
  return nodes.filter((n) => (typeof n.path === "string" ? n.path.includes(".") : (n.path?.length ?? 0) > 1));
}
