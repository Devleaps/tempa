import { NextResponse, type NextRequest } from "next/server";
import { devToken } from "@/lib/env";
import { decodeJwtClaims } from "@/lib/oidc";
import { requestOrigin } from "@/lib/origin";
import { SESSION_MAX_AGE_SECONDS, sanitizeNext } from "@/lib/session";
import { recordLogin, setSessionCookies } from "@/lib/sign-in";

/**
 * Local development only: sign in with TEMPA_WEB_DEV_TOKEN instead of Entra (scripts/web-dev-seed.py mints
 * one). `devToken()` is null in a production build, so there this route does not exist.
 */
export async function POST(request: NextRequest) {
  const token = devToken();
  if (!token) return new NextResponse("Not found", { status: 404 });
  const form = await request.formData();
  const next = sanitizeNext(typeof form.get("next") === "string" ? String(form.get("next")) : null);
  const origin = requestOrigin(request);

  const login = await recordLogin(token);
  if ("error" in login) {
    const url = new URL("/login", origin);
    url.searchParams.set("error", login.error);
    return NextResponse.redirect(url, 303);
  }
  let expiresAt = Date.now() + SESSION_MAX_AGE_SECONDS * 1000;
  try {
    const exp = decodeJwtClaims(token).exp;
    if (typeof exp === "number") expiresAt = Math.min(expiresAt, exp * 1000);
  } catch {
    // not a JWT: keep the session default
  }
  return setSessionCookies(
    NextResponse.redirect(new URL(next, origin), 303),
    { sub: login.me.user_id, name: login.me.name ?? login.me.email, email: login.me.email, accessExpiresAt: expiresAt, via: "dev" },
    token,
    null,
  );
}
