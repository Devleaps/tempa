import { signValue, verifyValue } from "./cookie-signing";

/**
 * The signed-in person, as kept in the browser. Pure: cookie names, encoding and checks, no Next imports,
 * so the middleware, route handlers and tests share it.
 *
 * Four cookies, all httpOnly and signed: the session (identity + token expiry), the Entra access token the
 * API is called with, the refresh token, and nothing else. Tokens get their own cookies because an Entra
 * access token alone is 1.5 to 2.5 KB and the 4 KB cookie limit would not hold both in one.
 */

/**
 * A cookie's name: `__Host-` in production (TEMPA-230), so the browser keeps it only with `Secure`, `Path=/` and
 * no `Domain`, and another host under the same site cannot plant or overwrite it. Plain names in development,
 * where the app runs on plain http.
 */
export function cookieName(
  base: string,
  production: boolean = process.env.NODE_ENV === "production",
): string {
  return production ? `__Host-${base}` : base;
}

const SESSION_BASE = "tempa_session";
const ACCESS_TOKEN_BASE = "tempa_access_token";
const REFRESH_TOKEN_BASE = "tempa_refresh_token";
export const SESSION_COOKIE = cookieName(SESSION_BASE);
export const ACCESS_TOKEN_COOKIE = cookieName(ACCESS_TOKEN_BASE);
export const REFRESH_TOKEN_COOKIE = cookieName(REFRESH_TOKEN_BASE);

/**
 * The auth cookies' names before TEMPA-230, still read for one release so nobody is signed out by the rename:
 * the middleware takes such a cookie over when the new one is absent (`adoptLegacyCookies`). Already signed,
 * so a planted one is as worthless as before. Remove after the release that follows TEMPA-230.
 */
export const LEGACY_AUTH_COOKIES: readonly (readonly [current: string, legacy: string])[] = (
  [
    [SESSION_COOKIE, SESSION_BASE],
    [ACCESS_TOKEN_COOKIE, ACCESS_TOKEN_BASE],
    [REFRESH_TOKEN_COOKIE, REFRESH_TOKEN_BASE],
  ] as const
).filter(([current, legacy]) => current !== legacy);

/** Every name an auth cookie may have, the legacy ones included: what signing out clears. */
export const AUTH_COOKIES: readonly string[] = [
  SESSION_COOKIE,
  ACCESS_TOKEN_COOKIE,
  REFRESH_TOKEN_COOKIE,
  ...LEGACY_AUTH_COOKIES.map(([, legacy]) => legacy),
];

/**
 * Transient cookies that carry the OIDC flow across the Entra redirect. Their values are signed (TEMPA-230):
 * `encodeFlowValue` / `decodeFlowValue`.
 */
export const OIDC_STATE_COOKIE = cookieName("tempa_oidc_state");
export const OIDC_VERIFIER_COOKIE = cookieName("tempa_oidc_verifier");
export const OIDC_NEXT_COOKIE = cookieName("tempa_oidc_next");
/** The nonce sent to Entra, required back in the id_token (TEMPA-236). */
export const OIDC_NONCE_COOKIE = cookieName("tempa_oidc_nonce");
/** The tenant asked for with `/login?tenant=` (TEMPA-113), signed, carried across the Entra round trip. */
export const OIDC_TENANT_COOKIE = cookieName("tempa_oidc_tenant");
export const OIDC_COOKIES = [
  OIDC_STATE_COOKIE,
  OIDC_VERIFIER_COOKIE,
  OIDC_NEXT_COOKIE,
  OIDC_TENANT_COOKIE,
  OIDC_NONCE_COOKIE,
] as const;

/** How long a sign-in lasts before the person signs in again (the refresh token keeps it alive until then). */
export const SESSION_MAX_AGE_SECONDS = 60 * 60 * 12;

export interface Session {
  sub: string;
  name: string;
  email: string;
  /** Epoch ms after which the access token must be refreshed before use. */
  accessExpiresAt: number;
  /**
   * "entra" for a Microsoft sign-in, "tempa" for a Google or GitHub sign-in whose tokens tempa-api issued
   * (TEMPA-062), "dev" for TEMPA_WEB_DEV_TOKEN (never in production).
   */
  via: "entra" | "tempa" | "dev";
  /**
   * The tenant chosen in the switcher (TEMPA-066), sent to tempa-api as `X-Tempa-Tenant` on every call; the
   * API checks the person belongs to it. Absent: the tenant the sign-in belongs to.
   */
  tenant?: string;
  /**
   * Epoch ms when the sign-in ends (TEMPA-067): the tenant's login policy `session_hours` after it began. The
   * cookies expire then and the middleware sends the person to the login page, however often the tokens were
   * renewed. Absent (a session from before): the cookies' rolling SESSION_MAX_AGE_SECONDS.
   */
  endsAt?: number;
}

/** The end of a sign-in that begins `now` and lasts `hours` (the tenant's `session_hours` from tempa-api). */
export function sessionEnd(hours: number | undefined, now: number = Date.now()): number {
  const h = typeof hours === "number" && hours > 0 ? hours : SESSION_MAX_AGE_SECONDS / 3600;
  return now + h * 3600 * 1000;
}

/** Whether the sign-in is over (TEMPA-067). */
export function sessionEnded(session: Session, now: number = Date.now()): boolean {
  return session.endsAt !== undefined && now >= session.endsAt;
}

/** How long the cookies may still live, in seconds: until the sign-in ends, else the rolling default. */
export function sessionMaxAge(session: Session, now: number = Date.now()): number {
  if (session.endsAt === undefined) return SESSION_MAX_AGE_SECONDS;
  return Math.max(0, Math.floor((session.endsAt - now) / 1000));
}

/** What a tenant id looks like (the API refuses anything else with 400). */
export function isTenantId(value: unknown): value is string {
  return typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(value);
}

/** The session working in `tenant`, or in the sign-in's own tenant when `tenant` is empty. */
export function withTenant(session: Session, tenant: string | null | undefined): Session {
  const next: Session = { ...session };
  delete next.tenant;
  return isTenantId(tenant) ? { ...next, tenant } : next;
}

/**
 * The tenant the session carries after tempa-api answered `POST /v1/auth/login` (TEMPA-066, TEMPA-113):
 * nothing when the request works in the tenant the sign-in itself belongs to, else the tenant it works in. A
 * login without a tenant of its own (`signin_tenant` null: a directory no tenant claims) always names it.
 */
export function sessionTenant(me: { tenant: string; signin_tenant?: string | null }): string | null {
  return me.signin_tenant && me.tenant === me.signin_tenant ? null : me.tenant;
}

/** The `/login?tenant=` choice, signed for its cookie; anything that is not a tenant id is dropped. */
export function encodeLoginTenant(tenant: unknown, secret?: string): string | null {
  return isTenantId(tenant) ? signValue(tenant, secret) : null;
}

/** The tenant from a cookie this app signed, or null. */
export function decodeLoginTenant(value: string | undefined | null, secret?: string): string | null {
  const tenant = verifyValue(value, secret);
  return isTenantId(tenant) ? tenant : null;
}

export function cookieOptions(maxAge: number = SESSION_MAX_AGE_SECONDS) {
  return {
    httpOnly: true as const,
    sameSite: "lax" as const,
    path: "/",
    secure: process.env.NODE_ENV === "production",
    maxAge,
  };
}

/** The part of Next's cookie jars these helpers use (no Next import here). */
export interface CookieWriter {
  set(name: string, value: string, options: ReturnType<typeof cookieOptions> & { expires?: Date }): unknown;
}

export interface CookieReader {
  get(name: string): { value: string } | undefined;
  has(name: string): boolean;
  set(name: string, value: string): unknown;
}

/**
 * Remove a cookie. Not `cookies.delete(name)`: that drops `Secure`, and a browser refuses any `Set-Cookie` for a
 * `__Host-` name without it (TEMPA-230), so the cookie would stay.
 */
export function expireCookie(cookies: CookieWriter, name: string): void {
  cookies.set(name, "", { ...cookieOptions(0), expires: new Date(0) });
}

/**
 * The legacy auth cookies (`LEGACY_AUTH_COOKIES`) taken over into the request under their new names, when the
 * new one is absent, so everything after the middleware reads only the new names. Returns the names taken over.
 */
export function adoptLegacyCookies(
  cookies: CookieReader,
  pairs: readonly (readonly [current: string, legacy: string])[] = LEGACY_AUTH_COOKIES,
): string[] {
  const adopted: string[] = [];
  for (const [current, legacy] of pairs) {
    const value = cookies.get(legacy)?.value;
    if (cookies.has(current) || !value) continue;
    cookies.set(current, value);
    adopted.push(current);
  }
  return adopted;
}

/** A value of the OIDC flow (state, verifier, nonce, target) for its cookie, signed (TEMPA-230). */
export function encodeFlowValue(value: string, secret?: string): string {
  return signValue(value, secret);
}

/** The value from a flow cookie this app signed, or null: a planted or edited cookie counts as absent. */
export function decodeFlowValue(value: string | undefined | null, secret?: string): string | null {
  return verifyValue(value, secret);
}

export function encodeSession(session: Session, secret?: string): string {
  return signValue(Buffer.from(JSON.stringify(session), "utf8").toString("base64url"), secret);
}

/** The session when the cookie is signed and well formed, else null. */
export function decodeSession(value: string | undefined | null, secret?: string): Session | null {
  const payload = verifyValue(value, secret);
  if (!payload) return null;
  try {
    const parsed: unknown = JSON.parse(Buffer.from(payload, "base64url").toString("utf8"));
    if (typeof parsed !== "object" || parsed === null) return null;
    const r = parsed as Record<string, unknown>;
    if (typeof r.sub !== "string" || typeof r.email !== "string" || typeof r.accessExpiresAt !== "number") {
      return null;
    }
    return {
      sub: r.sub,
      name: typeof r.name === "string" ? r.name : r.email,
      email: r.email,
      accessExpiresAt: r.accessExpiresAt,
      via: r.via === "dev" || r.via === "tempa" ? r.via : "entra",
      ...(isTenantId(r.tenant) ? { tenant: r.tenant } : {}),
      ...(typeof r.endsAt === "number" && Number.isFinite(r.endsAt) ? { endsAt: r.endsAt } : {}),
    };
  } catch {
    return null;
  }
}

/** Tokens are stored signed too, so only values this app wrote are ever sent to the API. */
export function encodeToken(token: string, secret?: string): string {
  return signValue(token, secret);
}

export function decodeToken(value: string | undefined | null, secret?: string): string | null {
  return verifyValue(value, secret);
}

export function accessTokenExpired(session: Session, now: number = Date.now()): boolean {
  return now >= session.accessExpiresAt;
}

/** A stand-in origin to resolve a post-login target against: whatever leaves it is another site. */
const NEXT_BASE = "https://next.invalid";

/** C0 controls, DEL and backslash: the URL parser drops tab, LF and CR and reads `\` as `/` (TEMPA-217). */
function unsafeNext(next: string): boolean {
  for (let i = 0; i < next.length; i++) {
    const c = next.charCodeAt(i);
    if (c < 0x20 || c === 0x7f || c === 0x5c) return true;
  }
  return false;
}

/**
 * Restrict a post-login target to a same-origin path (no open redirect, TEMPA-217). The target is resolved
 * the way a browser and the sinks (`new URL(next, origin)`, a Location header) would, and kept only when it
 * stays on the origin; the result is the normalised path, query and fragment, never a `//host` reference.
 */
export function sanitizeNext(next: string | undefined | null): string {
  if (!next || !next.startsWith("/") || unsafeNext(next)) return "/";
  let url: URL;
  try {
    url = new URL(next, NEXT_BASE);
  } catch {
    return "/";
  }
  if (url.origin !== NEXT_BASE) return "/";
  const path = `${url.pathname}${url.search}${url.hash}`;
  if (path.startsWith("//") || path.startsWith("/login") || path.startsWith("/api/auth")) return "/";
  return path;
}
