// The tenant's account policy (the `account_policy` setting, TEMPA-132) applied to a session's account kind.
// Pure: what to tell the developer at SessionStart, and whether tool calls ask or are denied.
import { docsLink } from "../config.js";
import type { Harness, Profile } from "../generated/index.js";
import type { AccountClassification, AccountKind } from "./kind.js";
import { ACCOUNT_KINDS, isAccountKind } from "./kind.js";

export type OnViolation = "inform" | "ask" | "block";

export interface AccountPolicy {
  allowed_kinds: AccountKind[];
  on_violation: OnViolation;
  require_training_attestation: boolean;
}

export const DEFAULT_ACCOUNT_POLICY: AccountPolicy = {
  allowed_kinds: [...ACCOUNT_KINDS],
  on_violation: "inform",
  require_training_attestation: false,
};

/** A developer's statement that model training is off for their Claude account (`tempa attest`). */
export interface Attestation {
  no_training: true;
  attested_at: string;
  cli_version: string;
}

/** Tempa's guidance on Claude accounts (why, the terms, how to switch), on the public docs (TEMPA-116). */
export const ACCOUNTS_GUIDE = docsLink("accounts");
/** Where a consumer account turns model training off. */
export const PRIVACY_CONTROLS = "https://claude.ai/settings/data-privacy-controls";

/** Kinds where a consumer account (and so the training setting) cannot be ruled out. */
const MAYBE_CONSUMER: readonly AccountKind[] = ["personal", "unknown"];

/** The profile's `account_policy`, with the default for anything it leaves out or gets wrong. */
export function accountPolicy(profile: Profile | undefined): AccountPolicy {
  const value = profile?.settings?.account_policy?.value as
    Partial<Record<keyof AccountPolicy, unknown>> | undefined;
  if (!value || typeof value !== "object") return DEFAULT_ACCOUNT_POLICY;
  const kinds = Array.isArray(value.allowed_kinds) ? value.allowed_kinds.filter(isAccountKind) : null;
  const onViolation = value.on_violation;
  return {
    allowed_kinds: kinds ?? DEFAULT_ACCOUNT_POLICY.allowed_kinds,
    on_violation:
      onViolation === "ask" || onViolation === "block" || onViolation === "inform" ? onViolation : "inform",
    require_training_attestation: value.require_training_attestation === true,
  };
}

export interface AccountCheck {
  /** The account kind is not one the tenant allows. */
  disallowed: boolean;
  /** The tenant requires a training attestation for this kind and the device has none. */
  attestationMissing: boolean;
  /** What tool calls do this session: ask once, deny every one, or nothing. */
  enforce: "ask" | "block" | null;
  /** For the model (additionalContext); null when all is well. */
  context: string | null;
  /** For the developer (systemMessage); null when all is well. */
  message: string | null;
}

const KIND_LABEL: Record<AccountKind, string> = {
  api_key: "an API key",
  cloud: "a cloud provider (Bedrock, Vertex AI or Foundry)",
  team_or_enterprise: "a Claude Team or Enterprise seat",
  personal: "a personal Claude subscription",
  unknown: "an account Tempa cannot identify",
};

function allowedList(policy: AccountPolicy): string {
  return (
    policy.allowed_kinds
      .filter((k) => k !== "unknown")
      .map((k) => KIND_LABEL[k])
      .join(", ") || "none"
  );
}

/** Where a GitHub Copilot user checks whether their code may be used for training. */
export const COPILOT_SETTINGS = "https://github.com/settings/copilot";

/** What the notice says about the account, in the words of the harness the session runs in. */
interface Wording {
  label(kind: AccountKind): string;
  /** After "which your company's Tempa policy does not allow", for a kind that may be a consumer account. */
  consumerNote: string;
  howToSwitch(policy: AccountPolicy): string;
  /** The subject of the attestation request ("your Claude account"). */
  account: string;
  /** "If you stay on <stay>:" when the kind is not allowed and the attestation is missing too. */
  stay: string;
  attest: string;
}

const CLAUDE_CODE_WORDING: Wording = {
  label: (kind) => KIND_LABEL[kind],
  consumerNote:
    " (a personal Claude account falls under Anthropic's consumer terms, which can use your code for training).",
  howToSwitch: (policy) =>
    `Your company allows: ${allowedList(policy)}. To switch in Claude Code, run /logout and /login with the ` +
    "company's Team or Enterprise seat, or set the API key or cloud provider your company gave you.",
  account: "your Claude account",
  stay: "a personal account",
  attest: `Turn model training off at ${PRIVACY_CONTROLS}, then run 'tempa attest --no-training' to record that.`,
};

/** In GitHub Copilot Tempa cannot see the account at all: every session is `unknown` (`other_harness`). */
const COPILOT_WORDING: Wording = {
  label: (kind) =>
    kind === "unknown" ? "GitHub Copilot, whose account Tempa cannot identify" : KIND_LABEL[kind],
  consumerNote: ".",
  howToSwitch: (policy) =>
    `Your company allows: ${allowedList(policy)}, which Tempa can only check in Claude Code. Use Claude Code ` +
    "with such an account, or ask your Tempa admin to allow accounts Tempa cannot identify.",
  account: "the GitHub Copilot account you code with",
  stay: "GitHub Copilot",
  attest:
    `Check at ${COPILOT_SETTINGS} (or with your company's Copilot admin) that your code is not used for ` +
    "model training, then run 'tempa attest --no-training' to record that.",
};

/** In Codex too every session is `unknown` (`other_harness`) (TEMPA-142). */
const CODEX_WORDING: Wording = {
  label: (kind) => (kind === "unknown" ? "Codex, whose account Tempa cannot identify" : KIND_LABEL[kind]),
  consumerNote: ".",
  howToSwitch: (policy) =>
    `Your company allows: ${allowedList(policy)}, which Tempa can only check in Claude Code. Use Claude Code ` +
    "with such an account, or ask your Tempa admin to allow accounts Tempa cannot identify.",
  account: "the OpenAI account you use Codex with",
  stay: "Codex",
  attest:
    "Check in your ChatGPT data controls (or with your company's OpenAI admin) that your code is not used for " +
    "model training, then run 'tempa attest --no-training' to record that.",
};

/** In the Gemini CLI too every session is `unknown` (`other_harness`) (TEMPA-152). */
const GEMINI_WORDING: Wording = {
  label: (kind) =>
    kind === "unknown" ? "Gemini CLI, whose account Tempa cannot identify" : KIND_LABEL[kind],
  consumerNote: ".",
  howToSwitch: (policy) =>
    `Your company allows: ${allowedList(policy)}, which Tempa can only check in Claude Code. Use Claude Code ` +
    "with such an account, or ask your Tempa admin to allow accounts Tempa cannot identify.",
  account: "the Google account or key you use the Gemini CLI with",
  stay: "the Gemini CLI",
  attest:
    "Check with your company's Google Cloud admin (Gemini Code Assist Standard or Enterprise, or a paid API or " +
    "Vertex key) that your code is not used for model training, then run 'tempa attest --no-training' to record that.",
};

/** In Antigravity too every session is `unknown` (`other_harness`) (TEMPA-178). */
const ANTIGRAVITY_WORDING: Wording = {
  label: (kind) =>
    kind === "unknown" ? "Antigravity, whose account Tempa cannot identify" : KIND_LABEL[kind],
  consumerNote: ".",
  howToSwitch: (policy) =>
    `Your company allows: ${allowedList(policy)}, which Tempa can only check in Claude Code. Use Claude Code ` +
    "with such an account, or ask your Tempa admin to allow accounts Tempa cannot identify.",
  account: "the Google account you use Antigravity with",
  stay: "Antigravity",
  attest:
    "Check that Antigravity's 'Enable Telemetry' setting is off (it always is for a Gemini Enterprise business " +
    "account, where your company's Google Cloud admin can confirm that your code is not used for model training), " +
    "then run 'tempa attest --no-training' to record that.",
};

function wordingFor(harness: Harness): Wording {
  if (harness === "copilot") return COPILOT_WORDING;
  if (harness === "codex") return CODEX_WORDING;
  if (harness === "gemini-cli") return GEMINI_WORDING;
  if (harness === "antigravity") return ANTIGRAVITY_WORDING;
  return CLAUDE_CODE_WORDING;
}

/** Apply the policy. A tenant with the default policy never sees a message. */
export function checkAccount(
  policy: AccountPolicy,
  account: AccountClassification,
  attestation: Attestation | null,
  harness: Harness = "claude-code",
): AccountCheck {
  const disallowed = !policy.allowed_kinds.includes(account.kind);
  const attestationMissing =
    policy.require_training_attestation && MAYBE_CONSUMER.includes(account.kind) && !attestation;
  if (!disallowed && !attestationMissing)
    return { disallowed, attestationMissing, enforce: null, context: null, message: null };

  const w = wordingFor(harness);
  const parts: string[] = [];
  if (disallowed) {
    parts.push(
      `this session uses ${w.label(account.kind)}, which your company's Tempa policy does not allow` +
        (MAYBE_CONSUMER.includes(account.kind) ? w.consumerNote : "."),
      w.howToSwitch(policy),
    );
  }
  if (attestationMissing) {
    parts.push(
      disallowed
        ? `If you stay on ${w.stay}: ${w.attest}`
        : `your company asks you to confirm that model training is off for ${w.account}. ${w.attest}`,
    );
  }
  const enforce = policy.on_violation === "inform" ? null : policy.on_violation;
  const consequence =
    enforce === "block"
      ? " Until then Tempa denies tool calls in this session."
      : enforce === "ask"
        ? " The first tool call in this session asks you to confirm."
        : "";
  const message = `Tempa: ${parts.join(" ")}${consequence} More: ${ACCOUNTS_GUIDE}`;
  const context =
    `Tempa account check: ${parts.join(" ")}${consequence} ` +
    "Tell the developer this before you start, and do not work around it.";
  return { disallowed, attestationMissing, enforce, context, message };
}

/** The reason on a tool call the account check denies or asks about. */
export function toolReason(check: AccountCheck): string {
  return (check.message ?? "Tempa: the account check failed").replace(/^Tempa: /, "Tempa (account policy): ");
}
