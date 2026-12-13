import type { NextRequest } from "next/server";

/**
 * Where the browser reached us, for building redirects. A configured origin always wins: the Host and
 * X-Forwarded-Host headers are client-controlled, and trusting them on the auth flow would be an open
 * redirect. Only without configuration (local dev) do we fall back to the request's host, because Next's
 * standalone server reports `request.url` as its 0.0.0.0 bind address.
 */
export function canonicalOrigin(env: NodeJS.ProcessEnv = process.env): string | null {
  const explicit = env.TEMPA_WEB_URL;
  if (explicit) return explicit.replace(/\/+$/, "");
  const redirect = env.TEMPA_WEB_ENTRA_REDIRECT_URI;
  if (redirect) {
    try {
      return new URL(redirect).origin;
    } catch {
      // fall through
    }
  }
  return null;
}

export function requestOrigin(request: NextRequest): string {
  const canonical = canonicalOrigin();
  if (canonical) return canonical;
  const host = request.headers.get("x-forwarded-host") ?? request.headers.get("host");
  if (!host) return request.nextUrl.origin;
  const proto = request.headers.get("x-forwarded-proto") ?? request.nextUrl.protocol.replace(":", "");
  return `${proto}://${host}`;
}

/**
 * Whether a state-changing form post came from one of this app's own pages (the CSRF check on top of the
 * SameSite=Lax cookies). The `Origin` header must be ours. A browser sends it as `null` for a form post from a
 * page whose referrer policy is `no-referrer`, and may leave it out; then the Fetch Metadata header decides:
 * `Sec-Fetch-Site: same-origin`, which browsers set and pages cannot forge. A `Sec-Fetch-Site` other than
 * `same-origin` (`same-site`, `cross-site`, `none`) is always refused, and so is a request with neither header.
 */
export function sameOriginPost(request: NextRequest): boolean {
  const site = request.headers.get("sec-fetch-site");
  if (site !== null && site !== "same-origin") return false;
  const origin = request.headers.get("origin");
  if (origin !== null && origin !== "null") return origin === requestOrigin(request);
  return site === "same-origin";
}
