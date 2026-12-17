import path from "node:path";
import type { NextConfig } from "next";

/**
 * Browser hardening on every page and route (TEMPA-129, docs/security/threat-model.md T-WEB-3): no page of the
 * admin UI renders in another site's frame (clickjacking on approve, delete and grant buttons), nothing is
 * sniffed into another content type, and no URL (an invite link carries its token) leaks to other sites as a
 * referrer. The Content-Security-Policy (with `frame-ancestors 'none'`) needs a nonce per request, so the
 * middleware sets it (TEMPA-175, src/lib/csp.ts). HSTS (TEMPA-230): browsers keep to https for a year, on every
 * subdomain too; they ignore the header on plain http, so local development is unaffected.
 */
const SECURITY_HEADERS = [
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "same-origin" },
  { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
];

/**
 * Pages that moved when the navigation was grouped (gap audit 5.4, #620): old links, bookmarks and e-mails land
 * on the new page. Permanent; Next keeps the query string, and the browser keeps a `#` anchor (`#kpi-*` on the
 * dashboard). The more specific paths come first. `/config/*` keeps its URLs (the Changes item).
 */
const MOVED_PAGES: { source: string; destination: string }[] = [
  { source: "/tree", destination: "/teams" },
  { source: "/nodes/:id", destination: "/teams/:id" },
  { source: "/fleet", destination: "/devices" },
  { source: "/dashboard", destination: "/insights" },
  { source: "/work/:path*", destination: "/insights/work/:path*" },
  { source: "/audit/evidence", destination: "/evidence" },
  { source: "/audit/privacy", destination: "/evidence/privacy" },
  { source: "/audit", destination: "/evidence/audit" },
  { source: "/exceptions", destination: "/guardrails/exceptions" },
  { source: "/library", destination: "/catalogue/library" },
];

const nextConfig: NextConfig = {
  // Self-contained server bundle for the Docker runtime image, as in Bridge.
  output: "standalone",
  outputFileTracingRoot: path.join(import.meta.dirname, ".."),
  // The public docs read docs/*.md at request time (TEMPA-104); the image only has the allowlisted files
  // (.dockerignore), and this puts them into the standalone bundle.
  outputFileTracingIncludes: { "/docs/*": ["../docs/*.md"], "/security": ["../SECURITY.md"] },
  experimental: {
    // The middleware buffers request bodies up to this size (10 MB by default): a config package upload
    // (TEMPA-082) may be up to 50 MiB (`MAX_UPLOAD_BYTES` in src/lib/bff.ts), plus a little room.
    middlewareClientMaxBodySize: "51mb",
  },
  async headers() {
    return [{ source: "/:path*", headers: SECURITY_HEADERS }];
  },
  async redirects() {
    return MOVED_PAGES.map((move) => ({ ...move, permanent: true }));
  },
};

export default nextConfig;
