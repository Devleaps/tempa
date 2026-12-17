import { NextResponse, type NextRequest } from "next/server";
import {
  buildAuthorizeUrl,
  codeChallenge,
  newCodeVerifier,
  newNonce,
  newState,
  oidcConfig,
} from "@/lib/oidc";
import { requestOrigin } from "@/lib/origin";
import {
  OIDC_NEXT_COOKIE,
  OIDC_NONCE_COOKIE,
  OIDC_STATE_COOKIE,
  OIDC_TENANT_COOKIE,
  OIDC_VERIFIER_COOKIE,
  encodeFlowValue,
  expireCookie,
  cookieOptions,
  encodeLoginTenant,
  sanitizeNext,
} from "@/lib/session";

/**
 * Start the Entra sign-in: state, PKCE verifier, target and the tenant asked for (`/login?tenant=`,
 * TEMPA-113, signed) in short-lived cookies, then off to Entra.
 */
export async function POST(request: NextRequest) {
  const form = await request.formData();
  const next = sanitizeNext(typeof form.get("next") === "string" ? String(form.get("next")) : null);
  const tenant = encodeLoginTenant(form.get("tenant"));
  const cfg = oidcConfig();
  if (!cfg) {
    const url = new URL("/login", requestOrigin(request));
    url.searchParams.set("error", "not_configured");
    return NextResponse.redirect(url, 303);
  }
  const state = newState();
  const verifier = newCodeVerifier();
  const nonce = newNonce();
  // `step_up` (TEMPA-173): an authentication context an operator's destructive action needs; validated there.
  const stepUp = form.get("step_up");
  const response = NextResponse.redirect(
    buildAuthorizeUrl(cfg, {
      state,
      challenge: codeChallenge(verifier),
      nonce,
      stepUp: typeof stepUp === "string" ? stepUp : null,
    }),
    303,
  );
  const opts = cookieOptions(600);
  response.cookies.set(OIDC_STATE_COOKIE, encodeFlowValue(state), opts);
  response.cookies.set(OIDC_VERIFIER_COOKIE, encodeFlowValue(verifier), opts);
  response.cookies.set(OIDC_NONCE_COOKIE, encodeFlowValue(nonce), opts);
  response.cookies.set(OIDC_NEXT_COOKIE, encodeFlowValue(next), opts);
  if (tenant) response.cookies.set(OIDC_TENANT_COOKIE, tenant, opts);
  else expireCookie(response.cookies, OIDC_TENANT_COOKIE);
  return response;
}
