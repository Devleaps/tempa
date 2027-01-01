/**
 * What the core's pages share with the evidence module (TEMPA-324): a node's data settings and the decision
 * trail's state (the Privacy page, TEMPA-292), and the names of the evidence report's sections (the overview's
 * evidence readiness, TEMPA-288). The report itself, its page and the DPIA starter are the module's
 * (modules/evidence/web).
 */

export interface EvidenceAccountPolicy {
  allowed_kinds: string[];
  on_violation: string;
  require_training_attestation: boolean;
}

/** One node's data settings as a developer there gets them (TEMPA-293). */
export interface EvidenceNodeData {
  node: string;
  path: string;
  kind: string;
  telemetry: boolean;
  prompts: boolean;
  tool_details: boolean;
  work_board: "team" | "named";
  approved_ref: string | null;
  account_policy: EvidenceAccountPolicy;
  /** Whether the node keeps a decision trail of its sessions (#678); off everywhere without the plan. */
  decision_trail?: boolean;
}

export interface DecisionTrailState {
  included: boolean;
  /** The plan that has it, when the tenant's does not. */
  needs_plan: string | null;
  /** How long the trail of a pull request, and of its sessions, is kept. */
  retention_days: number;
  /** How long a session without a pull request or a commit is kept. */
  unlinked_retention_days: number;
  trails: number;
  sessions: number;
}

/** The sections of the evidence report (TEMPA-134), in the report's order. */
export type EvidenceSectionName =
  "guardrails" | "decisions" | "coverage" | "people" | "changes" | "incidents" | "audit" | "data";

export const SECTION_TITLES: Record<EvidenceSectionName, string> = {
  guardrails: "Guardrails in force",
  decisions: "How Tempa's decisions split",
  coverage: "Coverage per coding harness",
  people: "Onboarding and attestations",
  changes: "Config changes and approvals",
  incidents: "Incidents of the Tempa service",
  audit: "Integrity of the audit log",
  data: "Data Tempa collects and keeps",
};
