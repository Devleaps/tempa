import { describe, expect, it } from "vitest";
import {
  BASELINE_POLICY,
  CSP_REPORT_PATH,
  contentSecurityPolicy,
  cspHeaders,
  cspMode,
  cspViolations,
  newNonce,
} from "./csp";

function directives(policy: string): Map<string, string[]> {
  return new Map(
    policy
      .split(";")
      .map((part) => part.trim().split(/\s+/))
      .filter((words) => words[0])
      .map(([name, ...values]) => [name!, values]),
  );
}

const PROD = { NODE_ENV: "production", TEMPA_WEB_URL: "https://tempa.example.com" } as NodeJS.ProcessEnv;

describe("the Content-Security-Policy (TEMPA-175)", () => {
  it("allows only this app's scripts, with the request's nonce, and nothing that can run code from elsewhere", () => {
    const policy = directives(contentSecurityPolicy({ nonce: "abc123", dev: false, formOrigins: [] }));
    expect(policy.get("script-src")).toEqual(["'self'", "'nonce-abc123'", "'strict-dynamic'"]);
    expect(policy.get("default-src")).toEqual(["'self'"]);
    expect(policy.get("object-src")).toEqual(["'none'"]);
    expect(policy.get("base-uri")).toEqual(["'self'"]);
    expect(policy.get("frame-ancestors")).toEqual(["'none'"]);
    expect(policy.get("connect-src")).toEqual(["'self'"]);
    expect(policy.get("report-uri")).toEqual([CSP_REPORT_PATH]);
    expect(policy.get("script-src")).not.toContain("'unsafe-inline'");
    expect(policy.get("script-src")).not.toContain("'unsafe-eval'");
  });

  it("lets next dev evaluate code, and a production build never", () => {
    const dev = directives(contentSecurityPolicy({ nonce: "n", dev: true, formOrigins: [] }));
    expect(dev.get("script-src")).toContain("'unsafe-eval'");
    const headers = cspHeaders("n", { ...PROD, TEMPA_WEB_CSP_MODE: "enforce" });
    expect(headers.policy).not.toContain("unsafe-eval");
  });

  it("lets sign-in forms continue to tempa-api and the sign-in providers only", () => {
    const { policy } = cspHeaders("n", { ...PROD, TEMPA_WEB_API_PUBLIC_URL: "http://127.0.0.1:8000/" });
    expect(directives(policy).get("form-action")).toEqual([
      "'self'",
      "http://127.0.0.1:8000",
      "https://login.microsoftonline.com",
      "https://accounts.google.com",
      "https://github.com",
    ]);
  });

  it("lets sign-in forms continue to the installation's own OIDC provider (TEMPA-336)", () => {
    const { policy } = cspHeaders("n", {
      ...PROD,
      TEMPA_WEB_OIDC_ISSUER: "https://sso.acme.example/realms/acme",
    });
    expect(directives(policy).get("form-action")).toContain("https://sso.acme.example");
    expect(directives(cspHeaders("n", PROD).policy).get("form-action")).not.toContain(
      "https://sso.acme.example",
    );
  });

  it("makes a fresh, unguessable nonce for every request", () => {
    const a = newNonce();
    const b = newNonce();
    expect(a).not.toBe(b);
    expect(a).toMatch(/^[A-Za-z0-9+/]{22}==$/);
  });
});

describe("report-only first, then enforced (TEMPA-175)", () => {
  it("reads the mode: report-only until it is set to enforce, and a typo enforces", () => {
    expect(cspMode(PROD)).toBe("report-only");
    expect(cspMode({ ...PROD, TEMPA_WEB_CSP_MODE: "report-only" })).toBe("report-only");
    expect(cspMode({ ...PROD, TEMPA_WEB_CSP_MODE: "enforce" })).toBe("enforce");
    expect(cspMode({ ...PROD, TEMPA_WEB_CSP_MODE: "enforced" })).toBe("enforce");
  });

  it("enforced: one policy, which Next.js also reads its nonce from", () => {
    const headers = cspHeaders("n0nce", { ...PROD, TEMPA_WEB_CSP_MODE: "enforce" });
    expect(headers.requestHeader).toBe("content-security-policy");
    expect(headers.response["Content-Security-Policy"]).toBe(headers.policy);
    expect(headers.response["Content-Security-Policy-Report-Only"]).toBeUndefined();
    expect(headers.policy).toContain("'nonce-n0nce'");
  });

  it("report-only: the full policy is only reported, while framing, plugins and <base> stay refused", () => {
    const headers = cspHeaders("n0nce", PROD);
    // Next.js reads `content-security-policy` before the report-only header: only the one with the nonce.
    expect(headers.requestHeader).toBe("content-security-policy-report-only");
    expect(headers.response["Content-Security-Policy-Report-Only"]).toBe(headers.policy);
    expect(headers.response["Content-Security-Policy"]).toBe(BASELINE_POLICY);
    expect(BASELINE_POLICY).toBe("frame-ancestors 'none'; object-src 'none'; base-uri 'self'");
  });

  it("names the report endpoint for the Reporting API too", () => {
    const headers = cspHeaders("n", PROD);
    expect(headers.response["Reporting-Endpoints"]).toBe(`csp="${CSP_REPORT_PATH}"`);
    expect(directives(headers.policy).get("report-to")).toEqual(["csp"]);
  });
});

describe("violation reports (TEMPA-175)", () => {
  it("reads a report-uri report down to directive, blocked origin and the page's first segment", () => {
    const report = {
      "csp-report": {
        "document-uri": "https://tempa.example.com/invite/secret-token?x=1",
        "effective-directive": "script-src-elem",
        "violated-directive": "script-src-elem",
        "blocked-uri": "https://evil.example.net/x.js?token=abc",
      },
    };
    expect(cspViolations(report)).toEqual([
      { directive: "script-src-elem", blocked: "https://evil.example.net", page: "/invite" },
    ]);
  });

  it("reads Reporting API reports, and keywords such as inline and eval", () => {
    const reports = [
      {
        type: "csp-violation",
        body: {
          documentURL: "https://tempa.example.com/",
          effectiveDirective: "script-src",
          blockedURL: "inline",
        },
      },
      { type: "deprecation", body: { id: "x" } },
      {
        type: "csp-violation",
        body: {
          documentURL: "https://tempa.example.com/tree",
          effectiveDirective: "script-src",
          blockedURL: "eval",
        },
      },
    ];
    expect(cspViolations(reports)).toEqual([
      { directive: "script-src", blocked: "inline", page: "/" },
      { directive: "script-src", blocked: "eval", page: "/tree" },
    ]);
  });

  it("never passes on anything else the browser or a caller put in a report", () => {
    const report = {
      "csp-report": {
        "document-uri": "javascript:alert(1)",
        "effective-directive": "script-src\nFAKE LOG LINE",
        "blocked-uri": "not a url <script>",
      },
    };
    expect(cspViolations(report)).toEqual([{ directive: "unknown", blocked: "other", page: "?" }]);
    expect(cspViolations("nonsense")).toEqual([]);
    expect(cspViolations(null)).toEqual([]);
    const one = { type: "csp-violation", body: { effectiveDirective: "img-src", blockedURL: "data" } };
    expect(cspViolations(Array.from({ length: 50 }, () => one))).toHaveLength(10);
  });
});
