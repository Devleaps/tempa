import { NextResponse, type NextRequest } from "next/server";
import { INVITE_COOKIE, inviteFromCookie } from "@/lib/invite";
import { loginErrorPage } from "@/lib/module-slots";
import { requestOrigin } from "@/lib/origin";
import {
  OIDC_COOKIES,
  OIDC_NEXT_COOKIE,
  OIDC_STATE_COOKIE,
  OIDC_VERIFIER_COOKIE,
  decodeFlowValue,
  expireCookie,
  sanitizeNext,
  sessionEnd,
} from "@/lib/session";
import { recordLogin, setSessionCookies } from "@/lib/sign-in";
import { loginError, redeemError, redeemLoginCode } from "@/lib/tempa-login";

/**
 * tempa-api sends the browser back here after a Google or GitHub sign-in (TEMPA-062): a login code, or the
 * reason there is none. Check the state, redeem the code with this sign-in's PKCE verifier (server-side, the
 * browser never sees a token), record the sign-in, then keep the session in signed httpOnly cookies.
 */
export async function GET(request: NextRequest) {
  const origin = requestOrigin(request);
  const fail = (reason: string) => {
    // A refusal a module explains on a page of its own goes there (its `loginErrorPages` slot), any other to /login.
    const url = new URL(loginErrorPage(reason) ?? "/login", origin);
    url.searchParams.set("error", reason);
    const response = NextResponse.redirect(url, 303);
    for (const name of OIDC_COOKIES) expireCookie(response.cookies, name);
    return response;
  };

  const params = request.nextUrl.searchParams;
  const state = params.get("state");
  const expected = decodeFlowValue(request.cookies.get(OIDC_STATE_COOKIE)?.value);
  const verifier = decodeFlowValue(request.cookies.get(OIDC_VERIFIER_COOKIE)?.value);
  if (!state || !expected || state !== expected || !verifier) return fail("invalid_state");
  const refused = params.get("error");
  if (refused) return fail(loginErrorPage(refused) ? refused : loginError(refused));
  const code = params.get("code");
  if (!code) return fail("provider_failed");
  const next = sanitizeNext(decodeFlowValue(request.cookies.get(OIDC_NEXT_COOKIE)?.value));

  let tokens;
  try {
    tokens = await redeemLoginCode(code, verifier);
  } catch (err) {
    return fail(redeemError(err));
  }
  const login = await recordLogin(tokens.accessToken);
  // An invite link followed with another address than the invited one (TEMPA-216): no access until the person
  // accepts it on /invite, which needs this sign-in. Any other refusal ends here.
  const toInvite =
    "error" in login &&
    login.error === "invite_pending" &&
    inviteFromCookie(request.cookies.get(INVITE_COOKIE)?.value) !== null;
  if ("error" in login && !toInvite) return fail(login.error);
  const me = "me" in login ? login.me : null;

  // An invite the sign-in already accepted (the provider verified the invited address): show it as done.
  const accepted = tokens.accepted[0];
  const target = accepted || toInvite ? new URL("/invite", origin) : new URL(next, origin);
  if (accepted) {
    target.searchParams.set("accepted", accepted.node);
    target.searchParams.set("role", accepted.role);
  }
  const response = setSessionCookies(
    NextResponse.redirect(target, 303),
    {
      sub: tokens.identity.sub,
      name: me?.name ?? tokens.identity.name,
      email: me?.email || tokens.identity.email,
      accessExpiresAt: tokens.expiresAt,
      via: "tempa",
      // When tempa-api ends the sign-in (the tenant's login policy, TEMPA-067).
      endsAt: tokens.sessionEndsAt ?? sessionEnd(me?.session_hours),
    },
    tokens.accessToken,
    tokens.refreshToken,
  );
  if (accepted) expireCookie(response.cookies, INVITE_COOKIE);
  return response;
}
