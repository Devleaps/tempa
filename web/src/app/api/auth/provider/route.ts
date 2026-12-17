import { NextResponse, type NextRequest } from "next/server";
import { INVITE_COOKIE, inviteForSignIn } from "@/lib/invite";
import { signupStartPage } from "@/lib/module-slots";
import { codeChallenge, newCodeVerifier, newState } from "@/lib/oidc";
import { requestOrigin } from "@/lib/origin";
import {
  OIDC_NEXT_COOKIE,
  OIDC_STATE_COOKIE,
  OIDC_VERIFIER_COOKIE,
  cookieOptions,
  encodeFlowValue,
  isTenantId,
  sanitizeNext,
} from "@/lib/session";
import { apiPublicUrl, isStartProvider, startStatus, startUrl } from "@/lib/tempa-login";

/**
 * Start a Google, GitHub or e-mail sign-in (TEMPA-062, TEMPA-063): this app's state and PKCE verifier in
 * short-lived cookies, then off to tempa-api, which runs the login and sends the browser back to
 * /api/auth/provider/callback with a login code. A pending invite (`tempa_invite`) goes along, so the sign-in
 * enters the invite's tenant. The e-mail sign-in keeps the POST (307), so tempa-api gets the address from the
 * form, and shows its own "check your e-mail" page with the code field. With `signup=1` (TEMPA-105) the
 * login is for creating an organisation: tempa-api's tenant lifecycle takes over after it, and Microsoft
 * (`entra`) runs through tempa-api too.
 */
export async function POST(request: NextRequest) {
  const form = await request.formData();
  const field = (name: string) => (typeof form.get(name) === "string" ? String(form.get(name)) : null);
  const next = sanitizeNext(field("next"));
  const provider = field("provider");
  const signup = field("signup") === "1";
  const base = apiPublicUrl();
  if (!isStartProvider(provider, signup) || !base) {
    const url = new URL(signup ? signupStartPage() : "/login", requestOrigin(request));
    url.searchParams.set("error", "not_configured");
    return NextResponse.redirect(url, 303);
  }
  const tenant = field("tenant");
  // Only a sign-in started for the invite carries it (TEMPA-222): not any later, unrelated sign-in.
  const invite = inviteForSignIn(request.cookies.get(INVITE_COOKIE)?.value, next);
  const state = newState();
  const verifier = newCodeVerifier();
  const target = startUrl(base, provider, {
    state,
    challenge: codeChallenge(verifier),
    tenant: isTenantId(tenant) ? tenant : null,
    invite,
    signup,
  });
  const response = NextResponse.redirect(target, startStatus(provider));
  response.headers.set("referrer-policy", "no-referrer");
  const opts = cookieOptions(600);
  response.cookies.set(OIDC_STATE_COOKIE, encodeFlowValue(state), opts);
  response.cookies.set(OIDC_VERIFIER_COOKIE, encodeFlowValue(verifier), opts);
  response.cookies.set(OIDC_NEXT_COOKIE, encodeFlowValue(next), opts);
  return response;
}
