import { createHash, randomBytes } from "node:crypto";

/**
 * Microsoft Entra ID sign-in for tempa-web, as in Bridge's shell: a confidential client running the
 * authorization code flow with PKCE entirely server-side (route handlers). The access token is for the
 * tempa-api registration (`api://tempa/access_as_user`); tempa-api verifies it, this app only decodes its
 * claims for display.
 *
 * With `TEMPA_WEB_ENTRA_MULTI_TENANT=true` (TEMPA-061, Microsoft for any organisation) it signs in through the
 * `organizations` authority, so people of every work or school directory can sign in; tempa-api decides which
 * tenant they enter (docs/auth.md).
 */

export const DEFAULT_SCOPES = "api://tempa/access_as_user openid profile email offline_access";

/** Every work or school directory, no personal Microsoft accounts. */
export const MULTI_TENANT_AUTHORITY = "organizations";

export interface OidcConfig {
  tenantId: string;
  clientId: string;
  clientSecret: string;
  redirectUri: string;
  scopes: string;
  authorizeUrl: string;
  tokenUrl: string;
  /** Microsoft's signing keys for the id_token (TEMPA-236): the directory's own, or every directory's. */
  jwksUrl: string;
  /** Sign-in through the `organizations` authority instead of the installation's own directory. */
  multiTenant: boolean;
}

/** The OIDC config from the environment, or null when Entra is not configured. */
export function oidcConfig(env: NodeJS.ProcessEnv = process.env): OidcConfig | null {
  const tenantId = env.TEMPA_WEB_ENTRA_TENANT_ID ?? "";
  const clientId = env.TEMPA_WEB_ENTRA_CLIENT_ID ?? "";
  const clientSecret = env.TEMPA_WEB_ENTRA_CLIENT_SECRET ?? "";
  const base = (env.TEMPA_WEB_URL ?? "").replace(/\/+$/, "");
  const redirectUri = env.TEMPA_WEB_ENTRA_REDIRECT_URI || (base ? `${base}/api/auth/callback` : "");
  if (!tenantId || !clientId || !clientSecret || !redirectUri) return null;
  const multiTenant = (env.TEMPA_WEB_ENTRA_MULTI_TENANT ?? "").trim().toLowerCase() === "true";
  const authority = multiTenant ? MULTI_TENANT_AUTHORITY : tenantId;
  return {
    tenantId,
    clientId,
    clientSecret,
    redirectUri,
    scopes: env.TEMPA_WEB_ENTRA_SCOPES || DEFAULT_SCOPES,
    authorizeUrl: `https://login.microsoftonline.com/${authority}/oauth2/v2.0/authorize`,
    tokenUrl: `https://login.microsoftonline.com/${authority}/oauth2/v2.0/token`,
    jwksUrl: multiTenant
      ? "https://login.microsoftonline.com/common/discovery/v2.0/keys"
      : `https://login.microsoftonline.com/${tenantId}/discovery/v2.0/keys`,
    multiTenant,
  };
}

/**
 * Entra's answer to an admin consent link (TEMPA-061), which comes back to the sign-in callback without a
 * sign-in: `admin_consent=True` (and `tenant`), or an error. Null when the callback is an ordinary sign-in.
 */
export function adminConsentOutcome(params: URLSearchParams): "consented" | "consent_refused" | null {
  if (!params.has("admin_consent")) return null;
  return params.get("admin_consent") === "True" && !params.get("error") ? "consented" : "consent_refused";
}

export function newCodeVerifier(): string {
  return randomBytes(32).toString("base64url");
}

export function codeChallenge(verifier: string): string {
  return createHash("sha256").update(verifier).digest("base64url");
}

export function newState(): string {
  return randomBytes(16).toString("base64url");
}

/** The OIDC nonce (TEMPA-236): sent to Entra, kept in a cookie, and required back in the id_token. */
export function newNonce(): string {
  return randomBytes(16).toString("base64url");
}

/**
 * An Entra Conditional Access authentication context id (`c1` to `c25`), or null. tempa-api names the one its
 * operators' destructive actions need (TEMPA-173, `/login?step_up=c9`); anything else is ignored.
 */
export function stepUpContext(value: unknown): string | null {
  return typeof value === "string" && /^c([1-9]|1[0-9]|2[0-5])$/.test(value) ? value : null;
}

export function buildAuthorizeUrl(
  cfg: OidcConfig,
  params: { state: string; challenge: string; nonce: string; stepUp?: string | null },
): string {
  const url = new URL(cfg.authorizeUrl);
  const query = new URLSearchParams({
    client_id: cfg.clientId,
    response_type: "code",
    response_mode: "query",
    redirect_uri: cfg.redirectUri,
    scope: cfg.scopes,
    state: params.state,
    nonce: params.nonce,
    code_challenge: params.challenge,
    code_challenge_method: "S256",
  });
  const stepUp = stepUpContext(params.stepUp);
  if (stepUp) {
    // A step-up (TEMPA-173): Entra applies that context's Conditional Access policy, with a fresh sign-in,
    // and puts the context in the access token's `acrs`.
    query.set("claims", JSON.stringify({ access_token: { acrs: { essential: true, value: stepUp } } }));
    query.set("prompt", "login");
  }
  url.search = query.toString();
  return url.toString();
}

export interface Identity {
  sub: string;
  name: string;
  email: string;
}

export interface TokenResult {
  accessToken: string;
  refreshToken: string | null;
  /** Epoch ms, with a minute of headroom, after which the access token is refreshed before use. */
  expiresAt: number;
  identity: Identity;
}

const EXPIRY_SKEW_SECONDS = 60;

/** The JWT's claims, without verifying it (tempa-api verifies; this app got it straight from Entra). */
export function decodeJwtClaims(token: string): Record<string, unknown> {
  const part = token.split(".")[1];
  if (!part) throw new Error("not a JWT");
  const claims: unknown = JSON.parse(Buffer.from(part, "base64url").toString("utf8"));
  if (typeof claims !== "object" || claims === null) throw new Error("JWT claims are not an object");
  return claims as Record<string, unknown>;
}

function pick(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

export function identityFromClaims(claims: Record<string, unknown>): Identity {
  const email = pick(claims.preferred_username) ?? pick(claims.upn) ?? pick(claims.email) ?? "";
  return {
    sub: pick(claims.oid) ?? pick(claims.sub) ?? "",
    name: pick(claims.name) ?? email,
    email,
  };
}

export function toTokenResult(
  json: { access_token?: unknown; refresh_token?: unknown; expires_in?: unknown },
  now: number = Date.now(),
): TokenResult {
  if (typeof json.access_token !== "string" || !json.access_token) {
    throw new Error("no access_token in the token response");
  }
  const lifetime = typeof json.expires_in === "number" ? json.expires_in : 300;
  return {
    accessToken: json.access_token,
    refreshToken: typeof json.refresh_token === "string" ? json.refresh_token : null,
    expiresAt: now + Math.max(0, lifetime - EXPIRY_SKEW_SECONDS) * 1000,
    identity: identityFromClaims(decodeJwtClaims(json.access_token)),
  };
}

async function tokenRequest(cfg: OidcConfig, fields: Record<string, string>): Promise<Response> {
  return fetch(cfg.tokenUrl, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      client_id: cfg.clientId,
      client_secret: cfg.clientSecret,
      scope: cfg.scopes,
      ...fields,
    }).toString(),
    cache: "no-store",
  });
}

/**
 * Trade the code for tokens. The id_token comes back unchecked: the callback verifies it (src/lib/id-token.ts,
 * TEMPA-236) before it trusts who signed in.
 */
export async function exchangeCode(
  cfg: OidcConfig,
  params: { code: string; verifier: string },
): Promise<TokenResult & { idToken: string | null }> {
  const res = await tokenRequest(cfg, {
    grant_type: "authorization_code",
    code: params.code,
    redirect_uri: cfg.redirectUri,
    code_verifier: params.verifier,
  });
  if (!res.ok) {
    throw new Error(`token exchange failed: ${res.status}`);
  }
  const json = (await res.json()) as Record<string, unknown>;
  return { ...toTokenResult(json), idToken: typeof json.id_token === "string" ? json.id_token : null };
}

/** A fresh access token, or null when Entra refuses (revoked, expired): the person signs in again. */
export async function refreshAccessToken(cfg: OidcConfig, refreshToken: string): Promise<TokenResult | null> {
  try {
    const res = await tokenRequest(cfg, { grant_type: "refresh_token", refresh_token: refreshToken });
    if (!res.ok) return null;
    return toTokenResult(await res.json());
  } catch {
    return null;
  }
}
