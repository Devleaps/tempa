import { ApiError, createApiClient } from "./api";
import type { SigninTokens } from "./api-types";
import { apiUrl } from "./env";
import type { TokenResult } from "./oidc";
import { canonicalOrigin } from "./origin";

/**
 * Google, GitHub and OIDC sign-in (TEMPA-062, TEMPA-336). tempa-api runs the provider's login and is the session authority:
 * this app starts it with its own state and PKCE pair, gets a short-lived login code back at
 * `/api/auth/provider/callback`, and redeems it server-side (`POST /v1/auth/token`, with the verifier) for a
 * Tempa user access token and refresh token, which the session keeps like the Entra ones (`via: "tempa"`).
 */

export const LOGIN_PROVIDERS = ["google", "github", "oidc", "email"] as const;
export type LoginProviderId = (typeof LOGIN_PROVIDERS)[number];

export function isLoginProvider(value: unknown): value is LoginProviderId {
  return typeof value === "string" && (LOGIN_PROVIDERS as readonly string[]).includes(value);
}

/**
 * The logins a signup can start with (TEMPA-105): these, and Microsoft through tempa-api (`entra`), which
 * this app otherwise signs in itself.
 */
export type StartProviderId = LoginProviderId | "entra";

export function isStartProvider(value: unknown, signup: boolean): value is StartProviderId {
  return isLoginProvider(value) || (signup && value === "entra");
}

/**
 * How the browser goes on to tempa-api's start. Google and GitHub: 303, a GET that redirects to the provider.
 * The e-mail sign-in (TEMPA-063): 307, so the browser posts the form again, with its `email` field, to
 * tempa-api (`POST /v1/auth/email/start`); the address never lands in a URL or an access log.
 */
export function startStatus(provider: StartProviderId): 303 | 307 {
  return provider === "email" ? 307 : 303;
}

/**
 * tempa-api's public address, for sending the browser there. In the clusters tempa-api serves `/v1/` on
 * tempa-web's own host, so it defaults to TEMPA_WEB_URL; local development sets TEMPA_WEB_API_PUBLIC_URL
 * (for example http://127.0.0.1:8000).
 */
export function apiPublicUrl(env: NodeJS.ProcessEnv = process.env): string | null {
  const explicit = env.TEMPA_WEB_API_PUBLIC_URL;
  if (explicit) return explicit.replace(/\/+$/, "");
  return canonicalOrigin(env);
}

export interface StartParams {
  state: string;
  challenge: string;
  /** A tenant asked for on the login page (`/login?tenant=`). */
  tenant?: string | null;
  /** The invite token kept for /invite: the invite's tenant is the one to enter. */
  invite?: string | null;
  /** The person came to create an organisation (TEMPA-105): tempa-api's tenant lifecycle takes over then. */
  signup?: boolean;
}

/** Where the browser goes to sign in with `provider` through tempa-api. */
export function startUrl(base: string, provider: StartProviderId, params: StartParams): string {
  const url = new URL(`${base}/v1/auth/${provider}/start`);
  url.searchParams.set("state", params.state);
  url.searchParams.set("code_challenge", params.challenge);
  if (params.tenant) url.searchParams.set("tenant", params.tenant);
  if (params.invite) url.searchParams.set("invite", params.invite);
  if (params.signup) url.searchParams.set("signup", "1");
  return url.toString();
}

const EXPIRY_SKEW_SECONDS = 60;

/** tempa-api's token answer as the session needs it (the same shape as an Entra sign-in's). */
export function toTempaTokens(
  json: SigninTokens,
  now: number = Date.now(),
): TokenResult & Pick<SigninTokens, "tenant" | "accepted"> & { sessionEndsAt?: number } {
  return {
    accessToken: json.access_token,
    refreshToken: json.refresh_token,
    expiresAt: now + Math.max(0, json.expires_in - EXPIRY_SKEW_SECONDS) * 1000,
    identity: { sub: json.user.id, name: json.user.name ?? json.user.email, email: json.user.email },
    tenant: json.tenant,
    accepted: json.accepted ?? [],
    // When the sign-in ends (the tenant's login policy, TEMPA-067); an older tempa-api does not say.
    ...(typeof json.session_expires_at === "number" ? { sessionEndsAt: json.session_expires_at * 1000 } : {}),
  };
}

function client(fetchImpl?: typeof fetch) {
  return createApiClient({ baseUrl: apiUrl(), ...(fetchImpl ? { fetch: fetchImpl } : {}) });
}

/** Redeem the login code tempa-api sent back, with this sign-in's PKCE verifier. */
export async function redeemLoginCode(code: string, verifier: string, fetchImpl?: typeof fetch) {
  return toTempaTokens(
    await client(fetchImpl).signinToken({ grant_type: "authorization_code", code, code_verifier: verifier }),
  );
}

type RefreshedTokens = ReturnType<typeof toTempaTokens> | null;

/** The refreshes under way in this process, by refresh token. */
const refreshing = new Map<string, Promise<RefreshedTokens>>();

/**
 * A fresh access token, or null when tempa-api refuses (the sign-in ended, the user or tenant is gone).
 *
 * A refresh token rotates and works once, and a tab that comes back after the access token ran out sends
 * several requests with the same one. They share one refresh here; requests that land on another replica, or
 * just after it finished, are covered by tempa-api's grace window (`TEMPA_REFRESH_GRACE_SECONDS`).
 */
export function refreshTempaToken(refreshToken: string, fetchImpl?: typeof fetch): Promise<RefreshedTokens> {
  const underWay = refreshing.get(refreshToken);
  if (underWay) return underWay;
  const started = client(fetchImpl)
    .signinToken({ grant_type: "refresh_token", refresh_token: refreshToken })
    .then(
      (tokens): RefreshedTokens => toTempaTokens(tokens),
      () => null,
    )
    .finally(() => refreshing.delete(refreshToken));
  refreshing.set(refreshToken, started);
  return started;
}

/**
 * Why tempa-api sent the sign-in back without a code, as the login page's error code: `cancelled` and
 * `failed` become `provider_cancelled` and `provider_failed`, the tenant reasons stay as they are, and
 * anything unexpected is `provider_failed`. A refusal a module explains on its own page never comes here (the
 * callback sends it there, `loginErrorPage`).
 */
export function loginError(reason: string | null): string {
  switch (reason) {
    case "cancelled":
    case "failed":
      return `provider_${reason}`;
    case "no_organisation":
    case "not_a_member":
    case "suspended":
    case "conflict":
    case "provider_not_allowed":
    case "mfa_required":
    case "join_pending": // not admitted yet (TEMPA-216): a domain join waiting for approval, or declined
    case "join_denied":
    case "link_required": // a new login with the address of an existing account (TEMPA-212)
      return reason;
    default:
      return "provider_failed";
  }
}

/** The error code for a failed redemption of the login code. */
export function redeemError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 0) return "api_unreachable";
    if (err.status === 403) return "suspended";
  }
  return "exchange_failed";
}
