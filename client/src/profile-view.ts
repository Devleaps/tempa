// What a developer's agent gets in a repo and why, in words (TEMPA-258): `tempa profile` and the summary of
// `tempa sync`. Pure: everything comes from the signed profile, its cache meta and the clock, so it is the same
// online and offline, and under strict mode's root rule (TEMPA-290) it shows the root profile the hooks use.
import type { Asset, McpEndpoint, Profile, Why } from "./generated/index.js";
import type { RepoTenant, TenantChoice } from "./tenants.js";
import { rootRuleNotice } from "./tenants.js";

export const TENANT_REASON: Record<TenantChoice, string> = {
  "only-login": "your only login",
  registered: "the repo is registered there",
  ambiguous: "registered in several of your tenants",
  default: "your default tenant: no tenant registered this repo",
  chosen: "chosen with --tenant",
  unregistered: "strict mode: its top-level rules only",
};

/** `matched_by` of a profile served under strict mode's root rule (TEMPA-290). */
export const ROOT_MATCH = "root";

export interface ProfileView {
  profile: Profile;
  /** Normalised remote, or null outside git or without a remote. */
  repo: string | null;
  /** Inside a git repo (with or without a remote). */
  git: boolean;
  /** How the control plane picked the node (`X-Tempa-Matched-By`); null from an older server. */
  matchedBy: string | null;
  /** When the profile was fetched (ISO). */
  fetchedAt: string;
  source: "remote" | "cache";
  /** Why the cache answered instead of the control plane; absent with `--offline`. */
  remoteError?: Error;
  tenant?: RepoTenant;
  now: number;
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** A duration in the largest whole unit: `3 minutes`, `2 hours`, `6 days`. */
function duration(ms: number): string {
  if (ms >= DAY) return plural(Math.floor(ms / DAY), "day");
  if (ms >= HOUR) return plural(Math.floor(ms / HOUR), "hour");
  return plural(Math.floor(ms / MINUTE), "minute");
}

/** `just now`, `3 minutes ago`, `2 hours ago`. */
export function ago(iso: string, now: number): string {
  const ms = now - Date.parse(iso);
  return Number.isNaN(ms) || ms < MINUTE ? "just now" : `${duration(ms)} ago`;
}

function validFor(iso: string, now: number): string {
  const ms = Date.parse(iso) - now;
  if (ms < MINUTE) return "expired";
  const [count, unit] = duration(ms).split(" ");
  return `valid for ${count} more ${unit}`;
}

/** The node's own name: the last part of its dotted path. */
function nodeName(path: string): string {
  return path.split(".").at(-1) ?? path;
}

/** `1 standard, 2 skills, 1 policy, 1 MCP server`; commands and agents only when there are any. */
export function profileCounts(profile: Profile): string {
  const parts = [plural(profile.standards.length, "standard"), plural(profile.skills.length, "skill")];
  if (profile.commands.length) parts.push(plural(profile.commands.length, "command"));
  if (profile.agents.length) parts.push(plural(profile.agents.length, "agent"));
  parts.push(plural(profile.policies.bundles.length, "policy", "policies"));
  parts.push(plural(profile.mcp.length, "MCP server"));
  return parts.join(", ");
}

/** Which node's profile this is, and why, in a few words (the first line of `tempa sync`). */
export function teamPhrase(profile: Profile, matchedBy: string | null): string {
  const id = profile.node.id;
  switch (matchedBy) {
    case ROOT_MATCH:
      return `only the top-level rules of tenant ${profile.tenant.id} (strict mode)`;
    case "repo":
      return `${id}, the team this repo belongs to`;
    case "default_team":
      return `${id}, your default team`;
    case "tenant_default":
      return `${id}, the organisation's default team`;
    case "tenant":
      return `${id}, the organisation's profile`;
    default:
      return id;
  }
}

/** How the repo picked the node, as a sentence (the wording of tempa-web's My profile). */
export function matchedByNote(
  matchedBy: string | null,
  repo: string | null,
  node: string,
): string | undefined {
  const where = repo ? `In ${repo}` : "Outside a repo";
  switch (matchedBy) {
    case "repo":
      return `This repo belongs to ${node}, so your agent gets that team's profile.`;
    case "default_team":
      return repo
        ? `${repo} does not belong to a team of yours, so your agent gets your default team's profile (${node}).`
        : `Outside a repo your agent gets your default team's profile (${node}).`;
    case "tenant_default":
      return `${where} you have no team of your own, so your agent gets the organisation's default team (${node}).`;
    case "tenant":
      return `${where} you have no team of your own, so your agent gets the organisation's profile (${node}).`;
    default:
      return undefined;
  }
}

const LABEL = 11;
const TOP = LABEL + 2;

function field(label: string, value: string, indent = "  "): string {
  return `${indent}${label.padEnd(indent ? LABEL : TOP)}${value}`;
}

function setBy(why: Why): string {
  return `set by ${nodeName(why.node)} (${why.mode})`;
}

function items<T extends { name: string }>(title: string, list: T[], detail: (item: T) => string): string[] {
  const lines = [`${title} (${list.length})`];
  if (!list.length) return [...lines, "  none"];
  const width = Math.max(...list.map((i) => i.name.length));
  return [...lines, ...list.map((i) => `  ${i.name.padEnd(width)}  ${detail(i)}`)];
}

const MCP_AUTH: Record<NonNullable<McpEndpoint["auth"]>, string> = {
  "tempa-device": "your Tempa login",
  "per-user": "you sign in yourself",
  none: "no sign-in",
};

function mcpDetail(m: McpEndpoint): string {
  const tools = m.tools ? `tools ${m.tools.join(", ")}` : "all tools";
  return `${m.url}, ${MCP_AUTH[m.auth ?? "tempa-device"]}, ${tools}; ${setBy(m.why)}`;
}

function heading(view: ProfileView): string {
  if (view.repo) return `Tempa profile for ${view.repo}`;
  return view.git ? "Tempa profile for this git repo (no remote)" : "Tempa profile outside a git repo";
}

function cachedLine(view: ProfileView): string[] {
  if (view.source !== "cache") return [];
  const when = `as of ${ago(view.fetchedAt, view.now)}`;
  return view.remoteError
    ? [field("Cached", `${when}: no fresh profile could be fetched, so this is the one your agent uses now`)]
    : [field("Cached", `${when} (--offline)`)];
}

function teamLines(view: ProfileView): string[] {
  const { profile } = view;
  if (view.matchedBy === ROOT_MATCH) {
    const notice = rootRuleNotice(view.repo ?? "This directory", view.tenant);
    return [
      field("Team", `none: strict mode, so only the top-level rules of tenant ${profile.tenant.id} apply`),
      ...(notice ? [" ".repeat(TOP) + notice] : []),
    ];
  }
  const { id, path } = profile.node;
  const note = matchedByNote(view.matchedBy, view.repo, id);
  return [field("Team", path === id ? id : `${id} (${path})`), ...(note ? [" ".repeat(TOP) + note] : [])];
}

function tenantLine(view: ProfileView): string {
  const { id, name } = view.profile.tenant;
  const tenant = name === id ? id : `${name} (${id})`;
  const how = view.tenant && view.tenant.how !== "only-login" ? ` (${TENANT_REASON[view.tenant.how]})` : "";
  return field("Tenant", `${tenant}${how}`);
}

function guardrails(profile: Profile): string[] {
  const { bundles, default_decision, exceptions, allow_external_mcp } = profile.policies;
  const policies = bundles.length
    ? bundles.map((b) => `${b.name} (set by ${nodeName(b.why.node)}, ${b.why.mode})`).join(", ")
    : "none";
  const lines = ["Guardrails", field("Policies", policies), field("No match", default_decision)];
  const rules = profile.permissions;
  if (rules.allow.length) lines.push(field("Allow", rules.allow.join(", ")));
  if (rules.ask.length) lines.push(field("Ask", rules.ask.join(", ")));
  if (rules.deny.length) lines.push(field("Deny", rules.deny.join(", ")));
  for (const e of exceptions ?? []) {
    const reason = e.reason ? `: ${e.reason}` : "";
    lines.push(field("Exception", `${e.command} (waives ${e.waives.join(", ")}${reason})`));
  }
  if (allow_external_mcp) lines.push("  Other MCP servers are left to your harness's own permissions");
  return lines;
}

function telemetryLine(profile: Profile): string {
  const t = profile.telemetry;
  if (!t.enabled) return field("Telemetry", "off", "");
  const onOff = (on: boolean) => (on ? "on" : "off");
  return field(
    "Telemetry",
    `on (prompt text ${onOff(t.log_prompts)}, tool details ${onOff(t.log_tool_details)})`,
    "",
  );
}

/** `fail_mode` as the config names it (TEMPA-294): `closed` travels as `offline.default_decision: deny`. */
export function failMode(profile: Profile): "ask" | "closed" {
  return profile.offline.default_decision === "deny" ? "closed" : "ask";
}

function failModeLine(profile: Profile): string {
  const reads = profile.offline.allow_tools;
  const stay = reads.length ? ` (${reads.join(", ")} ${reads.length === 1 ? "stays" : "stay"} allowed)` : "";
  const what =
    failMode(profile) === "closed"
      ? "closed: when Tempa cannot decide, the call is blocked"
      : "ask: when Tempa cannot decide, your agent asks first";
  return field("Fail mode", `${what}${stay}`, "");
}

/** `tempa profile`: what the agent gets in the repo and why, for a terminal. */
export function describeProfile(view: ProfileView): string[] {
  const { profile } = view;
  const asset = (a: Asset) => setBy(a.why);
  return [
    heading(view),
    ...cachedLine(view),
    ...teamLines(view),
    tenantLine(view),
    field(
      "Version",
      `${profile.version}, fetched ${ago(view.fetchedAt, view.now)}, ${validFor(profile.expires_at, view.now)}`,
    ),
    "",
    ...items("Standards", profile.standards, asset),
    ...items("Skills", profile.skills, asset),
    ...(profile.commands.length ? items("Commands", profile.commands, asset) : []),
    ...(profile.agents.length ? items("Agents", profile.agents, asset) : []),
    ...guardrails(profile),
    ...items("MCP endpoints", profile.mcp, mcpDetail),
    telemetryLine(profile),
    failModeLine(profile),
  ];
}

function assetJson(a: Asset) {
  return { name: a.name, description: a.description ?? null, why: a.why };
}

/** `tempa profile --json`: the same facts for scripts, without the bodies and the signature. */
export function profileJson(view: ProfileView): Record<string, unknown> {
  const { profile } = view;
  return {
    repo: view.repo,
    tenant: { id: profile.tenant.id, name: profile.tenant.name, choice: view.tenant?.how ?? null },
    node: profile.node,
    matched_by: view.matchedBy,
    strict_mode: view.matchedBy === ROOT_MATCH,
    version: profile.version,
    source: view.source,
    fetched_at: view.fetchedAt,
    expires_at: profile.expires_at,
    standards: profile.standards.map(assetJson),
    skills: profile.skills.map(assetJson),
    commands: profile.commands.map(assetJson),
    agents: profile.agents.map(assetJson),
    policies: {
      bundles: profile.policies.bundles,
      default_decision: profile.policies.default_decision,
      allow_external_mcp: profile.policies.allow_external_mcp ?? false,
      exceptions: profile.policies.exceptions ?? [],
    },
    permissions: profile.permissions,
    mcp: profile.mcp.map((m) => ({
      name: m.name,
      description: m.description ?? null,
      url: m.url,
      auth: m.auth ?? "tempa-device",
      tools: m.tools ?? null,
      why: m.why,
    })),
    telemetry: profile.telemetry,
    fail_mode: failMode(profile),
    offline: profile.offline,
  };
}
