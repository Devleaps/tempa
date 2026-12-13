/**
 * The asks report (#679): the tool calls Tempa asked developers about, per rule and command shape, how they answered
 * and which asks to turn into an allow or a deny. tempa-api counts and suggests (`GET /v1/guardrails/asks`); these pure
 * helpers word it, order it and write the CSV of the rows shown.
 */
import type { ConfigDraft, SampleResult } from "./api-types";

export type SuggestionKind = "allow" | "narrow_allow" | "deny" | "review";

export interface AskChange {
  setting: "policy_exceptions" | "permissions";
  /** policy_exceptions: the command it allows (`gh api:*`) and the policies it waives. */
  command?: string;
  waives?: string[];
  /** permissions: the deny rule (`Bash(git push:*)`). */
  deny?: string;
}

export interface AskSuggestion {
  kind: SuggestionKind;
  reason: string;
  guidance: string | null;
  /** What Draft this change adds; null where no config change can express it. */
  change: AskChange | null;
}

export interface AskRow {
  /** The rule: the policy ids that asked, sorted; `rule` joins them (`(none)` without any). */
  policies: string[];
  rule: string;
  /** `gh api`, `mcp:github:create_issue`, `Write path:home`; never the arguments. Empty from an older CLI. */
  command_shape: string;
  tool_name: string;
  asks: number;
  previous_asks: number;
  /** Change against the period before (0.5 = 50% more); null without asks then. */
  trend: number | null;
  approved: number;
  rejected: number;
  abandoned: number;
  pending: number;
  /** Approved of the approved, rejected and abandoned ones; null without any. */
  approval_rate: number | null;
  developers: number;
  approving_developers: number;
  teams: number;
  exception_requests: { open: number; ids: string[] };
  suggestions: AskSuggestion[];
}

export interface AsksReport {
  node: string;
  scopes: string[];
  from: string;
  to: string;
  previous_from: string;
  harness: string | null;
  answer_window_minutes: number;
  thresholds: {
    min_asks: number;
    allow_rate: number;
    min_developers: number;
    deny_rate: number;
    min_exception_requests: number;
  };
  rows: AskRow[];
}

export interface AskDraftRequest {
  kind: "allow" | "deny";
  policy_ids: string[];
  command_shape: string;
  tool_name: string;
  node: string;
  command?: string | null;
}

export interface AskDraftResult {
  draft: ConfigDraft;
  change: AskChange;
  tests: { samples: SampleResult[] };
}

export const SUGGESTION_LABELS: Record<SuggestionKind, string> = {
  allow: "Candidate allow",
  narrow_allow: "Candidate narrower allow",
  deny: "Candidate deny",
  review: "Worth a look",
};

/** The draft a suggestion makes: an allow (also a narrower one) or a deny; a review drafts nothing. */
export function draftKind(kind: SuggestionKind): "allow" | "deny" | null {
  if (kind === "allow" || kind === "narrow_allow") return "allow";
  return kind === "deny" ? "deny" : null;
}

/** What the change adds, in words. */
export function changeText(change: AskChange): string {
  if (change.setting === "policy_exceptions")
    return `a policy exception for ${change.command ?? "the command"} (waives ${(change.waives ?? []).join(", ")})`;
  return `a permission rule that denies ${change.deny ?? "the call"}`;
}

/** The shape as shown: an older CLI sent none. */
export function shapeText(shape: string): string {
  return shape || "(no shape: older CLI)";
}

export function percent(rate: number | null): string {
  return rate === null ? "—" : `${Math.round(rate * 100)}%`;
}

/** "+50%", "−20%", "new" without asks in the period before, "—" without asks at all. */
export function trendText(row: Pick<AskRow, "trend" | "asks" | "previous_asks">): string {
  if (row.trend === null) return row.asks > 0 && row.previous_asks === 0 ? "new" : "—";
  const pct = Math.round(row.trend * 100);
  return pct > 0 ? `+${pct}%` : pct < 0 ? `−${Math.abs(pct)}%` : "0%";
}

/** The request Draft this change sends for a suggestion of a row; null for one that drafts nothing. */
export function draftRequest(
  row: AskRow,
  suggestion: AskSuggestion,
  node: string,
  command?: string,
): AskDraftRequest | null {
  const kind = draftKind(suggestion.kind);
  if (!kind || !suggestion.change) return null;
  return {
    kind,
    policy_ids: row.policies,
    command_shape: row.command_shape,
    tool_name: row.tool_name,
    node,
    ...(kind === "allow" && command?.trim() ? { command: command.trim() } : {}),
  };
}

function csvCell(value: string | number | null): string {
  const text = value === null ? "" : String(value);
  return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

const CSV_HEADER = [
  "Rule",
  "Command shape",
  "Asks",
  "Previous period",
  "Approved",
  "Rejected",
  "Abandoned",
  "Pending",
  "Approval rate",
  "Developers",
  "Teams",
  "Open exception requests",
  "Suggestions",
];

/** The rows as shown, as CSV (the API gives the same with `format=csv`). */
export function asksCsv(rows: AskRow[]): string {
  const lines = rows.map((r) =>
    [
      r.rule,
      r.command_shape,
      r.asks,
      r.previous_asks,
      r.approved,
      r.rejected,
      r.abandoned,
      r.pending,
      r.approval_rate,
      r.developers,
      r.teams,
      r.exception_requests.open,
      r.suggestions.map((s) => s.kind).join(" "),
    ]
      .map(csvCell)
      .join(","),
  );
  return [CSV_HEADER.map(csvCell).join(","), ...lines].join("\n") + "\n";
}
