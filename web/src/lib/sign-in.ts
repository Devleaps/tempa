import "server-only";

import type { NextResponse } from "next/server";
import { ApiError, createApiClient } from "./api";
import type { Me } from "./api-types";
import { apiUrl } from "./env";
import {
  ACCESS_TOKEN_COOKIE,
  LEGACY_AUTH_COOKIES,
  OIDC_COOKIES,
  REFRESH_TOKEN_COOKIE,
  SESSION_COOKIE,
  cookieOptions,
  encodeSession,
  encodeToken,
  expireCookie,
  sessionMaxAge,
  type Session,
} from "./session";

/**
 * Tell tempa-api about the sign-in (`POST /v1/auth/login`, once per sign-in: it lands in the audit log and
 * syncs the person's roles from their Entra groups). With `tenant` (`/login?tenant=`, TEMPA-113) the sign-in
 * enters that tenant, which tempa-api allows only for a member. Returns who they are, or the reason it failed.
 */
export async function recordLogin(
  accessToken: string,
  tenant?: string | null,
): Promise<{ me: Me } | { error: string }> {
  try {
    const client = createApiClient({ baseUrl: apiUrl(), token: accessToken, ...(tenant ? { tenant } : {}) });
    return { me: await client.login() };
  } catch (err) {
    return { error: loginError(err) };
  }
}

/**
 * Why `POST /v1/auth/login` failed, as a /login error code. `no_organisation`: a Microsoft sign-in from a
 * directory no tenant claims, by someone who belongs to no tenant yet (TEMPA-061); an invite still lets them in.
 * `not_a_member` and `suspended`: the tenant asked for with `/login?tenant=` (TEMPA-113).
 */
export function loginError(err: unknown): string {
  if (!(err instanceof ApiError)) return "api_login_failed";
  if (err.status === 0) return "api_unreachable";
  if (err.unauthorized) return "api_rejected";
  if (err.forbidden && /not part of a Tempa organisation/i.test(err.detail)) return "no_organisation";
  if (err.forbidden && /not a member of tenant/i.test(err.detail)) return "not_a_member";
  if (err.forbidden && /suspended|being deleted/i.test(err.detail)) return "suspended";
  // The tenant's login policy (TEMPA-067).
  if (err.forbidden && /does not allow signing in with/i.test(err.detail)) return "provider_not_allowed";
  if (err.forbidden && /requires multi-factor authentication/i.test(err.detail)) return "mfa_required";
  // Not admitted yet (TEMPA-216).
  if (err.forbidden && /waiting for an admin's approval/i.test(err.detail)) return "join_pending";
  if (err.forbidden && /request to join .* was declined/i.test(err.detail)) return "join_denied";
  // A new login with the address of an existing account (TEMPA-212), at any status.
  if (/belongs to an existing Tempa account/i.test(err.detail)) return "link_required";
  if (err.forbidden && /accept your invite/i.test(err.detail)) return "invite_pending";
  if (err.status === 400) return "not_a_member"; // a tenant id tempa-api does not accept
  return "api_login_failed";
}

/**
 * Where a fresh sign-in lands (TEMPA-113): a person without a tenant of their own who belongs to several
 * active tenants, and asked for none, first chooses one; everyone else goes on to `next`.
 */
export function landing(
  me: Pick<Me, "signin_tenant">,
  tenants: { status?: string }[] | null,
  next: string,
  requested: string | null,
): string {
  if (requested || me.signin_tenant !== null) return next;
  const active = (tenants ?? []).filter((t) => !t.status || t.status === "active");
  return active.length > 1 ? `/choose-tenant?next=${encodeURIComponent(next)}` : next;
}

export function setSessionCookies(
  response: NextResponse,
  session: Session,
  accessToken: string,
  refreshToken: string | null,
): NextResponse {
  const opts = cookieOptions(sessionMaxAge(session)); // the sign-in's end (TEMPA-067)
  response.cookies.set(SESSION_COOKIE, encodeSession(session), opts);
  response.cookies.set(ACCESS_TOKEN_COOKIE, encodeToken(accessToken), opts);
  if (refreshToken) response.cookies.set(REFRESH_TOKEN_COOKIE, encodeToken(refreshToken), opts);
  else expireCookie(response.cookies, REFRESH_TOKEN_COOKIE);
  for (const name of OIDC_COOKIES) expireCookie(response.cookies, name);
  // A fresh sign-in replaces whatever the names before TEMPA-230 still held.
  for (const [, legacy] of LEGACY_AUTH_COOKIES) expireCookie(response.cookies, legacy);
  return response;
}
