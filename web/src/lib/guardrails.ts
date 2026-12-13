/**
 * The Guardrails page (gap audit 5.4 step 7): what guards a developer's tool calls, in one read. tempa-api
 * decides what the viewer sees (`GET /v1/guardrails`: only the nodes in their `config.read` scope, only the kill
 * switches that cover one of them); these pure helpers word it and say which parts a role gets.
 */
import type {
  CoverageHarness,
  CoverageLevel,
  ExceptionRequest,
  ExceptionRequestInbox,
  KillListEntry,
  KillSwitch,
  RoleBinding,
  RolloutVia,
  VersionRef,
} from "./api-types";
import type { SubNavLink } from "./config-pages";
import { ASKS_HREF, EXCEPTIONS_HREF, GUARDRAILS_HREF } from "./nav";
import { hasPermission, scopesFor } from "./permissions";
import { nodeIdOf } from "./why";

export type Mode = "locked" | "extendable" | "open";

export interface GuardrailBundle {
  name: string;
  /** The dotted path of the level that put it on the node. */
  set_at: string;
  mode: Mode;
  /** The library pack it comes from; null for the config's own. */
  pack: string | null;
}

export interface GuardrailNode {
  node: string;
  name: string;
  kind: string;
  path: string;
  via: RolloutVia;
  version: string;
  policies: GuardrailBundle[];
  /** The decision when no policy matches. */
  default_decision: "allow" | "ask" | "deny";
  /** TEMPA-294; `set_at` null only from an API that sends no source. */
  fail_mode: { value: "ask" | "closed"; set_at: string | null; mode: Mode | null };
  /** Policy exceptions in force on the node (TEMPA-278). */
  exceptions: number;
}

export interface GuardrailCapability {
  level: CoverageLevel;
  capability: string;
  rule: string | null;
  how: string;
  rule_summary: string | null;
}

export interface GuardrailHarness {
  id: string;
  name: string;
  support: CoverageHarness["support"];
  fail_mode: CoverageHarness["fail_mode"];
  capabilities: Record<GuardrailCapabilityId, GuardrailCapability>;
}

export type GuardrailCapabilityId = "deny" | "ask" | "lock_down";

export interface Guardrails {
  live: VersionRef | null;
  nodes: GuardrailNode[];
  kill_switches: KillSwitch[];
  kill_list: KillListEntry[];
  harnesses: GuardrailHarness[];
}

export const GUARDRAIL_CAPABILITIES: readonly { id: GuardrailCapabilityId; label: string }[] = [
  { id: "deny", label: "Deny" },
  { id: "ask", label: "Ask" },
  { id: "lock_down", label: "Locked bundles" },
];

/** What the viewer's roles give them on the page. The API still decides every part. */
export interface GuardrailsAccess {
  /** The page itself: `config.read`. A developer has none. */
  read: boolean;
  /** Decisions per policy: the KPI needs `kpi.read`. */
  decisions: boolean;
  /** The exception requests sub-page: `config.approve`. */
  exceptions: boolean;
  /** A link to change a guardrail in a draft: `config.edit` or `config.edit_content`. */
  edit: boolean;
  /** A link to engage or release a kill switch: `config.kill_switch`. */
  killSwitch: boolean;
}

export function guardrailsAccess(roles: RoleBinding[]): GuardrailsAccess {
  return {
    read: hasPermission(roles, "config.read"),
    decisions: hasPermission(roles, "kpi.read"),
    exceptions: hasPermission(roles, "config.approve"),
    edit: hasPermission(roles, "config.edit") || hasPermission(roles, "config.edit_content"),
    killSwitch: hasPermission(roles, "config.kill_switch"),
  };
}

/**
 * The node to count decisions for: the page's `?node=` when it has one, else as Insights picks it, the
 * viewer's one `kpi.read` scope or the tenant for several (the API then counts only their own teams).
 */
export function decisionsNode(roles: RoleBinding[], tenant: string, focus?: string): string {
  if (focus) return focus;
  const scopes = scopesFor(roles, "kpi.read");
  return scopes.length === 1 ? nodeIdOf(scopes[0]!) : tenant;
}

/** The page's `?node=` (the team hub links there), or undefined for the viewer's whole part of the tree. */
export function focusNode(value: string | string[] | undefined): string | undefined {
  const node = Array.isArray(value) ? value[0] : value;
  return node?.trim() || undefined;
}

/**
 * The open exception requests on the nodes the page shows (with `?node=`, that subtree only), the newest first.
 */
export function openRequestsOn(inbox: ExceptionRequestInbox, nodes: GuardrailNode[]): ExceptionRequest[] {
  const shown = new Set(nodes.map((n) => n.node));
  return inbox.requests.filter((r) => r.status === "open" && shown.has(r.decision.node));
}

/**
 * The Guardrails pages as tabs: the asks report (#679) for whoever reads the decisions, the exception requests
 * only for approvers.
 */
export function guardrailsTabs(access: Pick<GuardrailsAccess, "exceptions" | "decisions">): SubNavLink[] {
  return [
    { href: GUARDRAILS_HREF, label: "In force" },
    ...(access.decisions ? [{ href: ASKS_HREF, label: "Asks" }] : []),
    ...(access.exceptions ? [{ href: EXCEPTIONS_HREF, label: "Exception requests" }] : []),
  ];
}

/** Where a node's bundle comes from, in words: a library pack, this node, or a level above. */
export function bundleSource(bundle: GuardrailBundle, nodePath: string): string {
  const level = bundle.set_at === nodePath ? "set here" : `from ${bundle.set_at.split(".").pop()}`;
  return bundle.pack ? `pack ${bundle.pack}, ${level}` : level;
}

/** How deep a node sits below the tenant, for the indent. */
export function depth(node: Pick<GuardrailNode, "path">): number {
  return node.path.split(".").length - 1;
}

/**
 * The fail mode across the viewer's nodes: one value with the level that set it and its lock, or the values
 * when the nodes differ; null without nodes.
 */
export function failModeSummary(nodes: GuardrailNode[]): string | null {
  if (!nodes.length) return null;
  const values = [...new Set(nodes.map((n) => n.fail_mode.value))].sort();
  if (values.length > 1) return `Fail mode differs per node: ${values.join(" and ")}. See the table below.`;
  const top = nodes[0]!.fail_mode;
  const where = top.set_at ? ` at ${top.set_at.split(".").pop()}` : "";
  const how = top.mode === "locked" ? `, locked${where}` : top.set_at ? `, set${where}` : "";
  const meaning =
    top.value === "closed"
      ? "Tempa denies a tool call it cannot decide; read-only tools stay allowed."
      : "Tempa asks about a tool call it cannot decide.";
  return `Fail mode ${top.value}${how}. ${meaning}`;
}

const HOOK_FAIL_MODES: Record<CoverageHarness["fail_mode"], string> = {
  closed: "blocks the call",
  open: "runs the call",
  "open-on-timeout": "runs the call on a timeout",
};

/** What a harness does when the hook process itself does not answer. */
export function hookFailure(harness: Pick<GuardrailHarness, "fail_mode">): string {
  return HOOK_FAIL_MODES[harness.fail_mode] ?? harness.fail_mode;
}

/** The harnesses where a closed fail mode does not hold, because they run a call the hook did not answer. */
export function failsOpen(harnesses: GuardrailHarness[]): GuardrailHarness[] {
  return harnesses.filter((h) => h.fail_mode !== "closed");
}

/** Kill list entries by kind, in words. */
export const KILL_KIND_LABELS: Record<string, string> = {
  standard: "standard",
  skill: "skill",
  command: "command",
  agent: "subagent",
  mcp: "MCP server",
  bundle: "policy bundle",
};

/** The open exception requests to show on the page: the newest few, the rest one click away. */
export const EXCEPTIONS_SHOWN = 5;
