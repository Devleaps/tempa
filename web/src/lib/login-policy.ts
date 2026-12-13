/** A tenant's login policy (TEMPA-067): pure helpers for the Config page's card and its tests. */
import type { LoginPolicy, LoginProviderName } from "./api-types";

export const PROVIDERS: readonly LoginProviderName[] = ["entra", "google", "github", "oidc", "email"];

export const PROVIDER_LABELS: Record<LoginProviderName, string> = {
  entra: "Microsoft",
  google: "Google",
  github: "GitHub",
  oidc: "Single sign-on (OIDC)",
  email: "E-mail link",
};

/** What each login can prove about a second factor (docs/auth.md, "Login policy"). */
export const MFA_HELP: Record<LoginProviderName, string> = {
  entra: "proves MFA when Microsoft says so (amr, or an authentication context the installation trusts)",
  google: "proves MFA only when Google says so in the sign-in (amr)",
  github: "cannot prove MFA",
  oidc: "proves MFA only when the provider says so in the sign-in (amr)",
  email: "cannot prove MFA: the link is one factor",
};

export const CAN_PROVE_MFA: ReadonlySet<LoginProviderName> = new Set(["entra", "google", "oidc"]);

export const DEFAULT_POLICY: LoginPolicy = {
  allowed_providers: null,
  session_hours: 12,
  device_days: null,
  require_mfa: false,
};

/** What the form edits: strings for the number fields, as the inputs hold them. */
export interface PolicyForm {
  providers: Record<LoginProviderName, boolean>;
  sessionHours: string;
  /** Empty: devices keep their refresh token's own lifetime. */
  deviceDays: string;
  requireMfa: boolean;
}

export function toForm(policy: LoginPolicy): PolicyForm {
  const allowed = policy.allowed_providers;
  return {
    providers: Object.fromEntries(
      PROVIDERS.map((p) => [p, allowed === null || allowed.includes(p)]),
    ) as Record<LoginProviderName, boolean>,
    sessionHours: String(policy.session_hours),
    deviceDays: policy.device_days === null ? "" : String(policy.device_days),
    requireMfa: policy.require_mfa,
  };
}

function wholeNumber(value: string, min: number, max: number): number | null {
  const text = value.trim();
  if (!/^\d+$/.test(text)) return null;
  const n = Number(text);
  return n >= min && n <= max ? n : null;
}

/** The policy the form describes, or what is wrong with it. Every login ticked is sent as `null` (all). */
export function fromForm(form: PolicyForm): { policy: LoginPolicy } | { error: string } {
  const ticked = PROVIDERS.filter((p) => form.providers[p]);
  if (!ticked.length) return { error: "Allow at least one login." };
  const sessionHours = wholeNumber(form.sessionHours, 1, 24);
  if (sessionHours === null) return { error: "Session length: a whole number of hours from 1 to 24." };
  let deviceDays: number | null = null;
  if (form.deviceDays.trim()) {
    deviceDays = wholeNumber(form.deviceDays, 1, 90);
    if (deviceDays === null) return { error: "Device login: a whole number of days from 1 to 90, or empty." };
  }
  return {
    policy: {
      allowed_providers: ticked.length === PROVIDERS.length ? null : ticked,
      session_hours: sessionHours,
      device_days: deviceDays,
      require_mfa: form.requireMfa,
    },
  };
}

/** Logins the form allows that would still be refused because they cannot prove MFA. */
export function cannotProveMfa(form: PolicyForm): LoginProviderName[] {
  if (!form.requireMfa) return [];
  return PROVIDERS.filter((p) => form.providers[p] && !CAN_PROVE_MFA.has(p));
}

/** The policy in one line, for the card's read-only view. */
export function policySummary(policy: LoginPolicy): string {
  const logins =
    policy.allowed_providers === null
      ? "every login"
      : policy.allowed_providers.map((p) => PROVIDER_LABELS[p]).join(", ");
  const devices =
    policy.device_days === null
      ? "devices stay logged in while used"
      : `devices every ${policy.device_days} days`;
  const mfa = policy.require_mfa ? "MFA required" : "MFA not required";
  return `${logins}; sign in again every ${policy.session_hours} h, ${devices}; ${mfa}.`;
}
