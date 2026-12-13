import { MODULE_PUBLIC_PAGES } from "@/generated/module-pages";

/**
 * Paths the middleware lets through without a session. "/invite/" is the invite link (`/invite/<token>`): it
 * only parks the token in a cookie, then /invite (not public) runs the normal sign-in. security.txt
 * (RFC 9116, TEMPA-129) is for anyone who found a vulnerability. "/status" is the public status page
 * (TEMPA-131). The public pages the build's modules bring (`MODULE_PUBLIC_PAGES`, docs/modules.md) are public
 * too.
 */
export const PUBLIC_PATHS = [
  "/login",
  "/status",
  "/api/auth/",
  "/api/health",
  "/invite/",
  "/.well-known/security.txt",
  "/why/", // the positioning pages below /why (TEMPA-103)
  "/docs/", // the public docs (TEMPA-104)
  "/api/branding/", // a client's logos (#676): the sign-in page shows them before anyone signs in
] as const;

/**
 * Exact paths only: robots.txt and sitemap.xml for search engines (TEMPA-100), the public home page
 * (TEMPA-101), which a visitor's "/" is rewritten to, the start pages of /why and /docs, and the trust pages
 * (TEMPA-107).
 */
const PUBLIC_EXACT = new Set([
  "/robots.txt",
  "/sitemap.xml",
  "/home",
  "/why",
  "/docs",
  "/security",
  "/sub-processors",
  "/privacy/collected", // what Tempa collects (TEMPA-292): no tenant data
  "/legal",
  "/contact", // the contact form and its post (TEMPA-109)
  "/api/contact",
  "/api/csp-report", // Content-Security-Policy violation reports from any visitor's browser (TEMPA-175)
]);

export function isPublicPath(
  pathname: string,
  modulePages: readonly string[] = MODULE_PUBLIC_PAGES,
): boolean {
  if (PUBLIC_EXACT.has(pathname) || modulePages.includes(pathname)) return true;
  return PUBLIC_PATHS.some((p) => pathname === p || pathname.startsWith(p));
}
