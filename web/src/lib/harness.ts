/**
 * Coding harnesses on the dashboard and the work board (TEMPA-127): labels, the URL filter, and the
 * per-harness totals of the `harness_use` KPI. Pure, so it is tested without React.
 */
import type { HarnessId, HarnessUseRow } from "./api-types";
import { formatCost } from "./work";

/** The harnesses in a fixed order (so a harness keeps its place), `unknown` last. */
export const HARNESS_ORDER: readonly HarnessId[] = [
  "claude-code",
  "codex",
  "gemini-cli",
  "copilot",
  "antigravity",
  "unknown",
];

const LABELS: Record<HarnessId, string> = {
  "claude-code": "Claude Code",
  codex: "Codex",
  "gemini-cli": "Gemini CLI",
  copilot: "GitHub Copilot",
  antigravity: "Antigravity",
  unknown: "Unknown",
};

export function harnessLabel(harness: string): string {
  return LABELS[harness as HarnessId] ?? harness;
}

/** A device's harness with its version ("Claude Code 2.1.3"), or "—" when it reported none. */
export function harnessVersionLabel(harness: string | null, version: string | null): string {
  if (!harness) return "—";
  return version ? `${harnessLabel(harness)} ${version}` : harnessLabel(harness);
}

export function harnessesLabel(harnesses: string[]): string {
  return harnesses.length ? harnesses.map(harnessLabel).join(", ") : "—";
}

/** The `harness` search parameter, when it names a harness the API filters on; otherwise every harness. */
export function harnessFilter(value: string | undefined): HarnessId | undefined {
  return (HARNESS_ORDER as readonly string[]).includes(value ?? "") ? (value as HarnessId) : undefined;
}

/**
 * Cost in the unit the harness reports: USD (Claude Code), AI units (GitHub Copilot), or "not reported".
 * A harness that reports no cost never shows 0: that would read as free.
 */
export function harnessCost(row: Pick<HarnessUseRow, "cost_usd" | "ai_units">): {
  text: string;
  reported: boolean;
} {
  if (row.cost_usd !== null) return { text: formatCost(row.cost_usd), reported: true };
  if (row.ai_units !== null) {
    const units = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 2 }).format(row.ai_units);
    return { text: `${units} AIU`, reported: true };
  }
  return { text: "not reported", reported: false };
}

/** Harnesses whose telemetry carries a cost in USD (the capability matrix's native telemetry, TEMPA-136). */
export const USD_HARNESSES: readonly string[] = ["claude-code"];

/**
 * The USD cost of a delivered item's sessions: "not reported" when none of its harnesses reports one, so a
 * Codex-only item does not read as free. Mixed items show the reported part.
 */
export function deliveredCost(row: { cost_usd: number; harnesses: string[] }): {
  text: string;
  reported: boolean;
} {
  const reports = !row.harnesses.length || row.harnesses.some((h) => USD_HARNESSES.includes(h));
  return reports
    ? { text: formatCost(row.cost_usd), reported: true }
    : { text: "not reported", reported: false };
}

export interface HarnessTotal {
  harness: string;
  teams: number;
  active_developers: number;
  sessions: number;
  tokens: number | null;
  cost_usd: number | null;
  ai_units: number | null;
  decisions: { allow: number; ask: number; deny: number };
}

/** A sum that stays null when no team reported the number. */
function addReported(total: number | null, value: number | null): number | null {
  if (value === null) return total;
  return (total ?? 0) + value;
}

/** Per harness across the teams in view, in HARNESS_ORDER, then any other harness by name. */
export function harnessTotals(rows: HarnessUseRow[]): HarnessTotal[] {
  const totals = new Map<string, HarnessTotal>();
  for (const r of rows) {
    const t = totals.get(r.harness) ?? {
      harness: r.harness,
      teams: 0,
      active_developers: 0,
      sessions: 0,
      tokens: null,
      cost_usd: null,
      ai_units: null,
      decisions: { allow: 0, ask: 0, deny: 0 },
    };
    t.teams += 1;
    t.active_developers += r.active_developers;
    t.sessions += r.sessions;
    t.tokens = addReported(t.tokens, r.tokens);
    t.cost_usd = addReported(t.cost_usd, r.cost_usd);
    t.ai_units = addReported(t.ai_units, r.ai_units);
    t.decisions = {
      allow: t.decisions.allow + r.decisions.allow,
      ask: t.decisions.ask + r.decisions.ask,
      deny: t.decisions.deny + r.decisions.deny,
    };
    totals.set(r.harness, t);
  }
  const order = (h: string) => {
    const i = (HARNESS_ORDER as readonly string[]).indexOf(h);
    return i >= 0 ? i : HARNESS_ORDER.length;
  };
  return [...totals.values()].sort(
    (a, b) => order(a.harness) - order(b.harness) || a.harness.localeCompare(b.harness),
  );
}
