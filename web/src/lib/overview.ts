/**
 * The overview's attention tiles (TEMPA-276) as a view model: the API counts in the viewer's scope, this turns
 * the counts into tiles that each link to the page whose rows they count. Pure, so all of it is tested.
 */
import type {
  AuditRangeCheck,
  FleetFilter,
  LoginProviderName,
  Overview,
  OverviewLicence,
  RoleBinding,
} from "./api-types";
import { AUDIT_ACTION_GROUPS, auditHref, chainStatus } from "./audit";
import { dashboardHref, deltaText, rateDelta } from "./dashboard";
import { type EvidenceSectionName, SECTION_TITLES } from "./evidence";
import { formatDateTime, formatNumber, formatPercent, plural } from "./format";
import {
  AUDIT_HREF,
  CHANGES_HREF,
  CONTEXT_HREF,
  DECISION_TRAILS_HREF,
  TRAIL_CHECKS_HREF,
  DEVICES_HREF,
  EVIDENCE_HREF,
  EXCEPTIONS_HREF,
  GUARDRAILS_HREF,
  INSIGHTS_HREF,
  LIBRARY_HREF,
  PRIVACY_HREF,
  SETTINGS_HREF,
  TEAMS_HREF,
  WORK_HREF,
} from "./nav";

/** One line under each section link of the overview: what the section is for. */
export const BLURBS: Record<string, string> = {
  [TEAMS_HREF]:
    "Tenant, opcos, departments, teams and projects with their repos; open any node's effective profile.",
  "/people": "Who holds which role on a node, invitations, and requests to join through your e-mail domain.",
  [INSIGHTS_HREF]: "Enrolment, who runs the live config, active use and policy decisions, per team.",
  [WORK_HREF]: "Who works on which issue right now, in which step, and what was delivered.",
  [EVIDENCE_HREF]:
    "The evidence report on AI use and governance for a period, to print: guardrails, decisions, changes.",
  [TRAIL_CHECKS_HREF]: "Whether every commit of a pull request has a decision trail or a declaration.",
  [DECISION_TRAILS_HREF]:
    "What coding agents did, per session and pull request: prompts, answers and tool calls, and what is missing.",
  [PRIVACY_HREF]:
    "What your telemetry keeps per node: prompt text and tool details, names on the work board, retention.",
  [AUDIT_HREF]: "Every change and sign-in, append-only and hash-chained.",
  [DEVICES_HREF]: "Devices running the CLI: versions, last seen, stale and outdated ones.",
  [CHANGES_HREF]:
    "Change the config in a draft and publish it; its versions, rollout and safety, and where it comes from.",
  [GUARDRAILS_HREF]:
    "The policies in force per node with their locks, the fail mode, kill switches and requests for an exception.",
  [LIBRARY_HREF]:
    "Ready-made packs of standards, skills and policies to add to a node, and your subscriptions.",
  [CONTEXT_HREF]: "The MCP servers that give coding agents company context, and which teams get which tools.",
  "/settings": "Your limits and retention, who may sign in, and your company's e-mail domains.",
  "/operator": "This installation's tenants, their support view, and its health.",
};

/** The roles the overview has tiles for (`GET /v1/overview` answers 403 to everyone else). */
const TILE_ROLES = new Set(["team_lead", "node_admin", "platform_owner", "auditor"]);

export function seesTiles(roles: RoleBinding[]): boolean {
  return roles.some((r) => TILE_ROLES.has(r.role));
}

export type TileTone = "ok" | "warn" | "err" | "neutral";

export interface TileLink {
  label: string;
  href: string;
}

export interface Tile {
  id: string;
  title: string;
  /** The headline number, as the linked page shows it. */
  value: string;
  note: string;
  href: string;
  tone: TileTone;
  /** Smaller links under the note: the audit areas. */
  links?: TileLink[];
}

export interface TileGroup {
  id: "team" | "admin" | "evidence" | "audit" | "licence";
  title: string;
  tiles: Tile[];
}

/** A KPI on Insights, for the node of the team hub when there is one. */
const insightsAt = (node: string | undefined, anchor: string) =>
  `${INSIGHTS_HREF}${node ? `?${new URLSearchParams({ node })}` : ""}#${anchor}`;

/** Devices filtered on their state, and on the node of the team hub when there is one. */
const devicesAt = (node: string | undefined, filter: FleetFilter) =>
  `${DEVICES_HREF}?${new URLSearchParams({ ...(node ? { node } : {}), filter })}`;

function teamTiles(team: NonNullable<Overview["team"]>, node?: string): Tile[] {
  const { enrolment, telemetry } = team;
  const tiles: Tile[] = [
    {
      id: "enrolled",
      title: "Enrolled",
      value: formatPercent(enrolment.rate),
      note: `${formatNumber(enrolment.enrolled)} of ${plural(enrolment.developers, "known developer")} have Tempa running`,
      href: insightsAt(node, "kpi-enrolment"),
      tone: "neutral",
    },
  ];
  if (!telemetry) {
    const none = "No telemetry yet: the telemetry store is not configured or not reachable";
    tiles.push(
      {
        id: "active",
        title: "Active this week",
        value: "—",
        note: none,
        href: insightsAt(node, "kpi-active-use"),
        tone: "neutral",
      },
      {
        id: "denials",
        title: "Denials, last 7 days",
        value: "—",
        note: none,
        href: insightsAt(node, "kpi-policy-decisions"),
        tone: "neutral",
      },
    );
    return tiles;
  }
  const { active, denials } = telemetry;
  const delta = rateDelta(denials.deny_rate, denials.previous.decisions ? denials.previous.deny_rate : null);
  tiles.push(
    {
      id: "active",
      title: "Active this week",
      value: formatNumber(active.active_developers),
      note: `of ${plural(active.developers, "known developer")} started a session (${formatPercent(active.rate)})`,
      href: `${dashboardHref({ node, from: active.from, to: active.to })}#kpi-active-use`,
      tone: "neutral",
    },
    {
      id: "denials",
      title: "Deny rate, last 7 days",
      value: formatPercent(denials.deny_rate),
      note: `${plural(denials.deny, "denial")} of ${plural(denials.decisions, "decision")}; ${deltaText(delta)} compared with the previous 7 days`,
      href: `${dashboardHref({ node, from: denials.from, to: denials.to })}#kpi-policy-decisions`,
      tone: delta !== null && delta > 0 ? "warn" : "neutral",
    },
  );
  return tiles;
}

function deviceTiles(devices: NonNullable<Overview["devices"]>, node?: string): Tile[] {
  return [
    {
      id: "stale",
      title: devices.can_revoke ? "Stale devices to revoke" : "Stale devices",
      value: formatNumber(devices.stale),
      note: devices.can_revoke
        ? "No heartbeat within the stale window: revoke the ones that are gone"
        : "No heartbeat within the stale window: ask their owners to run tempa sync",
      href: devicesAt(node, "stale"),
      tone: devices.stale ? "warn" : "ok",
    },
    {
      id: "behind",
      title: "Behind on the config",
      value: formatNumber(devices.behind),
      note: "Their last heartbeat named an older config version than the one they should run",
      href: devicesAt(node, "behind"),
      tone: devices.behind ? "warn" : "ok",
    },
  ];
}

export interface AuditArea {
  id: string;
  label: string;
  count: number;
  actions: string[];
}

/** The counts per action grouped by the audit log's areas; an action no area names yet goes under Other. */
export function auditAreas(actions: Record<string, number>): AuditArea[] {
  const areas: AuditArea[] = [];
  const named = new Set<string>();
  for (const group of AUDIT_ACTION_GROUPS) {
    const present = group.actions.map((a) => a.action).filter((a) => actions[a]);
    present.forEach((a) => named.add(a));
    if (present.length) {
      areas.push({
        id: group.id,
        label: group.label,
        count: present.reduce((s, a) => s + (actions[a] ?? 0), 0),
        actions: present,
      });
    }
  }
  const other = Object.keys(actions).filter((a) => !named.has(a) && actions[a]);
  if (other.length) {
    areas.push({
      id: "other",
      label: "Other",
      count: other.reduce((s, a) => s + (actions[a] ?? 0), 0),
      actions: other,
    });
  }
  return areas;
}

const NO_FILTERS = { actions: [], actor: "", target: "", node: "", from: "", to: "", before: null };

function auditTiles(audit: NonNullable<Overview["audit"]>): Tile[] {
  const period = { ...NO_FILTERS, from: audit.from, to: audit.to };
  const areas = auditAreas(audit.actions);
  const chain = audit.chain ? chainStatus(audit.chain) : null;
  return [
    {
      id: "audit-entries",
      title: "Audit entries, last 7 days",
      value: formatNumber(audit.total),
      note: areas.length ? "By area:" : "Nothing was logged in your scope in these days",
      href: auditHref(period),
      tone: "neutral",
      links: areas.map((a) => ({
        label: `${a.label} ${formatNumber(a.count)}`,
        href: auditHref({ ...period, actions: a.actions }),
      })),
    },
    {
      id: "audit-chain",
      title: "Audit chain",
      value: chain ? (chain.ok ? "Intact" : "Broken") : "—",
      note: chain ? chain.text : "No entries in these days to check",
      href: auditHref(period),
      tone: chain ? (chain.ok ? "ok" : "err") : "neutral",
    },
  ];
}

/**
 * Evidence readiness (TEMPA-288): the report's sections a report made now could fill, the audit chain of the
 * last 7 days (the audit tiles' check) and when the report was last made. Opens the report.
 */
function evidenceTile(evidence: NonNullable<Overview["evidence"]>, chain: AuditRangeCheck | null): Tile {
  const missing = Object.entries(evidence.unavailable);
  const status = chain ? chainStatus(chain) : null;
  const notes = [
    status
      ? `Audit chain ${status.ok ? "intact" : "broken"} (last 7 days)`
      : "No audit entries in the last 7 days to check",
    evidence.last_report
      ? `Last made ${formatDateTime(evidence.last_report.at)} by ${evidence.last_report.by}`
      : "Not made yet",
  ];
  if (missing.length) {
    const named = missing.map(([s, why]) => `${SECTION_TITLES[s as EvidenceSectionName] ?? s} (${why})`);
    notes.push(`Not available now: ${named.join(", ")}`);
  }
  return {
    id: "evidence-readiness",
    title: "Evidence readiness",
    value: `${formatNumber(evidence.sections - missing.length)} of ${formatNumber(evidence.sections)} sections`,
    note: notes.join(". "),
    href: EVIDENCE_HREF,
    tone: status && !status.ok ? "err" : missing.length || !evidence.last_report ? "warn" : "ok",
  };
}

/** The tile groups the viewer's roles act on, in the order of the page. */
export function overviewTiles(overview: Overview, node?: string): TileGroup[] {
  const groups: TileGroup[] = [];
  const team = [
    ...(overview.team ? teamTiles(overview.team, node) : []),
    ...(overview.devices ? deviceTiles(overview.devices, node) : []),
  ];
  if (team.length)
    groups.push({ id: "team", title: node ? "Adoption and devices" : "Your teams", tiles: team });
  const decide: Tile[] = [];
  if (overview.join_requests) {
    const pending = overview.join_requests.pending;
    decide.push({
      id: "join-requests",
      title: "Join requests",
      value: formatNumber(pending),
      note: "People who signed in with an address at one of your domains and wait for a role",
      href: "/people#join-requests",
      tone: pending ? "warn" : "ok",
    });
  }
  if (overview.exception_requests) {
    const open = overview.exception_requests.open;
    decide.push({
      id: "exception-requests",
      title: "Exception requests",
      value: formatNumber(open),
      note: "Developers who ask for an exception from a call Tempa denied",
      href: EXCEPTIONS_HREF,
      tone: open ? "warn" : "ok",
    });
  }
  if (decide.length) groups.push({ id: "admin", title: "To decide", tiles: decide });
  if (overview.evidence) {
    const tile = evidenceTile(overview.evidence, overview.audit?.chain ?? null);
    groups.push({ id: "evidence", title: "Evidence", tiles: [tile] });
  }
  if (overview.audit) groups.push({ id: "audit", title: "Audit log", tiles: auditTiles(overview.audit) });
  if (overview.licence)
    groups.push({ id: "licence", title: "Licence", tiles: [licenceTile(overview.licence)] });
  return groups;
}

const LICENCE_VALUE: Record<OverviewLicence["state"], string> = {
  none: "No licence",
  invalid: "Not valid",
  not_yet_valid: "Not valid yet",
  valid: "Valid",
  grace: "Expired, in grace",
  expired: "Expired, read-only",
};

/**
 * The installation's licence for enterprise modules (TEMPA-323), for platform owners: the notice from 30 days
 * before it expires, or what it covers.
 */
export function licenceTile(licence: OverviewLicence): Tile {
  const modules = Object.entries(licence.modules).map(([id, state]) => `${id} (${state.replace("_", "-")})`);
  const covers = [
    licence.customer ? `For ${licence.customer}` : null,
    licence.expires ? `until ${licence.expires.slice(0, 10)}` : null,
    modules.length ? `modules: ${modules.join(", ")}` : null,
  ].filter(Boolean);
  const tone: TileTone =
    licence.state === "expired" || licence.state === "invalid"
      ? "err"
      : licence.notice || licence.state !== "valid"
        ? "warn"
        : "ok";
  return {
    id: "licence",
    title: "Enterprise licence",
    value: LICENCE_VALUE[licence.state],
    note: licence.notice ?? (covers.join(", ") || "No module needs a licence"),
    href: SETTINGS_HREF,
    tone,
  };
}

/** Fleet's `?filter=` from the URL: the stale devices or the ones behind on the config; anything else is none. */
export function fleetFilter(value: string | undefined): FleetFilter | undefined {
  return value === "stale" || value === "behind" ? value : undefined;
}

export const FLEET_FILTER_LABEL: Record<FleetFilter, string> = {
  stale: "Only the stale devices: no heartbeat within the stale window.",
  behind: "Only the devices behind on the config: their last heartbeat named an older version.",
};

/**
 * Where the viewer's default team comes from, under the Default team card. Entra group bindings in the config
 * can name one; otherwise the first node a Tempa role was given on (an invite, a grant, a domain join) becomes
 * it. A Google, GitHub or e-mail sign-in has no groups, so only the second applies.
 */
export function defaultTeamNote(
  defaultNode: string | null,
  provider: LoginProviderName | null | undefined,
): string {
  if (!defaultNode) return "none yet: the first team you get a role on becomes it";
  if (provider === "entra") return "from your Entra groups, or the first team you got a role on";
  return "the first team you got a role on";
}
