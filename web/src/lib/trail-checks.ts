/**
 * The decision trail check on pull requests (docs/trail-check.md): types for tempa-api's `/v1/trail-checks`, and
 * the words the pages use. Pure.
 */
import { formatDateTime } from "./format";

export type CheckValue = "block" | "warn" | "off";
export type CheckState = "pending" | "passed" | "failed" | "off";
export type CommitOutcome = "trail" | "declared" | "arriving" | "incomplete" | "missing";
export type DeclarationKind = "no_agent" | "trail_missing";
type Tone = "ok" | "warn" | "err" | "neutral";

export interface CheckResult {
  head_sha: string;
  state: CheckState;
  description: string;
  value: CheckValue;
  /** The node whose setting applied. */
  set_by: string | null;
  created_at: string;
}

export interface TrailCheck {
  id: string;
  repo: string;
  pr_number: number;
  pr_url: string;
  base: string | null;
  node: string;
  status: "open" | "merged" | "abandoned" | "off";
  head_sha: string | null;
  commit_count: number;
  truncated: boolean;
  bypassed: boolean | null;
  closed_at: string | null;
  checked_at: string;
  result: CheckResult | null;
}

export interface Declaration {
  id: string;
  kind: DeclarationKind;
  reason: string;
  commits: string[];
  created_by: string;
  created_at: string;
}

export interface CheckedCommit {
  sha: string;
  outcome: CommitOutcome;
  declaration: string | null;
}

export interface TrailCheckDetail extends TrailCheck {
  commits: CheckedCommit[];
  declarations: Declaration[];
  history: CheckResult[];
}

export interface CheckedRepo {
  repo: string;
  node: string;
  value: CheckValue;
  set_by: string | null;
  default_branch: string | null;
  /** Whether the Git host requires the status on the default branch; null: not known. */
  required: boolean | null;
  /** `block` is set, but the host completes a pull request without the status. */
  not_enforced: boolean;
}

export interface TrailCheckList {
  checks: TrailCheck[];
  total: number;
  repos: CheckedRepo[];
}

export interface DeclarationBody {
  kind: DeclarationKind;
  reason: string;
  commits: string[];
}

export interface GitConnection {
  id: string;
  kind: "azure_devops";
  organization: string;
  enabled: boolean;
  secret_name: string;
  has_secret: boolean;
  failures: number;
  last_error: string | null;
  last_success_at: string | null;
  updated_by: string;
  updated_at: string;
}

export interface GitConnectionList {
  connections: GitConnection[];
  interval_seconds: number;
  webhook_path: string;
}

export interface GitConnectionBody {
  kind: "azure_devops";
  organization: string;
  enabled: boolean;
}

interface Label {
  label: string;
  tone: Tone;
}

export const STATES: Record<CheckState, Label> = {
  passed: { label: "passed", tone: "ok" },
  pending: { label: "waiting", tone: "warn" },
  failed: { label: "failed", tone: "err" },
  off: { label: "off", tone: "neutral" },
};

export const OUTCOMES: Record<CommitOutcome, Label & { help: string }> = {
  trail: { label: "trail", tone: "ok", help: "The agent session that made it is recorded." },
  declared: { label: "declared", tone: "ok", help: "A person accounted for it." },
  arriving: {
    label: "on its way",
    tone: "warn",
    help: "Its trail may still arrive: the developer's machine uploads it after the agent's turn.",
  },
  incomplete: {
    label: "incomplete",
    tone: "err",
    help: "A session is linked, but part of its trail is missing.",
  },
  missing: { label: "missing", tone: "err", help: "No session is linked to it and nobody declared it." },
};

export const KINDS: Record<DeclarationKind, { label: string; help: string }> = {
  no_agent: { label: "Made without an agent", help: "Say what the commit is, such as a fix by hand." },
  trail_missing: {
    label: "Made with an agent, without a trail",
    help: "Say why there is no trail, and how the change came about.",
  },
};

export const VALUES: Record<CheckValue, string> = {
  block: "block: fails the check",
  warn: "warn: passes, and names the commit",
  off: "off: no check",
};

export const STATUSES: Record<TrailCheck["status"], string> = {
  open: "open",
  merged: "merged",
  abandoned: "abandoned",
  off: "no longer checked",
};

/** A passed check that is only a warning about something must not look like a clean one. */
export function resultLabel(result: CheckResult | null): Label {
  if (!result) return { label: "not checked yet", tone: "neutral" };
  if (result.state === "passed" && result.description.startsWith("Warning only."))
    return { label: "warning", tone: "warn" };
  return STATES[result.state];
}

/** The commits a declaration would help: not accounted for, or still on their way. */
export function declarable(commits: readonly CheckedCommit[]): CheckedCommit[] {
  return commits.filter((c) => c.outcome !== "trail" && c.outcome !== "declared");
}

/** What to send, or what is wrong; tempa-api checks it again. */
export function declarationFromForm(form: {
  kind: DeclarationKind | null;
  reason: string;
  commits: readonly string[];
}): DeclarationBody | { error: string } {
  if (!form.commits.length) return { error: "Choose at least one commit." };
  if (!form.kind) return { error: "Choose whether an agent made it." };
  const reason = form.reason.trim();
  if (reason.length < 5) return { error: "Give a reason of at least 5 characters." };
  if (reason.length > 1000) return { error: "The reason is at most 1000 characters." };
  return { kind: form.kind, reason, commits: [...form.commits] };
}

/** Whether the host holds a merge up for the status. */
export function enforcement(repo: CheckedRepo): Label {
  if (repo.value === "off") return { label: "—", tone: "neutral" };
  if (repo.not_enforced) return { label: "not required: block is not enforced", tone: "err" };
  if (repo.required === null) return { label: "not known", tone: "neutral" };
  return repo.required ? { label: "required", tone: "ok" } : { label: "not required", tone: "neutral" };
}

/** The organisation's name as typed, or what is wrong with it. */
export function connectionFromForm(
  form: { organization: string; token: string; enabled: boolean },
  stored: boolean,
): { body: GitConnectionBody; token: string | null } | { error: string } {
  const organization = form.organization.trim().toLowerCase();
  if (!/^[a-z0-9][a-z0-9-]{0,49}$/.test(organization))
    return { error: "Fill in the organisation's name only: example for https://dev.azure.com/example." };
  const token = form.token.trim();
  if (!token && !stored) return { error: "Fill in a token: none is stored for this organisation." };
  if (/\s/.test(token)) return { error: "A token has no spaces." };
  return { body: { kind: "azure_devops", organization, enabled: form.enabled }, token: token || null };
}

export function connectionStatus(c: GitConnection, interval: number): Label & { detail: string } {
  if (!c.enabled) return { label: "Paused", tone: "warn", detail: "No pull request is checked." };
  if (!c.has_secret)
    return { label: "Token missing", tone: "err", detail: `The secret ${c.secret_name} is not stored.` };
  if (c.failures > 0)
    return {
      label: "Failing",
      tone: "err",
      detail: c.last_error ?? "The last look failed without a reason.",
    };
  if (interval <= 0)
    return {
      label: "Not running",
      tone: "warn",
      detail: "The installation turned the check off (TEMPA_TRAIL_CHECK_SECONDS is 0). Ask your operator.",
    };
  if (!c.last_success_at) return { label: "Waiting", tone: "neutral", detail: "Not looked at yet." };
  return { label: "Working", tone: "ok", detail: `Last look ${formatDateTime(c.last_success_at)}.` };
}

export const checkHref = (id: string): string => `/checks/${encodeURIComponent(id)}`;
