import { NextResponse, type NextRequest } from "next/server";
import { INVITE_COOKIE, inviteFromCookie } from "@/lib/invite";
import { verifyIdToken } from "@/lib/id-token";
import { adminConsentOutcome, exchangeCode, oidcConfig } from "@/lib/oidc";
import { requestOrigin } from "@/lib/origin";
import { createApiClient } from "@/lib/api";
import type { Me, MyTenant } from "@/lib/api-types";
import { apiUrl } from "@/lib/env";
import {
  OIDC_COOKIES,
  OIDC_NEXT_COOKIE,
  OIDC_NONCE_COOKIE,
  OIDC_STATE_COOKIE,
  OIDC_TENANT_COOKIE,
  OIDC_VERIFIER_COOKIE,
  decodeFlowValue,
  decodeLoginTenant,
  expireCookie,
  sanitizeNext,
  sessionEnd,
  sessionTenant,
} from "@/lib/session";
import { landing, recordLogin, setSessionCookies } from "@/lib/sign-in";

/**
 * Entra sends the browser back here. Check the state, trade the code (PKCE verifier + client secret) for
 * tokens, record the sign-in with tempa-api, then keep the session in signed httpOnly cookies.
 */
export async function GET(request: NextRequest) {
  const origin = requestOrigin(request);
  const fail = (reason: string) => {
    const url = new URL("/login", origin);
    url.searchParams.set("error", reason);
    const response = NextResponse.redirect(url, 303);
    for (const name of OIDC_COOKIES) expireCookie(response.cookies, name);
    return response;
  };

  const cfg = oidcConfig();
  if (!cfg) return fail("not_configured");
  const params = request.nextUrl.searchParams;
  // Back from an admin consent link (TEMPA-061, the operator console's consent links): nobody signed in.
  const consent = adminConsentOutcome(params);
  if (consent === "consented") {
    const url = new URL("/login", origin);
    url.searchParams.set("consented", "1");
    return NextResponse.redirect(url, 303);
  }
  if (consent) return fail(consent);
  if (params.get("error")) return fail("entra_refused");

  const code = params.get("code");
  const state = params.get("state");
  const expected = decodeFlowValue(request.cookies.get(OIDC_STATE_COOKIE)?.value);
  const verifier = decodeFlowValue(request.cookies.get(OIDC_VERIFIER_COOKIE)?.value);
  const nonce = decodeFlowValue(request.cookies.get(OIDC_NONCE_COOKIE)?.value);
  if (!code || !state || !expected || state !== expected || !verifier || !nonce) return fail("invalid_state");
  const next = sanitizeNext(decodeFlowValue(request.cookies.get(OIDC_NEXT_COOKIE)?.value));

  let tokens;
  try {
    tokens = await exchangeCode(cfg, { code, verifier });
  } catch {
    return fail("exchange_failed");
  }
  // Who signed in comes from the verified id_token (TEMPA-236): signature, issuer, audience, expiry and this
  // sign-in's nonce. The access token is for tempa-api, which verifies it on every call.
  let identity;
  try {
    identity = await verifyIdToken(cfg, tokens.idToken, nonce);
  } catch (err) {
    console.warn(`entra sign-in refused: ${err instanceof Error ? err.message : String(err)}`);
    return fail("id_token_invalid");
  }
  if (identity.sub !== tokens.identity.sub) return fail("id_token_invalid");
  // The tenant asked for with /login?tenant= (TEMPA-113): tempa-api enters it only for a member.
  const requested = decodeLoginTenant(request.cookies.get(OIDC_TENANT_COOKIE)?.value);
  const login = await recordLogin(tokens.accessToken, requested);
  const invited = inviteFromCookie(request.cookies.get(INVITE_COOKIE)?.value) !== null;
  if ("error" in login) {
    // Someone from a directory no tenant claims, with an invite (TEMPA-061): keep the sign-in and accept the
    // invite at /invite, which signs them in to the invite's tenant. Without an invite they get the message.
    if ((login.error !== "no_organisation" && login.error !== "invite_pending") || !invited)
      return fail(login.error);
  }
  const me = "me" in login ? login.me : null;
  const tenants =
    me && me.signin_tenant === null && !requested ? await myTenants(tokens.accessToken, me) : null;
  const target = me ? landing(me, tenants, next, requested) : "/invite";
  const tenant = me ? sessionTenant(me) : null;

  const response = NextResponse.redirect(new URL(target, origin), 303);
  return setSessionCookies(
    response,
    {
      sub: identity.sub,
      name: me?.name ?? identity.name,
      email: me?.email || identity.email,
      accessExpiresAt: tokens.expiresAt,
      via: "entra",
      ...(tenant ? { tenant } : {}),
      // The tenant's login policy (TEMPA-067): Entra renews its tokens, so the sign-in ends here.
      endsAt: sessionEnd(me?.session_hours),
    },
    tokens.accessToken,
    tokens.refreshToken,
  );
}

/** The person's tenants, to see whether they must choose one first; null when tempa-api cannot say. */
async function myTenants(token: string, me: Me): Promise<MyTenant[] | null> {
  try {
    return (await createApiClient({ baseUrl: apiUrl(), token, tenant: me.tenant }).myTenants()).tenants;
  } catch {
    return null;
  }
}
