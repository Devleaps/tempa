/**
 * Pure helpers for the policy editor on a draft (TEMPA-087): names as tempa_config checks them, who uses a
 * bundle, issue markers per line, sample events from a shell command, and how to show a decision.
 */
import type {
  ConfigIssue,
  PolicyBundleSummary,
  PolicyFileKind,
  PolicyReference,
  PolicySample,
  SampleDecision,
  SampleExpect,
  SampleResult,
} from "./api-types";

const REGO_KEYWORDS = new Set([
  "as",
  "contains",
  "data",
  "default",
  "else",
  "every",
  "false",
  "if",
  "import",
  "in",
  "input",
  "not",
  "null",
  "package",
  "some",
  "true",
  "with",
]);

/** A bundle's name is its Rego package: lowercase letters, digits and underscores, starting with a letter. */
export function validBundleName(name: string): boolean {
  return (
    name.length <= 64 && /^[a-z][a-z0-9_]*$/.test(name) && !REGO_KEYWORDS.has(name) && !name.endsWith("_test")
  );
}

/** A file in a bundle's folder: `*.rego` (a test ends in `_test.rego`) or `samples.yaml`. */
export function validPolicyFile(file: string): boolean {
  if (file === "samples.yaml") return true;
  return (
    file.length <= 200 &&
    file.endsWith(".rego") &&
    file.split("/").every((segment) => /^[A-Za-z0-9_][A-Za-z0-9_.-]*$/.test(segment))
  );
}

export function policyFileKind(file: string): PolicyFileKind {
  if (file === "samples.yaml") return "samples";
  if (file.endsWith("_test.rego")) return "test";
  return file.endsWith(".rego") ? "rule" : "other";
}

export const FILE_KIND_LABEL: Record<PolicyFileKind, string> = {
  rule: "rules",
  test: "unit tests",
  samples: "sample events",
  other: "other",
};

/** "devleaps adds it, team-data removes it", or null when no node names it. */
export function bundleUsedBy(refs: PolicyReference[]): string | null {
  if (!refs.length) return null;
  return refs.map((r) => `${r.node} ${r.list === "remove" ? "removes" : "adds"} it`).join(", ");
}

/** The config's own bundles first, then the library packs', each by name. */
export function sortedBundles(bundles: PolicyBundleSummary[]): PolicyBundleSummary[] {
  return [...bundles].sort(
    (a, b) => Number(a.read_only) - Number(b.read_only) || a.name.localeCompare(b.name),
  );
}

export interface LineMarker {
  level: "error" | "warning";
  messages: string[];
}

/** The issues on a file, by line (an issue without a line goes on line 1); the worst level wins. */
export function lineMarkers(issues: ConfigIssue[], path: string): Map<number, LineMarker> {
  const markers = new Map<number, LineMarker>();
  for (const issue of issues) {
    if (issue.file !== path) continue;
    const line = issue.line && issue.line > 0 ? issue.line : 1;
    const level = issue.level === "warning" ? "warning" : "error";
    const marker = markers.get(line) ?? { level, messages: [] };
    if (level === "error") marker.level = "error";
    marker.messages.push(issue.message ?? "");
    markers.set(line, marker);
  }
  return markers;
}

/** How many lines a text has (a trailing newline does not start another). */
export function lineCount(text: string): number {
  if (!text) return 1;
  const lines = text.split("\n").length;
  return text.endsWith("\n") ? lines - 1 : lines;
}

/** A name for a new sample from its command, unique among `taken`. */
export function sampleName(command: string, taken: Iterable<string>): string {
  const used = new Set(taken);
  const base = command.trim().replace(/\s+/g, " ").slice(0, 60) || "sample";
  if (!used.has(base)) return base;
  for (let i = 2; ; i++) {
    const name = `${base} (${i})`;
    if (!used.has(name)) return name;
  }
}

/** A sample event for a shell command, with what it should get (when given). */
export function sampleFromCommand(
  command: string,
  taken: Iterable<string>,
  expect?: SampleExpect,
): PolicySample {
  const sample: PolicySample = { name: sampleName(command, taken), command: command.trim() };
  if (expect) sample.expect = expect;
  return sample;
}

/** The sample the run used, kept as the user's: a decision the draft gave becomes its expectation. */
export function sampleToSave(result: SampleResult): PolicySample {
  const sample = { ...result.sample };
  if (!sample.expect && !("error" in result.draft && result.draft.error)) {
    const decision = result.draft as { decision?: SampleExpect };
    if (decision.decision) sample.expect = decision.decision;
  }
  return sample;
}

export type DecisionTone = "ok" | "warn" | "err" | "neutral";

export const DECISION_TONE: Record<string, DecisionTone> = {
  allow: "ok",
  guidance: "ok",
  ask: "warn",
  deny: "err",
  defer: "neutral",
};

/** One side's decision in a line: "deny: Use uv (python_uv)", or its error. */
export function decisionText(decision: SampleDecision | null): string {
  if (!decision) return "not live";
  if ("error" in decision && decision.error) return decision.error;
  const d = decision as { decision: string; reason?: string | null; policy_ids?: string[] };
  const reason = d.reason ? `: ${d.reason}` : "";
  const ids = d.policy_ids?.length ? ` (${d.policy_ids.join(", ")})` : "";
  return `${d.decision}${reason}${ids}`;
}

export const STATUS_TONE: Record<SampleResult["status"], DecisionTone> = {
  passed: "ok",
  failed: "err",
  ran: "neutral",
  error: "warn",
};
