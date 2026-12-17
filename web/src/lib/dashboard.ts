/**
 * The dashboard as a view model (TEMPA-274): the period and the one before it, the rates and their change,
 * and every KPI table as plain rows the page sorts, links and exports. Pure, so all of it is tested.
 *
 * Team is the lowest grain: a table only ever takes the columns named here from the API's team rows, so a
 * field the API might add later (or a name) never reaches the page or its CSV.
 */
import type {
  AccountKindRow,
  ActiveUseRow,
  EnrolmentRow,
  HarnessUseRow,
  PolicyDecisionRow,
} from "./api-types";
import { isoDay } from "./format";
import { harnessCost, harnessLabel } from "./harness";
import { ACCOUNT_KIND_LABEL, decisionSlot, decisionsPresent, rate } from "./kpi";
import { presets, workHref } from "./work";

// --- the period ------------------------------------------------------------------------------------------

export interface Period {
  /** First day, `YYYY-MM-DD`. */
  from: string;
  /** Last day, inclusive. */
  to: string;
}

export const DEFAULT_PRESET = "30d";

const DAY = 86_400_000;

function validDay(value: string | undefined): string | undefined {
  return value && /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(Date.parse(value)) ? value : undefined;
}

/** The period from the URL; without one the work board's "Last 30 days". */
export function dashboardPeriod(sp: { from?: string; to?: string }, today: Date): Period {
  const fallback = presets(today).find((p) => p.id === DEFAULT_PRESET)!;
  return { from: validDay(sp.from) ?? fallback.from, to: validDay(sp.to) ?? fallback.to };
}

/** Days in a period, both ends included (at least 1). */
export function periodDays(period: Period): number {
  return Math.max(1, Math.round((Date.parse(period.to) - Date.parse(period.from)) / DAY) + 1);
}

/** The period of the same length that ends the day before this one starts. */
export function previousPeriod(period: Period): Period {
  const days = periodDays(period);
  const start = Date.parse(period.from);
  return { from: isoDay(new Date(start - days * DAY)), to: isoDay(new Date(start - DAY)) };
}

/** "the previous 30 days", "the previous day". */
export function previousLabel(period: Period): string {
  const days = periodDays(period);
  return days === 1 ? "the previous day" : `the previous ${days} days`;
}

/** Calendar weeks (Monday first) the period touches: active use counts per such week. */
export function weeksIn(period: Period): number {
  const monday = (day: string) => {
    const d = new Date(`${day}T00:00:00Z`);
    return d.getTime() - ((d.getUTCDay() + 6) % 7) * DAY;
  };
  return Math.max(1, Math.round((monday(period.to) - monday(period.from)) / (7 * DAY)) + 1);
}

export interface DashboardQuery extends Period {
  node?: string;
  harness?: string;
}

/** The dashboard's own URL for a node, period and harness: what the presets link to, so the URL keeps it. */
export function dashboardHref(q: DashboardQuery): string {
  const search = new URLSearchParams({
    ...(q.node ? { node: q.node } : {}),
    from: q.from,
    to: q.to,
    ...(q.harness ? { harness: q.harness } : {}),
  });
  return `/insights?${search}`;
}

export interface DashboardPreset extends Period {
  id: string;
  label: string;
  href: string;
  active: boolean;
}

/** The work board's presets, as links that keep the node and harness. */
export function dashboardPresets(q: DashboardQuery, today: Date): DashboardPreset[] {
  return presets(today).map((p) => ({
    id: p.id,
    label: p.label,
    from: p.from,
    to: p.to,
    href: dashboardHref({ ...q, from: p.from, to: p.to }),
    active: p.from === q.from && p.to === q.to,
  }));
}

// --- where a number leads ---------------------------------------------------------------------------------

export function nodeHref(team: string): string {
  return `/teams/${encodeURIComponent(team)}`;
}

export function fleetHref(team: string): string {
  return `/devices?${new URLSearchParams({ node: team })}`;
}

/** The work board for a team and period; with a policy, the kanban of the items where that policy decided. */
export function workBoardHref(q: Period & { node: string; policy?: string }): string {
  return workHref({ ...q, ...(q.policy ? { view: "kanban" as const } : {}) });
}

// --- rates and their change -------------------------------------------------------------------------------

/** The change of a rate in percentage points, rounded to one decimal; null when either side is unknown. */
export function rateDelta(current: number | null, previous: number | null): number | null {
  if (current === null || previous === null) return null;
  return Math.round((current - previous) * 1000) / 10;
}

/** "+4 pts", "-2.5 pts", "no change", or "no earlier data". */
export function deltaText(delta: number | null): string {
  if (delta === null) return "no earlier data";
  if (delta === 0) return "no change";
  return `${delta > 0 ? "+" : ""}${delta} pts`;
}

export interface ActiveShare {
  /** Active developers per week, on average over the weeks of the period. */
  perWeek: number;
  known: number;
  rate: number | null;
}

/**
 * The share of known developers active in an average week of the period, for the teams in `known` (team →
 * known developers; teams without a session count as 0 active). A week without any session counts as 0 too.
 */
export function activeShare(rows: ActiveUseRow[], known: Map<string, number>, weeks: number): ActiveShare {
  const developers = [...known.values()].reduce((s, n) => s + n, 0);
  const active = rows.filter((r) => known.has(r.team)).reduce((s, r) => s + r.active_developers, 0);
  const perWeek = weeks > 0 ? active / weeks : 0;
  return { perWeek, known: developers, rate: rate(perWeek, developers) };
}

/** Known developers per team: from enrolment (every team in scope), else from the active-use rows. */
export function knownDevelopers(
  enrolment: EnrolmentRow[] | null,
  active: ActiveUseRow[],
): Map<string, number> {
  const known = new Map<string, number>();
  if (enrolment) for (const r of enrolment) known.set(r.team, r.developers);
  for (const r of active) if (!known.has(r.team)) known.set(r.team, r.developers);
  return known;
}

export interface DecisionRates {
  total: number;
  ask: number;
  deny: number;
  askRate: number | null;
  denyRate: number | null;
}

/** How often Tempa asked or denied, of all its decisions in the rows. */
export function decisionRates(rows: PolicyDecisionRow[]): DecisionRates {
  const count = (d: string) => rows.filter((r) => r.decision === d).reduce((s, r) => s + r.decisions, 0);
  const total = rows.reduce((s, r) => s + r.decisions, 0);
  const ask = count("ask");
  const deny = count("deny");
  return { total, ask, deny, askRate: rate(ask, total), denyRate: rate(deny, total) };
}

// --- tables -----------------------------------------------------------------------------------------------

export type CellKind = "team" | "text" | "mono" | "badge" | "number" | "rate" | "delta";

export interface TableColumn {
  key: string;
  label: string;
  kind: CellKind;
  /** A one-line explanation, as the header's tooltip. */
  title?: string;
  /** A categorical colour swatch in the header (a decision). */
  slot?: number;
}

export type CellValue = string | number | null;

export interface TableCell {
  /** What the column sorts on and, unless `csv` says otherwise, what the CSV holds. */
  value: CellValue;
  /** What the page shows, when it is not the value itself. */
  text?: string;
  csv?: CellValue;
  href?: string;
  /** Further links next to the cell (a team's Fleet and Work board). */
  links?: { label: string; href: string }[];
}

export interface TableRow {
  id: string;
  cells: Record<string, TableCell>;
}

export interface TableSort {
  key: string;
  dir: "asc" | "desc";
}

export interface KpiTable {
  id: string;
  label: string;
  /** The CSV's file name, without the extension. */
  filename: string;
  columns: TableColumn[];
  rows: TableRow[];
  sort: TableSort;
}

function teamCell(team: string, period: Period): TableCell {
  return {
    value: team,
    href: nodeHref(team),
    links: [
      { label: "Devices", href: fleetHref(team) },
      { label: "Work", href: workBoardHref({ node: team, ...period }) },
    ],
  };
}

const NUMERIC: CellKind[] = ["number", "rate", "delta"];

function compare(a: CellValue, b: CellValue): number {
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b));
}

/** The rows in the chosen order; unknown values last either way, then by row id so the order is stable. */
export function sortRows(table: Pick<KpiTable, "rows">, sort: TableSort): TableRow[] {
  const sign = sort.dir === "asc" ? 1 : -1;
  return [...table.rows].sort((x, y) => {
    const a = x.cells[sort.key]?.value ?? null;
    const b = y.cells[sort.key]?.value ?? null;
    if (a === null || b === null) {
      if (a !== b) return a === null ? 1 : -1;
    } else {
      const c = compare(a, b);
      if (c) return c * sign;
    }
    return x.id.localeCompare(y.id);
  });
}

/** Clicking a header: the same column flips; another starts high to low for numbers, A to Z for text. */
export function nextSort(current: TableSort, column: TableColumn): TableSort {
  if (current.key === column.key) return { key: column.key, dir: current.dir === "asc" ? "desc" : "asc" };
  return { key: column.key, dir: NUMERIC.includes(column.kind) ? "desc" : "asc" };
}

function csvCell(value: CellValue | undefined): string {
  const text = value === null || value === undefined ? "" : String(value);
  return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** The rows as shown (same rows, same order) as CSV: one header row with the column labels. */
export function tableCsv(columns: TableColumn[], rows: TableRow[]): string {
  const lines = rows.map((r) =>
    columns
      .map((c) => {
        const cell = r.cells[c.key];
        return csvCell(cell?.csv !== undefined ? cell.csv : cell?.value);
      })
      .join(","),
  );
  return [columns.map((c) => csvCell(c.label)).join(","), ...lines].join("\n") + "\n";
}

const pct = (value: number | null): TableCell => ({ value });

export function enrolmentTable(rows: EnrolmentRow[], period: Period): KpiTable {
  return {
    id: "enrolment",
    label: "Enrolment per team",
    filename: "enrolment",
    columns: [
      { key: "team", label: "Team", kind: "team" },
      { key: "developers", label: "Developers", kind: "number", title: "Known developers of the team" },
      { key: "enrolled", label: "Enrolled", kind: "number", title: "With a device that checked in recently" },
      {
        key: "in_sync",
        label: "On the live config",
        kind: "number",
        title: "Enrolled developers whose device runs the live config version",
      },
      { key: "enrolment_rate", label: "Enrolment rate", kind: "rate" },
      { key: "live_rate", label: "On the live config rate", kind: "rate" },
    ],
    rows: rows.map((r) => ({
      id: r.team,
      cells: {
        team: teamCell(r.team, period),
        developers: { value: r.developers },
        enrolled: { value: r.enrolled },
        in_sync: { value: r.in_sync },
        enrolment_rate: pct(r.enrolment_rate),
        live_rate: pct(r.compliance_rate),
      },
    })),
    sort: { key: "team", dir: "asc" },
  };
}

export function accountKindsTable(rows: AccountKindRow[], period: Period): KpiTable {
  return {
    id: "account-kinds",
    label: "Claude account kinds per team",
    filename: "account-kinds",
    columns: [
      { key: "team", label: "Team", kind: "team" },
      { key: "kind", label: "Account kind", kind: "text" },
      { key: "devices", label: "Devices", kind: "number" },
      { key: "attested", label: "Attested training off", kind: "number" },
    ],
    rows: rows.map((r) => ({
      id: `${r.team}|${r.account_kind}`,
      cells: {
        team: teamCell(r.team, period),
        kind: { value: ACCOUNT_KIND_LABEL[r.account_kind] ?? r.account_kind },
        devices: { value: r.devices },
        attested: { value: r.attested },
      },
    })),
    sort: { key: "team", dir: "asc" },
  };
}

/** One row per team over the period: the average week, sessions, and the share against the previous period. */
export function activeUseTable(
  current: ActiveUseRow[],
  previous: ActiveUseRow[] | null,
  known: Map<string, number>,
  periods: { current: Period; previous: Period },
): KpiTable {
  const weeks = weeksIn(periods.current);
  const previousWeeks = weeksIn(periods.previous);
  const sessions = new Map<string, number>();
  for (const r of current) sessions.set(r.team, (sessions.get(r.team) ?? 0) + r.sessions);
  const rows = [...known.entries()].map(([team, developers]): TableRow => {
    const one = new Map([[team, developers]]);
    const now = activeShare(current, one, weeks);
    const before = previous ? activeShare(previous, one, previousWeeks) : null;
    const delta = before ? rateDelta(now.rate, before.rate) : null;
    return {
      id: team,
      cells: {
        team: teamCell(team, periods.current),
        developers: { value: developers },
        per_week: { value: Math.round(now.perWeek * 10) / 10 },
        sessions: { value: sessions.get(team) ?? 0 },
        share: pct(now.rate),
        delta: { value: delta, text: deltaText(delta) },
      },
    };
  });
  return {
    id: "active-use",
    label: "Active use per team",
    filename: "active-use",
    columns: [
      { key: "team", label: "Team", kind: "team" },
      { key: "developers", label: "Known developers", kind: "number" },
      {
        key: "per_week",
        label: "Active per week",
        kind: "number",
        title: "Developers with at least one session, in an average week of the period",
      },
      { key: "sessions", label: "Sessions", kind: "number" },
      { key: "share", label: "Share of known", kind: "rate" },
      {
        key: "delta",
        label: "Change in share",
        kind: "delta",
        title: `Percentage points against ${previousLabel(periods.current)}`,
      },
    ],
    rows,
    sort: { key: "team", dir: "asc" },
  };
}

/** Policy decisions pivoted: one row per team and policy, a column per decision; every count opens the work. */
export function policyTable(rows: PolicyDecisionRow[], period: Period): KpiTable {
  const decisions = decisionsPresent(rows);
  const grouped = new Map<string, { team: string; policy: string; counts: Map<string, number> }>();
  for (const r of rows) {
    const id = `${r.team}|${r.policy}`;
    const g = grouped.get(id) ?? { team: r.team, policy: r.policy, counts: new Map<string, number>() };
    g.counts.set(r.decision, (g.counts.get(r.decision) ?? 0) + r.decisions);
    grouped.set(id, g);
  }
  const count = (value: number, team: string, policy: string): TableCell =>
    value ? { value, href: workBoardHref({ node: team, policy, ...period }) } : { value };
  return {
    id: "policy-decisions",
    label: "Policy decisions per team and policy",
    filename: "policy-decisions",
    columns: [
      { key: "team", label: "Team", kind: "team" },
      { key: "policy", label: "Policy", kind: "mono" },
      ...decisions.map((d): TableColumn => ({
        key: `d:${d}`,
        label: d.charAt(0).toUpperCase() + d.slice(1),
        kind: "number",
        slot: decisionSlot(d),
      })),
      { key: "total", label: "Total", kind: "number" },
    ],
    rows: [...grouped.entries()].map(([id, g]) => {
      const total = [...g.counts.values()].reduce((s, n) => s + n, 0);
      const cells: Record<string, TableCell> = {
        team: teamCell(g.team, period),
        policy: { value: g.policy },
        total: count(total, g.team, g.policy),
      };
      for (const d of decisions) cells[`d:${d}`] = count(g.counts.get(d) ?? 0, g.team, g.policy);
      return { id, cells };
    }),
    sort: { key: "total", dir: "desc" },
  };
}

export function harnessTable(rows: HarnessUseRow[], period: Period): KpiTable {
  return {
    id: "harness-use",
    label: "Use per team and harness",
    filename: "harness-use",
    columns: [
      { key: "team", label: "Team", kind: "team" },
      { key: "harness", label: "Harness", kind: "badge" },
      { key: "active", label: "Active developers", kind: "number" },
      { key: "sessions", label: "Sessions", kind: "number" },
      { key: "allow", label: "Allow", kind: "number" },
      { key: "ask", label: "Ask", kind: "number" },
      { key: "deny", label: "Deny", kind: "number" },
      { key: "cost", label: "Cost", kind: "number", title: "In the unit the harness reports" },
    ],
    rows: rows.map((r) => {
      const cost = harnessCost(r);
      return {
        id: `${r.team}|${r.harness}`,
        cells: {
          team: teamCell(r.team, period),
          harness: { value: harnessLabel(r.harness) },
          active: { value: r.active_developers },
          sessions: { value: r.sessions },
          allow: { value: r.decisions.allow },
          ask: { value: r.decisions.ask },
          deny: { value: r.decisions.deny },
          cost: { value: r.cost_usd ?? r.ai_units, text: cost.text, csv: cost.text },
        },
      };
    }),
    sort: { key: "team", dir: "asc" },
  };
}
