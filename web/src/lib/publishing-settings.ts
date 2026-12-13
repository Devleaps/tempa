/**
 * The publishing settings a platform owner changes on Config, Source and publishing (TEMPA-272): publish
 * approvals (TEMPA-088), pull requests from Tempa (TEMPA-089) and MCP endpoint url overrides (TEMPA-052). Pure
 * helpers for the forms and their tests: the form state, the PATCH value, and what a change does for the
 * confirmation. tempa-api checks everything again (`PATCH /v1/tenant/settings`) and its message is shown.
 */
import type { PublishApprovals, PullRequestSettings, SettingSource, TenantSettings } from "./api-types";

export type PublishingKey = "publish_approvals" | "config_pull_requests" | "mcp_urls";

export const NODE_KINDS = ["tenant", "opco", "dept", "team", "project"] as const;
export type NodeKind = (typeof NODE_KINDS)[number];

export const KIND_LABELS: Record<NodeKind, string> = {
  tenant: "The whole organisation",
  opco: "An operating company",
  dept: "A department",
  team: "A team",
  project: "A project",
};

/** The most approvals a draft can need (the API's `MAX_APPROVALS`). */
export const MAX_APPROVALS = 5;

type Parsed<T> = { value: T } | { error: string };

/** Whether the viewer may change the key: the API lists what a platform owner may set (`editable`). */
export function canChange(settings: TenantSettings, key: PublishingKey): boolean {
  return settings.editable.includes(key);
}

/** Where the value comes from, and who changes it, in a sentence. */
export function sourceNote(source: SettingSource | undefined, editable: boolean): string {
  if (!editable) {
    return source === "default"
      ? "Not set. Only the installation's operator changes this."
      : "Set by the installation's operator. Only the operator changes this.";
  }
  if (source === "tenant") return "Set for this organisation.";
  if (source === "environment") {
    return "Set by the installation's operator for this installation. A value saved here replaces it for this organisation.";
  }
  return "Not set: the default applies.";
}

// --- publish approvals -------------------------------------------------------------------------------------

export interface ApprovalsForm {
  /** Drafts need approvals at all; off: a person who may publish publishes alone. */
  on: boolean;
  required: string;
  /** Per kind of node: "" takes `required`. */
  byKind: Record<NodeKind, string>;
}

export function approvalsForm(policy: PublishApprovals | null | undefined): ApprovalsForm {
  const byKind = Object.fromEntries(NODE_KINDS.map((k) => [k, ""])) as Record<NodeKind, string>;
  for (const kind of NODE_KINDS) {
    const n = policy?.by_kind[kind];
    if (n !== undefined) byKind[kind] = String(n);
  }
  return { on: Boolean(policy), required: String(policy?.required ?? 1), byKind };
}

function count(text: string, what: string): Parsed<number> {
  const trimmed = text.trim();
  if (!/^\d+$/.test(trimmed) || Number(trimmed) > MAX_APPROVALS) {
    return { error: `${what}: a whole number from 0 to ${MAX_APPROVALS}.` };
  }
  return { value: Number(trimmed) };
}

/** The approvals policy to PATCH, or what is wrong with the form. Off: null (no approvals). */
export function approvalsFromForm(form: ApprovalsForm): Parsed<PublishApprovals | null> {
  if (!form.on) return { value: null };
  const required = count(form.required, "Approvals per draft");
  if ("error" in required) return required;
  const byKind: PublishApprovals["by_kind"] = {};
  for (const kind of NODE_KINDS) {
    if (!form.byKind[kind].trim()) continue;
    const n = count(form.byKind[kind], KIND_LABELS[kind]);
    if ("error" in n) return n;
    byKind[kind] = n.value;
  }
  return { value: { required: required.value, by_kind: byKind } };
}

function approvals(n: number): string {
  return n === 1 ? "1 approval" : `${n} approvals`;
}

/** What saving the approvals policy does, for the confirmation. */
export function approvalsEffect(policy: PublishApprovals | null): string {
  if (!policy) return "Drafts are published without approvals: a person who may publish publishes alone.";
  const kinds = NODE_KINDS.filter((k) => policy.by_kind[k] !== undefined).map(
    (k) => `${KIND_LABELS[k].toLowerCase()}: ${approvals(policy.by_kind[k] ?? 0)}`,
  );
  const per = kinds.length ? ` Where its changes lie under ${kinds.join("; ")}.` : "";
  return (
    `A draft needs ${approvals(policy.required)} before it is published.${per} ` +
    "Approvers may approve at or above the draft's place in the tree, and nobody approves a draft they changed."
  );
}

// --- pull requests from Tempa ------------------------------------------------------------------------------

export interface PullRequestsForm {
  enabled: boolean;
  prefix: string;
}

const PREFIX = /^[A-Za-z0-9][A-Za-z0-9._-]{0,40}\/$/;

export function pullRequestsForm(settings: PullRequestSettings | null | undefined): PullRequestsForm {
  return { enabled: settings?.enabled ?? false, prefix: settings?.branch_prefix ?? "tempa/" };
}

export function pullRequestsFromForm(form: PullRequestsForm): Parsed<PullRequestSettings> {
  const prefix = form.prefix.trim();
  if (!PREFIX.test(prefix)) {
    return {
      error: "Branch prefix: letters, digits, dots, dashes or underscores, ending in a slash, like tempa/.",
    };
  }
  return { value: { enabled: form.enabled, branch_prefix: prefix } };
}

export function pullRequestsEffect(settings: PullRequestSettings): string {
  if (!settings.enabled) {
    return "Tempa stops opening pull requests: drafts are committed to the config repository by hand.";
  }
  return (
    `A draft becomes a branch ${settings.branch_prefix}draft-… on the config repository with a pull request; ` +
    "Tempa never pushes the config branch itself. The source's credentials need write access to the repository."
  );
}

// --- MCP endpoint urls -------------------------------------------------------------------------------------

export interface McpUrlRow {
  name: string;
  url: string;
}

const ENDPOINT = /^[a-z0-9][a-z0-9-]{0,63}$/;
export const MAX_MCP_URLS = 50;

export function mcpUrlRows(urls: Record<string, string>): McpUrlRow[] {
  return Object.entries(urls)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([name, url]) => ({ name, url }));
}

/** The overrides to PATCH (empty rows ignored; none: null, back to the config's urls), or what is wrong. */
export function mcpUrlsFromRows(rows: McpUrlRow[]): Parsed<Record<string, string> | null> {
  const urls: Record<string, string> = {};
  for (const row of rows) {
    const name = row.name.trim();
    const url = row.url.trim();
    if (!name && !url) continue;
    if (!ENDPOINT.test(name)) {
      return { error: `Endpoint name "${name}": lower-case letters, digits and dashes, as in the config.` };
    }
    if (!/^https:\/\/[^\s/]+/.test(url)) return { error: `The url of ${name} must start with https://.` };
    if (Object.hasOwn(urls, name)) return { error: `${name} is in the list twice.` };
    urls[name] = url;
  }
  const count = Object.keys(urls).length;
  if (count > MAX_MCP_URLS) return { error: `At most ${MAX_MCP_URLS} endpoints.` };
  return { value: count ? urls : null };
}

export function mcpUrlsEffect(urls: Record<string, string> | null): string {
  if (!urls) {
    return "Every MCP endpoint uses the url the config gives it again (or the installation's, where it sets one).";
  }
  const names = Object.keys(urls).sort().join(", ");
  return (
    `Developers' profiles use these urls for ${names} instead of the ones in the config. A credential ` +
    "stored for an endpoint is for its old address: store it again for the new one."
  );
}
