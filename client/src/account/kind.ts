// Which kind of Claude account a session uses (TEMPA-132), from documented, non-secret signals only.
// Pure: the signals come in as arguments. See docs/spikes/claude-account-type.md for each signal's source and
// confidence. Never reads a credential store, and never the value of a variable that holds a secret.

export const ACCOUNT_KINDS = ["api_key", "cloud", "team_or_enterprise", "personal", "unknown"] as const;
export type AccountKind = (typeof ACCOUNT_KINDS)[number];

/** What the kind is based on; reported with the heartbeat so the fleet view can say why. */
export type AccountSignal =
  | "cloud_env"
  | "auth_status"
  | "gateway_token"
  | "api_key_env"
  | "managed_org"
  | "subscription"
  | "not_logged_in"
  | "no_signal"
  | "other_harness";

/** `claude auth status` → `authMethod`, as the CLI reference documents it. */
export const AUTH_METHODS = [
  "none",
  "claude.ai",
  "oauth_token",
  "api_key",
  "api_key_helper",
  "third_party",
] as const;
export type AuthMethod = (typeof AUTH_METHODS)[number];

/** Cloud providers: set to 1 or true, Claude Code uses the provider's credentials first. */
export const CLOUD_ENV = [
  "CLAUDE_CODE_USE_BEDROCK",
  "CLAUDE_CODE_USE_VERTEX",
  "CLAUDE_CODE_USE_FOUNDRY",
  "CLAUDE_CODE_USE_ANTHROPIC_AWS",
] as const;
/** Variables holding a credential: only whether they are set is ever read. */
export const SECRET_ENV = ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"] as const;
/** Every environment variable the classifier may look at. */
export const ACCOUNT_ENV: readonly string[] = [...CLOUD_ENV, ...SECRET_ENV];

/** The two keys of Claude Code's managed settings file Tempa reads, reduced to what it needs. */
export interface ManagedLogin {
  /** `forceLoginOrgUUID` names at least one organisation. */
  orgPinned: boolean;
  /** `forceLoginMethod`: claudeai, console or gateway. */
  method: string | null;
}

export interface AccountSignals {
  harness: string;
  env: Record<string, string | undefined>;
  /** `authMethod` from `claude auth status`; null when it gave no (known) answer. */
  authMethod: AuthMethod | null;
  managed: ManagedLogin | null;
}

export interface AccountClassification {
  kind: AccountKind;
  signal: AccountSignal;
}

function isSet(env: Record<string, string | undefined>, name: (typeof SECRET_ENV)[number]): boolean {
  return !!env[name];
}

function onCloud(env: Record<string, string | undefined>): boolean {
  return CLOUD_ENV.some((name) => /^(1|true)$/i.test(env[name] ?? ""));
}

function fromAuthStatus(method: AuthMethod, managed: ManagedLogin | null): AccountClassification {
  switch (method) {
    case "third_party":
      return { kind: "cloud", signal: "auth_status" };
    case "api_key":
    case "api_key_helper":
      return { kind: "api_key", signal: "auth_status" };
    case "none":
      return { kind: "unknown", signal: "not_logged_in" };
    case "claude.ai":
      // Managed settings pin claude.ai logins to the company's organisation; Claude Code refuses others.
      return managed?.orgPinned
        ? { kind: "team_or_enterprise", signal: "managed_org" }
        : { kind: "unknown", signal: "subscription" };
    case "oauth_token":
      // `claude setup-token` can mint a token in another organisation: the pin does not cover it.
      return { kind: "unknown", signal: "subscription" };
  }
}

function fromEnvironment(
  env: Record<string, string | undefined>,
  managed: ManagedLogin | null,
): AccountClassification {
  if (isSet(env, "ANTHROPIC_AUTH_TOKEN")) return { kind: "api_key", signal: "gateway_token" };
  if (isSet(env, "ANTHROPIC_API_KEY")) return { kind: "api_key", signal: "api_key_env" };
  if (isSet(env, "CLAUDE_CODE_OAUTH_TOKEN")) return { kind: "unknown", signal: "subscription" };
  if (managed?.orgPinned && managed.method === "claudeai")
    return { kind: "team_or_enterprise", signal: "managed_org" };
  return { kind: "unknown", signal: "no_signal" };
}

/**
 * The session's account kind. `personal` is never returned today: no documented signal tells a Pro or Max
 * plan from a Team or Enterprise seat, so an unpinned subscription login is `unknown` (signal `subscription`).
 */
export function classifyAccount(signals: AccountSignals): AccountClassification {
  if (signals.harness !== "claude-code") return { kind: "unknown", signal: "other_harness" };
  if (onCloud(signals.env)) return { kind: "cloud", signal: "cloud_env" };
  if (signals.authMethod) return fromAuthStatus(signals.authMethod, signals.managed);
  return fromEnvironment(signals.env, signals.managed);
}

/** `authMethod` from the JSON `claude auth status` prints; everything else in it is dropped unread. */
export function parseAuthStatus(stdout: string): AuthMethod | null {
  try {
    const method = (JSON.parse(stdout) as { authMethod?: unknown } | null)?.authMethod;
    return (AUTH_METHODS as readonly unknown[]).includes(method) ? (method as AuthMethod) : null;
  } catch {
    return null;
  }
}

/** The two login keys of a managed settings file's JSON; null when it is not a JSON object. */
export function parseManagedLogin(text: string): ManagedLogin | null {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return null;
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const { forceLoginOrgUUID: org, forceLoginMethod: method } = value as Record<string, unknown>;
  const pinned =
    (typeof org === "string" && org.trim() !== "") ||
    (Array.isArray(org) && org.some((o) => typeof o === "string" && o.trim() !== ""));
  return { orgPinned: pinned, method: typeof method === "string" ? method : null };
}

/** Claude Code's managed settings file, at the documented path per platform. */
export function managedSettingsPath(platform: NodeJS.Platform): string {
  if (platform === "darwin") return "/Library/Application Support/ClaudeCode/managed-settings.json";
  if (platform === "win32") return "C:\\Program Files\\ClaudeCode\\managed-settings.json";
  return "/etc/claude-code/managed-settings.json";
}

export function isAccountKind(value: unknown): value is AccountKind {
  return (ACCOUNT_KINDS as readonly unknown[]).includes(value);
}
