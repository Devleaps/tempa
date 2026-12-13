import { NextResponse, type NextFetchEvent, type NextRequest } from "next/server";
import { cspHeaders, newNonce } from "@/lib/csp";
import { countedPage, recordVisit } from "@/lib/funnel";
import { homeRewrite, isProbeOfRoot, signedIn } from "@/lib/home";
import { oidcConfig, refreshAccessToken } from "@/lib/oidc";
import { requestOrigin } from "@/lib/origin";
import { isPublicPath } from "@/lib/public-paths";
import { refreshTempaToken } from "@/lib/tempa-login";
import {
  ACCESS_TOKEN_COOKIE,
  AUTH_COOKIES,
  REFRESH_TOKEN_COOKIE,
  SESSION_COOKIE,
  accessTokenExpired,
  adoptLegacyCookies,
  cookieOptions,
  decodeSession,
  decodeToken,
  encodeSession,
  encodeToken,
  expireCookie,
  sessionEnded,
  sessionMaxAge,
  type Session,
} from "@/lib/session";

/**
 * The gate in front of every page: no valid signed session, no page. It also renews the access token when
 * it is due (refresh token grant, at Entra or, for a Google or GitHub sign-in, at tempa-api), writing the new cookies both to the browser and to this request, so
 * the server components rendering it already call tempa-api with the fresh token.
 */

function toLogin(request: NextRequest, error?: string): NextResponse {
  if (request.nextUrl.pathname.startsWith("/api/tempa/")) {
    // A fetch from a client component (the BFF proxy): an answer it can read, not a redirect to a page.
    const response = NextResponse.json({ detail: "signed out" }, { status: 401 });
    for (const name of AUTH_COOKIES) expireCookie(response.cookies, name);
    return response;
  }
  const url = new URL("/login", requestOrigin(request));
  const { pathname, search } = request.nextUrl;
  if (pathname !== "/") url.searchParams.set("next", `${pathname}${search}`);
  if (error) url.searchParams.set("error", error);
  const response = NextResponse.redirect(url);
  for (const name of AUTH_COOKIES) expireCookie(response.cookies, name);
  return response;
}

/**
 * Every answer gets the Content-Security-Policy with a fresh nonce (TEMPA-175). The same policy goes on to the
 * rendering as a request header, where Next.js takes the nonce for its own scripts.
 */
export async function middleware(request: NextRequest, event: NextFetchEvent) {
  const csp = cspHeaders(newNonce());
  request.headers.set(csp.requestHeader, csp.policy);
  // A session from before the `__Host-` names (TEMPA-230) keeps working for one release.
  adoptLegacyCookies(request.cookies);
  const response = await gate(request, event);
  for (const [name, value] of Object.entries(csp.response)) response.headers.set(name, value);
  return response;
}

/** Passes the request on with its headers as set here (the nonce's policy, renewed cookies). */
function pass(request: NextRequest): NextResponse {
  return NextResponse.next({ request: { headers: request.headers } });
}

async function gate(request: NextRequest, event: NextFetchEvent): Promise<NextResponse> {
  const { pathname } = request.nextUrl;
  // Readiness probes of "/" get what /api/health answers, without the home page or a session (TEMPA-101).
  if (isProbeOfRoot(pathname, request.headers))
    return NextResponse.json({ status: "ok" }, { headers: { "cache-control": "no-store" } });
  const session = decodeSession(request.cookies.get(SESSION_COOKIE)?.value);
  const token = decodeToken(request.cookies.get(ACCESS_TOKEN_COOKIE)?.value);
  // "/" is the public home page for everyone without a usable sign-in, the admin overview otherwise (TEMPA-101).
  const home = homeRewrite(pathname, signedIn(session, token, process.env.NODE_ENV === "production"));
  // A view of a public funnel page counts once, on the server, after the answer (TEMPA-108).
  const page = countedPage(request.method, home ?? pathname, request.headers);
  if (page) event.waitUntil(recordVisit(page));
  if (home)
    return NextResponse.rewrite(new URL(home, request.url), { request: { headers: request.headers } });
  if (isPublicPath(pathname)) return pass(request);

  if (!session || !token) return toLogin(request);
  // A dev session can never be used by a production build, whatever cookie it carries.
  if (session.via === "dev" && process.env.NODE_ENV === "production") return toLogin(request);
  // The tenant's login policy ends the sign-in, however often its tokens were renewed (TEMPA-067).
  if (sessionEnded(session)) return toLogin(request, "session_expired");
  if (!accessTokenExpired(session)) return pass(request);

  const cfg = oidcConfig();
  const refreshToken = decodeToken(request.cookies.get(REFRESH_TOKEN_COOKIE)?.value);
  if (!refreshToken) return toLogin(request, "session_expired");
  // Entra renews its own tokens; a Google or GitHub sign-in's come from tempa-api (TEMPA-062).
  const fresh =
    session.via === "tempa"
      ? await refreshTempaToken(refreshToken)
      : session.via === "entra" && cfg
        ? await refreshAccessToken(cfg, refreshToken)
        : null;
  if (!fresh) return toLogin(request, "session_expired");

  // tempa-api may end a Google, GitHub or e-mail sign-in earlier after a policy change (TEMPA-067).
  const ends: unknown = "sessionEndsAt" in fresh ? fresh.sessionEndsAt : undefined;
  const endsAt = typeof ends === "number" ? ends : session.endsAt;
  const renewed: Session = {
    ...session,
    accessExpiresAt: fresh.expiresAt,
    ...(endsAt !== undefined ? { endsAt } : {}),
  };
  const values: Record<string, string> = {
    [SESSION_COOKIE]: encodeSession(renewed),
    [ACCESS_TOKEN_COOKIE]: encodeToken(fresh.accessToken),
  };
  if (fresh.refreshToken) values[REFRESH_TOKEN_COOKIE] = encodeToken(fresh.refreshToken);
  for (const [name, value] of Object.entries(values)) request.cookies.set(name, value);
  const response = pass(request);
  const opts = cookieOptions(sessionMaxAge(renewed));
  for (const [name, value] of Object.entries(values)) response.cookies.set(name, value, opts);
  return response;
}

export const config = {
  // Node.js runtime: cookie signing uses node:crypto.
  runtime: "nodejs",
  matcher: [
    "/((?!_next/static|_next/image|favicon.ico|icon.svg|.*\\.(?:svg|png|ico|webmanifest|woff2?)$).*)",
  ],
};
