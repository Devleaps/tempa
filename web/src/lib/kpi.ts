/**
 * Shaping KPI rows for the dashboard. Rows are already team-grain from the API (no developer or device is
 * ever named); these helpers only total and pivot them for the visuals.
 */
import type { AccountKindRow, ActiveUseRow, EnrolmentRow, PolicyDecisionRow } from "./api-types";

/** Account kinds in a fixed order: the commercial ones first, then the ones Tempa cannot vouch for. */
export const ACCOUNT_KIND_ORDER = [
  "team_or_enterprise",
  "api_key",
  "cloud",
  "personal",
  "unknown",
  "unreported",
] as const;

export const ACCOUNT_KIND_LABEL: Record<string, string> = {
  team_or_enterprise: "Team or Enterprise",
  api_key: "API key",
  cloud: "Cloud provider",
  personal: "Personal",
  unknown: "Unknown",
  unreported: "Not reported",
};

export interface AccountKindTotal {
  kind: string;
  devices: number;
  attested: number;
}

/** Devices per account kind across the teams in view, in the fixed order; kinds with no device left out. */
export function accountKindTotals(rows: AccountKindRow[]): AccountKindTotal[] {
  const totals = new Map<string, AccountKindTotal>();
  for (const r of rows) {
    const t = totals.get(r.account_kind) ?? { kind: r.account_kind, devices: 0, attested: 0 };
    t.devices += r.devices;
    t.attested += r.attested;
    totals.set(r.account_kind, t);
  }
  const order = (k: string) => {
    const i = (ACCOUNT_KIND_ORDER as readonly string[]).indexOf(k);
    return i >= 0 ? i : ACCOUNT_KIND_ORDER.length;
  };
  return [...totals.values()].sort((a, b) => order(a.kind) - order(b.kind) || a.kind.localeCompare(b.kind));
}

export const DECISION_ORDER = ["allow", "ask", "deny", "guidance", "defer"] as const;

export function rate(part: number, whole: number): number | null {
  return whole > 0 ? part / whole : null;
}

export function enrolmentTotals(rows: EnrolmentRow[]): EnrolmentRow {
  const developers = rows.reduce((s, r) => s + r.developers, 0);
  const enrolled = rows.reduce((s, r) => s + r.enrolled, 0);
  const inSync = rows.reduce((s, r) => s + r.in_sync, 0);
  return {
    team: "All teams",
    developers,
    enrolled,
    in_sync: inSync,
    enrolment_rate: rate(enrolled, developers),
    compliance_rate: rate(inSync, enrolled),
  };
}

export interface WeekTotal {
  week: string;
  active_developers: number;
  sessions: number;
  developers: number;
  active_rate: number | null;
}

/**
 * Per week across the teams in view. `developers` is the known developers of the teams in view (the same
 * for every week), so the share is active / known even for teams with no session that week.
 */
export function activeUseByWeek(rows: ActiveUseRow[]): WeekTotal[] {
  const known = new Map<string, number>();
  for (const r of rows) known.set(r.team, r.developers);
  const developers = [...known.values()].reduce((s, n) => s + n, 0);
  const weeks = new Map<string, { active: number; sessions: number }>();
  for (const r of rows) {
    const w = weeks.get(r.week) ?? { active: 0, sessions: 0 };
    w.active += r.active_developers;
    w.sessions += r.sessions;
    weeks.set(r.week, w);
  }
  return [...weeks.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([week, w]) => ({
      week,
      active_developers: w.active,
      sessions: w.sessions,
      developers,
      active_rate: rate(w.active, developers),
    }));
}

export interface PolicyTotal {
  policy: string;
  total: number;
  /** Count per decision, in DECISION_ORDER, then any other decision seen. */
  byDecision: { decision: string; count: number }[];
}

/** Per policy across the teams in view, largest first. */
export function decisionsByPolicy(rows: PolicyDecisionRow[]): PolicyTotal[] {
  const seen = new Set<string>(DECISION_ORDER);
  rows.forEach((r) => seen.add(r.decision));
  const decisions = [...seen];
  const policies = new Map<string, Map<string, number>>();
  for (const r of rows) {
    const p = policies.get(r.policy) ?? new Map<string, number>();
    p.set(r.decision, (p.get(r.decision) ?? 0) + r.decisions);
    policies.set(r.policy, p);
  }
  return [...policies.entries()]
    .map(([policy, counts]) => {
      const byDecision = decisions
        .map((decision) => ({ decision, count: counts.get(decision) ?? 0 }))
        .filter((d) => d.count > 0);
      return { policy, total: byDecision.reduce((s, d) => s + d.count, 0), byDecision };
    })
    .sort((a, b) => b.total - a.total || a.policy.localeCompare(b.policy));
}

/** The decisions present in the data, in the fixed order (so a colour always means the same decision). */
export function decisionsPresent(rows: PolicyDecisionRow[]): string[] {
  const present = new Set(rows.map((r) => r.decision));
  const known: string[] = DECISION_ORDER.filter((d) => present.has(d));
  const other = [...present].filter((d) => !(DECISION_ORDER as readonly string[]).includes(d)).sort();
  return [...known, ...other];
}

/** Categorical slot (1-based) for a decision: fixed per decision, never by rank. */
export function decisionSlot(decision: string): number {
  const i = (DECISION_ORDER as readonly string[]).indexOf(decision);
  return i >= 0 ? i + 1 : 6;
}
