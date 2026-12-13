import { NextResponse, type NextRequest } from "next/server";
import { createApiClient } from "@/lib/api";
import { apiUrl } from "@/lib/env";
import { requestOrigin, sameOriginPost } from "@/lib/origin";
import {
  ACCESS_TOKEN_COOKIE,
  AUTH_COOKIES,
  OIDC_COOKIES,
  REFRESH_TOKEN_COOKIE,
  SESSION_COOKIE,
  decodeSession,
  decodeToken,
  expireCookie,
} from "@/lib/session";

/**
 * Sign out (form post from the header, this app's own pages only: TEMPA-229). A Tempa-issued sign-in
 * (Google, GitHub, e-mail) is ended server-side first (`POST /v1/auth/logout`), so a copied refresh or access
 * token stops working too; then every auth cookie goes. A Microsoft sign-in has no Tempa session to end.
 */
export async function POST(request: NextRequest) {
  if (!sameOriginPost(request)) {
    return NextResponse.json({ detail: "cross-site request refused" }, { status: 403 });
  }
  const session = decodeSession(request.cookies.get(SESSION_COOKIE)?.value);
  const token =
    decodeToken(request.cookies.get(REFRESH_TOKEN_COOKIE)?.value) ??
    decodeToken(request.cookies.get(ACCESS_TOKEN_COOKIE)?.value);
  if (session?.via === "tempa" && token) {
    // Best effort: an expired or already ended sign-in has nothing left to end, and the cookies go anyway.
    await createApiClient({ baseUrl: apiUrl(), token })
      .logout()
      .catch(() => null);
  }
  const response = NextResponse.redirect(new URL("/login?signed_out=1", requestOrigin(request)), 303);
  for (const name of [...AUTH_COOKIES, ...OIDC_COOKIES]) expireCookie(response.cookies, name);
  return response;
}
