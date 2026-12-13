/**
 * Coverage per harness (TEMPA-139): how Claude Code, Codex, Gemini CLI and Copilot carry each item of an effective
 * profile, as the API derives it from the capability matrices (docs/harnesses.md). Pure, so it is tested
 * without React.
 */
import type {
  CoverageHarness,
  CoverageItem,
  CoverageLevel,
  EffectiveCoverage,
  ItemCoverage,
} from "./api-types";

export const COVERAGE_INFO: Record<
  CoverageLevel,
  { label: string; tone: "ok" | "warn" | "err"; description: string }
> = {
  enforced: { label: "Enforced", tone: "ok", description: "The harness does it itself." },
  degraded: { label: "Degraded", tone: "warn", description: "Tempa gets close with a degrade rule." },
  advisory: { label: "Advisory", tone: "err", description: "The harness cannot enforce it." },
};

export const COVERAGE_LEVELS: readonly CoverageLevel[] = ["enforced", "degraded", "advisory"];

const FAIL_MODES: Record<CoverageHarness["fail_mode"], string> = {
  closed: "hooks fail closed",
  open: "hooks fail open",
  "open-on-timeout": "hooks fail open on a timeout",
};

export function failModeLabel(harness: CoverageHarness): string {
  return FAIL_MODES[harness.fail_mode] ?? harness.fail_mode;
}

function nameList(names: string[]): string {
  if (names.length < 2) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/**
 * What the profile's `fail_mode` does (TEMPA-294), and for closed the harnesses that still run a call when the
 * hook process itself does not answer; null when the API sent no fail mode.
 */
export function failModeNote(coverage: EffectiveCoverage): string | null {
  const mode = coverage.fail_mode;
  if (!mode) return null;
  if (mode.setting !== "closed")
    return (
      "Fail mode ask: Tempa asks about a tool call it cannot decide (a harness without ask denies it). " +
      "Set fail_mode to closed to deny it."
    );
  const base = "Fail mode closed: Tempa denies a tool call it cannot decide; read-only tools stay allowed.";
  const open = coverage.harnesses.filter((h) => mode.fails_open.includes(h.id));
  if (!open.length) return base;
  const names = open.map((h) => (h.fail_mode === "open-on-timeout" ? `${h.name} (on a timeout)` : h.name));
  const verb = open.length === 1 ? "runs" : "run";
  return `${base} When the hook process itself does not answer, ${nameList(names)} still ${verb} the call.`;
}

/** A cell's text: `enforced`, `degraded: <rule>` or `advisory`. */
export function coverageLabel(cell: ItemCoverage): string {
  return cell.level === "degraded" && cell.rule ? `degraded: ${cell.rule}` : cell.level;
}

/** A cell's hover text: the capability that decided it and the harness mechanism. */
export function coverageTitle(cell: ItemCoverage, rules: Record<string, string>): string {
  const rule = cell.rule ? ` ${rules[cell.rule] ?? cell.rule}` : "";
  return `${cell.capability}: ${cell.how}.${rule}`;
}

/** The coverage of one item of a profile section, when the API sent coverage. */
export function itemCoverage(
  coverage: EffectiveCoverage | undefined,
  section: string,
  name: string,
): CoverageItem | undefined {
  return coverage?.items.find((i) => i.section === section && i.name === name);
}

/** Items some harness does not enforce, in profile order: the rows worth showing. */
export function coverageGaps(coverage: EffectiveCoverage): CoverageItem[] {
  return coverage.items.filter((i) => Object.values(i.harnesses).some((c) => c.level !== "enforced"));
}

/** The harnesses on which an item is not enforced, for the line under an item. */
export function itemGaps(
  item: CoverageItem,
  harnesses: CoverageHarness[],
): { harness: CoverageHarness; cell: ItemCoverage }[] {
  return harnesses.flatMap((harness) => {
    const cell = item.harnesses[harness.id];
    return cell && cell.level !== "enforced" ? [{ harness, cell }] : [];
  });
}

/** The degrade rules the profile's coverage uses, with what each does. */
export function usedRules(coverage: EffectiveCoverage): { id: string; summary: string }[] {
  const ids = new Set<string>();
  for (const item of coverage.items) {
    for (const cell of Object.values(item.harnesses)) if (cell.rule) ids.add(cell.rule);
  }
  return [...ids].sort().map((id) => ({ id, summary: coverage.rules[id] ?? "" }));
}
