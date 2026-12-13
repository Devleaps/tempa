/**
 * The tenant's Privacy page (TEMPA-292): what its telemetry keeps per node, its retention and the purge, from
 * `GET /v1/tenant/privacy`, for platform owners and auditors of the whole tenant (`evidence.read`). The rows per
 * node are the evidence report's (TEMPA-293). Pure.
 */
import type { DecisionTrailState, EvidenceNodeData } from "./evidence";

export type NodePrivacy = EvidenceNodeData;

export interface TenantPrivacy {
  tenant: string;
  live_version: string | null;
  retention: {
    events_days: number;
    aggregates_days: number;
    /** The plan's cap; null: no cap. */
    plan_days: number | null;
    plan: string;
    /** The installation's own tenant: no plan caps it. */
    exempt: boolean;
  };
  purge: { every_hours: number; deletes: boolean };
  /** The decision trail (#678): whether the plan has it, its retention and how many are kept. */
  decision_trail?: DecisionTrailState;
  nodes: NodePrivacy[];
}

/** How deep a node sits below the tenant, for indenting the table. */
export function depth(node: NodePrivacy): number {
  return node.path.split(".").length - 1;
}

/** What the node keeps of prompt text or tool details: nothing at all when its telemetry is off. */
export function kept(node: NodePrivacy, what: "prompts" | "tool_details"): "kept" | "dropped" | "off" {
  if (!node.telemetry) return "off";
  return node[what] ? "kept" : "dropped";
}

/** The nodes that keep prompt text, tool details or names, for the summary at the top. */
export function summary(nodes: NodePrivacy[]): {
  prompts: string[];
  tools: string[];
  named: string[];
  off: string[];
} {
  const on = nodes.filter((n) => n.telemetry);
  return {
    prompts: on.filter((n) => n.prompts).map((n) => n.node),
    tools: on.filter((n) => n.tool_details).map((n) => n.node),
    named: nodes.filter((n) => n.work_board === "named").map((n) => n.node),
    off: nodes.filter((n) => !n.telemetry).map((n) => n.node),
  };
}

/** "Allowed: api_key, cloud · otherwise block · training attestation required". */
export function accountPolicyLabel(policy: NodePrivacy["account_policy"]): string {
  return [
    `Allowed: ${policy.allowed_kinds.join(", ") || "none"}`,
    `otherwise ${policy.on_violation}`,
    policy.require_training_attestation ? "training attestation required" : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The retention in words: the days that apply, and why no longer. */
export function retentionLabel(retention: TenantPrivacy["retention"]): string {
  const days = `Events ${retention.events_days} days, totals ${retention.aggregates_days} days.`;
  if (retention.exempt) return `${days} This installation's own organisation: no plan caps it.`;
  if (retention.plan_days === null) return `${days} The ${retention.plan} plan sets no cap.`;
  return `${days} The ${retention.plan} plan keeps at most ${retention.plan_days} days.`;
}

/** Whether rows recorded under a longer retention are deleted now, or wait for their own time. */
export function purgeLabel(purge: TenantPrivacy["purge"]): string {
  return purge.deletes
    ? `Rows older than the retention are deleted every ${purge.every_hours} hours, also those recorded under a longer one.`
    : "Each row is deleted when the retention it was recorded with runs out. After you shorten the retention, older rows keep their original time for now: this installation does not delete them early.";
}
