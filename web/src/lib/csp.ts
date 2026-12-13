import { randomBytes } from "node:crypto";

/**
 * The Content-Security-Policy of every page (TEMPA-175, docs/security/threat-model.md T-WEB-7): the second line
 * behind rendering tenant- and partner-written Markdown as React elements. Only scripts this app ships run:
 * Next.js puts the request's nonce on its own scripts and `'strict-dynamic'` lets those load the chunks they
 * need; nothing inline without the nonce, no `eval` in a production build, no plugins, no `<base>`, no framing.
 *
 * Pure apart from the nonce: the middleware builds the headers per request (docs/web.md, "Content-Security-
 * Policy"). `TEMPA_WEB_CSP_MODE` says whether the policy is enforced or only reported.
 */

export const CSP_REPORT_PATH = "/api/csp-report";

/**
 * Where a form may send the browser. `form-action` also applies to the redirects after a submit, and the
 * sign-in forms go on to tempa-api's start and from there to the providers (docs/web.md, "Sign-in").
 */
export const SIGN_IN_ORIGINS = [
  "https://login.microsoftonline.com",
  "https://accounts.google.com",
  "https://github.com",
] as const;

/** Enforced in report-only mode as well: these never break a page, and report-only cannot set frame-ancestors. */
export const BASELINE_POLICY = "frame-ancestors 'none'; object-src 'none'; base-uri 'self'";

export type CspMode = "enforce" | "report-only";

/**
 * `TEMPA_WEB_CSP_MODE`: unset or `report-only` reports violations without blocking (the first step, docs/web.md);
 * `enforce` blocks them. Any other value enforces: a typo never weakens the policy.
 */
export function cspMode(env: NodeJS.ProcessEnv = process.env): CspMode {
  const mode = env.TEMPA_WEB_CSP_MODE;
  return mode === undefined || mode === "" || mode === "report-only" ? "report-only" : "enforce";
}

/** 128 random bits, base64: a fresh one for every response. */
export function newNonce(): string {
  return randomBytes(16).toString("base64");
}

export interface CspOptions {
  nonce: string;
  /** `next dev`: React's development build evaluates code for its call stacks. */
  dev: boolean;
  /** Origins besides this app's own that forms (and the redirects after them) may go to. */
  formOrigins: readonly string[];
}

export function contentSecurityPolicy({ nonce, dev, formOrigins }: CspOptions): string {
  const scripts = ["'self'", `'nonce-${nonce}'`, "'strict-dynamic'", ...(dev ? ["'unsafe-eval'"] : [])];
  return [
    "default-src 'self'",
    `script-src ${scripts.join(" ")}`,
    // Tailwind's stylesheet is 'self'; React's style attributes (charts, progress bars) need 'unsafe-inline'.
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    `form-action ${["'self'", ...formOrigins].join(" ")}`,
    "frame-ancestors 'none'",
    `report-uri ${CSP_REPORT_PATH}`,
    "report-to csp",
  ].join("; ");
}

function originOf(url: string | undefined): string | null {
  if (!url) return null;
  try {
    const origin = new URL(url).origin;
    return origin === "null" ? null : origin;
  } catch {
    return null;
  }
}

export interface CspHeaders {
  /** The full policy, with the nonce. */
  policy: string;
  /** The request header the rendering reads the nonce from (Next.js reads the enforced one first). */
  requestHeader: "content-security-policy" | "content-security-policy-report-only";
  /** What the browser gets. */
  response: Record<string, string>;
}

/** The headers for one response with `nonce`, from the settings in `env`. */
export function cspHeaders(nonce: string, env: NodeJS.ProcessEnv = process.env): CspHeaders {
  // tempa-api's public address when it is not this host (local development), where sign-ins start.
  const api = originOf(env.TEMPA_WEB_API_PUBLIC_URL);
  // The installation's own OIDC provider (TEMPA-336): its sign-in page is at its issuer's origin.
  const oidc = originOf(env.TEMPA_WEB_OIDC_ISSUER);
  const policy = contentSecurityPolicy({
    nonce,
    dev: env.NODE_ENV !== "production",
    formOrigins: [...(api ? [api] : []), ...SIGN_IN_ORIGINS, ...(oidc ? [oidc] : [])],
  });
  const reporting = { "Reporting-Endpoints": `csp="${CSP_REPORT_PATH}"` };
  if (cspMode(env) === "enforce") {
    return {
      policy,
      requestHeader: "content-security-policy",
      response: { "Content-Security-Policy": policy, ...reporting },
    };
  }
  return {
    policy,
    requestHeader: "content-security-policy-report-only",
    response: {
      "Content-Security-Policy": BASELINE_POLICY,
      "Content-Security-Policy-Report-Only": policy,
      ...reporting,
    },
  };
}

export interface CspViolation {
  directive: string;
  /** A keyword (`inline`, `eval`, ...), the blocked resource's origin, or `other`. */
  blocked: string;
  /** The first path segment of the page: enough to find it, never a token in a longer path or the query. */
  page: string;
}

const MAX_VIOLATIONS = 10;
const KEYWORDS = new Set(["inline", "eval", "wasm-eval", "data", "blob", "self", "trusted-types-policy"]);

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function directiveOf(value: string): string {
  return /^[a-z-]{1,40}$/.test(value) ? value : "unknown";
}

function blockedOf(value: string): string {
  if (KEYWORDS.has(value)) return value;
  const origin = originOf(value);
  return origin && /^https?:\/\//.test(origin) ? origin : "other";
}

function pageOf(value: string): string {
  try {
    const url = new URL(value);
    if (url.protocol !== "http:" && url.protocol !== "https:") return "?";
    const first = url.pathname.split("/")[1] ?? "";
    return /^[A-Za-z0-9._-]{0,40}$/.test(first) ? `/${first}` : "?";
  } catch {
    return "?";
  }
}

function violation(fields: { directive: string; blocked: string; page: string }): CspViolation {
  return {
    directive: directiveOf(fields.directive),
    blocked: blockedOf(fields.blocked),
    page: pageOf(fields.page),
  };
}

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/**
 * The violations in a report body: the `report-uri` format (`{"csp-report": {...}}`) or the Reporting API's
 * (`[{"type": "csp-violation", "body": {...}}]`), at most 10, reduced to what is safe to log.
 */
export function cspViolations(body: unknown): CspViolation[] {
  const legacy = record(record(body)?.["csp-report"]);
  if (legacy) {
    return [
      violation({
        directive: text(legacy["effective-directive"]) || text(legacy["violated-directive"]),
        blocked: text(legacy["blocked-uri"]),
        page: text(legacy["document-uri"]),
      }),
    ];
  }
  if (!Array.isArray(body)) return [];
  return body
    .map(record)
    .filter((r): r is Record<string, unknown> => r !== null && r.type === "csp-violation")
    .slice(0, MAX_VIOLATIONS)
    .map((r) => record(r.body) ?? {})
    .map((b) =>
      violation({
        directive: text(b.effectiveDirective),
        blocked: text(b.blockedURL),
        page: text(b.documentURL),
      }),
    );
}
