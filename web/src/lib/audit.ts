/** Audit log filters: from the page's search params to the API query and back to links (paging). */
import type { AuditQuery, AuditRangeCheck } from "./api-types";
import { dayRange } from "./format";

export interface AuditActionGroup {
  id: string;
  label: string;
  actions: { action: string; label: string }[];
}

/** Every action of the audit log, grouped by area for the filter (docs/audit.md lists what each records). */
export const AUDIT_ACTION_GROUPS: AuditActionGroup[] = [
  {
    id: "config",
    label: "Config",
    actions: [
      { action: "config.publish", label: "Config published" },
      { action: "config.rejected", label: "Config rejected" },
      { action: "config.rollback", label: "Config rolled back" },
      { action: "config.stage", label: "Config staged on canary nodes" },
      { action: "config.rollout_abort", label: "Staged rollout aborted" },
      { action: "config.draft_create", label: "Config draft started" },
      { action: "config.draft_edit", label: "Config draft changed" },
      { action: "config.draft_discard", label: "Config draft discarded" },
      { action: "config.upload", label: "Config package uploaded" },
      { action: "config.approve", label: "Config draft approved" },
      { action: "config.approval_withdraw", label: "Config draft approval withdrawn" },
      { action: "config.pull_request", label: "Config draft opened as a pull request" },
      { action: "config.source_change", label: "Config source changed" },
      { action: "config.sync", label: "Config sync requested" },
      { action: "config.export", label: "Config exported to Git" },
      { action: "config.import", label: "Config imported from Git" },
      { action: "config.mode_change", label: "Source of truth switched" },
      { action: "config.gc", label: "Config store cleaned up" },
      { action: "config_token.create", label: "Config token created" },
      { action: "config_token.revoke", label: "Config token revoked" },
      { action: "github_app.install", label: "GitHub App installation started" },
      { action: "github_app.bind", label: "GitHub App connected" },
      { action: "github_app.unbind", label: "GitHub App disconnected" },
      { action: "kill_switch.engage", label: "Kill switch engaged" },
      { action: "kill_switch.release", label: "Kill switch released" },
      { action: "kill_list.add", label: "Kill list: added" },
      { action: "kill_list.remove", label: "Kill list: removed" },
      { action: "exception.request", label: "Exception requested" },
      { action: "exception.draft", label: "Exception request made into a draft" },
      { action: "exception.decline", label: "Exception request declined" },
      { action: "exception.withdraw", label: "Exception request withdrawn" },
      { action: "library.subscribe", label: "Subscribed to a library pack" },
      { action: "library.unsubscribe", label: "Unsubscribed from a library pack" },
      { action: "library.propose", label: "Library pack update proposed" },
      { action: "library.proposals", label: "Library pack update proposals switched" },
      { action: "library.publish", label: "Library pack published" },
      { action: "library.yank", label: "Library pack version yanked" },
      { action: "library.visibility", label: "Library pack visibility changed" },
    ],
  },
  {
    id: "people",
    label: "People",
    actions: [
      { action: "auth.login", label: "Signed in (web)" },
      { action: "role.change", label: "Roles changed" },
      { action: "account.link", label: "Login linked to account" },
      { action: "account.login_added", label: "Login added to account" },
      { action: "account.login_removed", label: "Login removed from account" },
      { action: "member.grant", label: "Role granted" },
      { action: "member.revoke", label: "Role revoked" },
      { action: "member.invite", label: "Invited" },
      { action: "member.invite_accept", label: "Invite accepted" },
      { action: "member.invite_revoke", label: "Invite revoked" },
      { action: "member.domain_join", label: "Joined through a verified domain" },
      { action: "member.join_request", label: "Asked to join" },
      { action: "member.join_approve", label: "Join request approved" },
      { action: "member.join_deny", label: "Join request denied" },
      { action: "domain.add", label: "Domain claimed" },
      { action: "domain.verify", label: "Domain verified" },
      { action: "domain.lapse", label: "Domain verification lapsed" },
      { action: "domain.policy_change", label: "Domain join policy changed" },
      { action: "domain.remove", label: "Domain removed" },
    ],
  },
  {
    id: "devices",
    label: "Devices and connections",
    actions: [
      { action: "device.login", label: "Device login (CLI)" },
      { action: "device.revoke", label: "Device revoked" },
      { action: "device.revoke_own", label: "Own device revoked" },
      { action: "device.replace", label: "Login replaced by a new one" },
      { action: "notification.settings_change", label: "Own notification settings changed" },
      { action: "mcp.authorize", label: "MCP client allowed" },
      { action: "mcp.token_revoke", label: "MCP connection ended" },
      { action: "mcp.tenant_switch", label: "MCP connection moved to another tenant" },
      { action: "mcp.client_register", label: "MCP client registered" },
      { action: "mcp.sign_in_connect", label: "Signed in to an MCP server" },
      { action: "mcp.sign_in_disconnect", label: "Sign-in to an MCP server ended" },
      { action: "mcp.sign_in_refresh_failed", label: "Sign-in to an MCP server needs a reconnect" },
    ],
  },
  {
    id: "tenant",
    label: "Tenant",
    actions: [
      { action: "tenant.settings_change", label: "Tenant settings changed" },
      { action: "tenant.onboarding_change", label: "First-run checklist hidden or shown" },
      { action: "secret.set", label: "Tenant secret set" },
      { action: "secret.generate", label: "Deploy key generated" },
      { action: "secret.delete", label: "Tenant secret deleted" },
      { action: "tenant.export", label: "Tenant data exported" },
      { action: "tenant.restore", label: "Tenant restored from an export" },
      { action: "tenant.import", label: "Tenant imported from another installation" },
      { action: "tenant.export_secrets", label: "Tenant secrets sealed for a move" },
      { action: "telemetry.retention_purge", label: "Telemetry older than the retention deleted" },
      { action: "tenant.plan_change", label: "Plan changed" },
      { action: "evidence.report", label: "Evidence report made" },
      { action: "evidence.dpia_starter", label: "DPIA starter downloaded" },
      { action: "decision_trail.capture", label: "Decision trail captured" },
      { action: "decision_trail.read", label: "Decision trail read" },
      { action: "decision_trail.purge", label: "Decision trails purged" },
      { action: "decision_trail.declare", label: "Commits declared" },
      { action: "decision_trail.merge", label: "Checked pull request merged" },
      { action: "git_connection.change", label: "Pull request checks connection changed" },
      { action: "audit.export", label: "Audit log exported" },
      { action: "audit.forwarding_change", label: "Audit forwarding changed" },
      { action: "billing.customer", label: "Billing customer created" },
      { action: "billing.checkout", label: "Checkout started" },
      { action: "billing.portal", label: "Billing portal opened" },
      { action: "billing.subscription", label: "Subscription changed" },
      { action: "billing.seats", label: "Seats reported" },
      { action: "billing.webhook", label: "Billing event processed" },
      { action: "billing.dunning", label: "Payment state changed" },
      { action: "billing.change", label: "Subscription plan changed" },
      { action: "billing.change_withdraw", label: "Plan change withdrawn" },
      { action: "billing.cancel", label: "Subscription cancelled" },
      { action: "billing.resume", label: "Subscription resumed" },
    ],
  },
  {
    id: "partner",
    label: "Partner",
    actions: [
      { action: "partner.client_create", label: "Client created" },
      { action: "partner.client_suspend", label: "Client suspended" },
      { action: "partner.client_reactivate", label: "Client reactivated" },
      { action: "partner.client_export", label: "Client exported" },
      { action: "partner.client_billing", label: "Client billing changed" },
      { action: "partner.client_branding", label: "Client branding changed" },
      { action: "partner.client_setup", label: "Client set up with default packs" },
      { action: "partner.access_grant", label: "Partner access granted" },
      { action: "partner.access_revoke", label: "Partner access ended" },
      { action: "partner.person_revoke", label: "Partner person revoked everywhere" },
      { action: "partner.directory_request", label: "Directory requested" },
      { action: "partner.directory_approve", label: "Directory request approved" },
      { action: "partner.directory_deny", label: "Directory request denied" },
      { action: "partner.content_settings", label: "Partner content settings changed" },
      { action: "partner.pack_propose", label: "Partner pack proposed to clients" },
    ],
  },
  {
    id: "operator",
    label: "Operator",
    actions: [
      { action: "tenant.create", label: "Tenant created" },
      { action: "tenant.suspend", label: "Tenant suspended" },
      { action: "tenant.reactivate", label: "Tenant reactivated" },
      { action: "tenant.delete", label: "Tenant deleted" },
      { action: "tenant.audit_purge", label: "Deleted tenant's audit log erased" },
      { action: "telemetry.delete", label: "Deleted tenant's telemetry removed" },
      { action: "tenant.operator_settings_change", label: "Operator settings changed" },
      { action: "tenant.support_view", label: "Support view opened by an operator" },
      { action: "operator.search", label: "Operator searched" },
      { action: "tenant.partner_change", label: "Partner relation changed" },
      { action: "usage.meter", label: "Usage metered again by an operator" },
      { action: "billing.seat_run", label: "Seat report run by an operator" },
      { action: "signup.allowance_change", label: "Signup allowance changed" },
      { action: "incident.create", label: "Status page incident opened" },
      { action: "incident.update", label: "Status page incident updated" },
      { action: "incident.notification_draft", label: "Incident customer e-mail drafted" },
      { action: "installation.create", label: "Reporting installation added" },
      { action: "installation.token", label: "Installation status report token issued" },
      { action: "installation.revoke", label: "Installation status report token revoked" },
    ],
  },
];

export const AUDIT_ACTIONS = AUDIT_ACTION_GROUPS.flatMap((g) => g.actions);
const ACTION_LABELS = new Map(AUDIT_ACTIONS.map((a) => [a.action, a.label]));

/** The readable name of an action; its code when it is new to this list. */
export function actionLabel(action: string): string {
  return ACTION_LABELS.get(action) ?? action;
}

export const AUDIT_PAGE_SIZE = 50;
/** Rows in one downloaded export file (TEMPA-133); the API pages through more with `after`. */
export const AUDIT_EXPORT_ROWS = 5000;
export const AUDIT_EXPORT_FORMATS = ["jsonl", "csv"] as const;
export type AuditExportFormat = (typeof AUDIT_EXPORT_FORMATS)[number];
/** Formats of the filtered entries' download (TEMPA-275). */
export const AUDIT_ENTRY_FORMATS = ["csv", "json"] as const;
export type AuditEntryFormat = (typeof AUDIT_ENTRY_FORMATS)[number];

export interface AuditFilters {
  actions: string[];
  actor: string;
  target: string;
  node: string;
  from: string;
  to: string;
  before: number | null;
}

type Params = Record<string, string | string[] | undefined>;

function one(value: string | string[] | undefined): string {
  return (Array.isArray(value) ? value[0] : value)?.trim() ?? "";
}

function many(value: string | string[] | undefined): string[] {
  const values = (Array.isArray(value) ? value : value ? [value] : []).map((v) => v.trim());
  return [...new Set(values.filter(Boolean))];
}

/** Search params as the page gets them, from a request's URL (a repeated `action` stays a list). */
export function paramsOf(search: URLSearchParams): Params {
  const out: Params = {};
  for (const key of new Set(search.keys())) {
    const values = search.getAll(key);
    out[key] = values.length > 1 ? values : values[0];
  }
  return out;
}

export function parseAuditFilters(params: Params): AuditFilters {
  const before = Number(one(params.before));
  return {
    actions: many(params.action),
    actor: one(params.actor),
    target: one(params.target),
    node: one(params.node),
    from: one(params.from),
    to: one(params.to),
    before: Number.isInteger(before) && before > 0 ? before : null,
  };
}

export function auditQuery(f: AuditFilters): AuditQuery {
  const range = dayRange(f.from, f.to);
  return {
    action: f.actions.length ? f.actions : undefined,
    actor: f.actor || undefined,
    target: f.target || undefined,
    node: f.node || undefined,
    from: range.from,
    to: range.to,
    before: f.before ?? undefined,
    limit: AUDIT_PAGE_SIZE,
  };
}

function filterSearch(f: AuditFilters, keys: readonly ("actor" | "target" | "node" | "from" | "to")[]) {
  const qs = new URLSearchParams();
  for (const action of f.actions) qs.append("action", action);
  for (const key of keys) if (f[key]) qs.set(key, f[key]);
  return qs;
}

/** The page URL for these filters, optionally on another page. */
export function auditHref(f: AuditFilters, before: number | null = f.before): string {
  const qs = filterSearch(f, ["actor", "target", "node", "from", "to"]);
  if (before) qs.set("before", String(before));
  const s = qs.toString();
  return s ? `/evidence/audit?${s}` : "/evidence/audit";
}

/** The download link of the tenant's export with these filters (the node filter does not apply to it). */
export function auditExportHref(f: AuditFilters, format: AuditExportFormat): string {
  const qs = filterSearch(f, ["actor", "target", "from", "to"]);
  return `/api/audit/export?${new URLSearchParams([["format", format], ...qs]).toString()}`;
}

/** The tempa-api query of an export download (TEMPA-133): the format, the filters, one file's rows. */
export function auditExportQuery(params: URLSearchParams): Record<string, string | string[] | undefined> {
  const f = parseAuditFilters(paramsOf(params));
  const format = params.get("format");
  const range = dayRange(f.from, f.to);
  return {
    format: AUDIT_EXPORT_FORMATS.find((x) => x === format) ?? "jsonl",
    action: f.actions.length ? f.actions : undefined,
    actor: f.actor || undefined,
    target: f.target || undefined,
    from: range.from,
    to: range.to,
    limit: String(AUDIT_EXPORT_ROWS),
  };
}

/** The download link of the entries these filters show, the node included (TEMPA-275). */
export function auditEntriesHref(f: AuditFilters, format: AuditEntryFormat): string {
  const qs = filterSearch(f, ["actor", "target", "node", "from", "to"]);
  return `/api/audit/entries?${new URLSearchParams([["format", format], ...qs]).toString()}`;
}

/** The tempa-api query of the entries' download: every entry the filters match, streamed. */
export function auditEntriesQuery(params: URLSearchParams): Record<string, string | string[] | undefined> {
  const q = auditQuery(parseAuditFilters(paramsOf(params)));
  const format = params.get("format");
  return {
    format: AUDIT_ENTRY_FORMATS.find((x) => x === format) ?? "csv",
    action: q.action,
    actor: q.actor,
    target: q.target,
    node: q.node,
    from: q.from,
    to: q.to,
  };
}

export function hasFilters(f: AuditFilters): boolean {
  return Boolean(f.actions.length || f.actor || f.target || f.node || f.from || f.to);
}

/** The hash chain check of the entries shown, in a few words. */
export function chainStatus(check: AuditRangeCheck): { ok: boolean; text: string } {
  if (check.ok)
    return {
      ok: true,
      text: `Chain verified from #${check.first} to #${check.last} (${check.checked} entries)`,
    };
  const where = check.broken_at
    ? `at #${check.broken_at}`
    : check.outside_scope
      ? "at an entry outside your part of the tree"
      : `between #${check.first} and #${check.last}`;
  return { ok: false, text: `Chain broken ${where}: ${check.reason ?? "unknown reason"}` };
}

// --- details as labelled fields --------------------------------------------------------------------------------

export interface DetailField {
  key: string;
  label: string;
  value: string;
}

/** Labels of detail keys that read badly when only humanised. */
const KEY_LABELS: Record<string, string> = {
  sha: "Commit",
  sha256: "SHA-256",
  url: "URL",
  compare_url: "Compare URL",
  repo: "Repository",
  base: "Based on",
  draft: "Draft",
  revision: "Revision",
  signed_in_to: "Signed in to",
  by_operator: "By an operator",
  by_signup: "Through signup",
  previous_mode: "Previous mode",
  redirect_uris: "Redirect URIs",
  redirect_host: "Redirect host",
  client_name: "Client",
  expires_at: "Expires",
  join_request: "Join request",
  ended_partner_roles: "Partner roles ended",
  approvals_required: "Approvals required",
  catalogue_version: "Catalogue version",
  active_developers: "Active developers",
  cancel_at_period_end: "Cancels at period end",
  git_known_hosts: "Git known hosts",
  i: "Index",
};

/** Per action, the order of its main keys and labels that only make sense for that action. */
const ACTION_KEYS: Record<string, Record<string, string>> = {
  "audit.export": {
    kind: "Export of",
    format: "Format",
    filters: "Filters used",
    rows: "Entries",
    first: "First entry",
    last: "Last entry",
    after: "After entry",
  },
  "config.publish": { source: "Source", bundle: "Stored tree", draft: "Draft", title: "Title" },
  "config.draft_edit": { op: "Operation", paths: "Files", revision: "Revision", valid: "Valid" },
  "member.grant": { role: "Role", source: "Granted through" },
  "member.invite": { role: "Role", delivery: "Delivered by", expires_at: "Expires" },
  "role.change": { added: "Roles added", removed: "Roles removed" },
  "tenant.settings_change": { set: "Keys set", cleared: "Keys cleared" },
  "tenant.plan_change": { plan: "Plan", by: "Changed by", assigned: "Assigned" },
  "kill_switch.engage": { switch: "Switch", mode: "Mode", fallback: "Version served", reason: "Reason" },
  "evidence.report": { from: "From", to: "To" },
};

/** Shown in a column of its own. */
const HIDDEN_KEYS = new Set(["node"]);

function humanise(key: string): string {
  const words = key.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function isScalar(value: unknown): value is string | number | boolean | null {
  return value === null || ["string", "number", "boolean"].includes(typeof value);
}

function showScalar(value: string | number | boolean | null): string {
  if (value === null) return "none";
  if (typeof value === "boolean") return value ? "yes" : "no";
  return String(value);
}

/** A detail value as text: lists joined, a `{from, to}` change as an arrow, anything deeper as JSON. */
export function showValue(value: unknown): string {
  if (value === undefined) return "none";
  if (isScalar(value)) return showScalar(value);
  if (Array.isArray(value))
    return value.length === 0
      ? "none"
      : value.every(isScalar)
        ? value.map(showScalar).join(", ")
        : JSON.stringify(value);
  const keys = Object.keys(value as object);
  const change = value as { from?: unknown; to?: unknown };
  if (keys.length > 0 && keys.every((k) => k === "from" || k === "to"))
    return `${showValue(change.from)} → ${showValue(change.to)}`;
  return JSON.stringify(value);
}

/** An entry's details as labelled fields, in the order its action reads best. */
export function detailFields(action: string, details: Record<string, unknown>): DetailField[] {
  const labels = ACTION_KEYS[action] ?? {};
  const ordered = [...Object.keys(labels).filter((k) => k in details), ...Object.keys(details)];
  return [...new Set(ordered)]
    .filter((k) => !HIDDEN_KEYS.has(k))
    .map((key) => ({
      key,
      label: labels[key] ?? KEY_LABELS[key] ?? humanise(key),
      value: showValue(details[key]),
    }));
}
