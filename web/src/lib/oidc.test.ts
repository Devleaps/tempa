import { describe, expect, it } from "vitest";
import { canonicalOrigin } from "./origin";
import {
  DEFAULT_SCOPES,
  adminConsentOutcome,
  buildAuthorizeUrl,
  codeChallenge,
  decodeJwtClaims,
  identityFromClaims,
  oidcConfig,
  stepUpContext,
  toTokenResult,
} from "./oidc";

const env = {
  TEMPA_WEB_ENTRA_TENANT_ID: "tid",
  TEMPA_WEB_ENTRA_CLIENT_ID: "cid",
  TEMPA_WEB_ENTRA_CLIENT_SECRET: "secret",
  TEMPA_WEB_URL: "https://tempa.devleaps.nl/",
} as unknown as NodeJS.ProcessEnv;

function jwt(claims: Record<string, unknown>): string {
  return `e30.${Buffer.from(JSON.stringify(claims)).toString("base64url")}.sig`;
}

describe("oidc", () => {
  it("is off until tenant, client, secret and a redirect are set", () => {
    expect(oidcConfig({} as NodeJS.ProcessEnv)).toBeNull();
    expect(oidcConfig({ ...env, TEMPA_WEB_ENTRA_CLIENT_SECRET: "" })).toBeNull();
    const cfg = oidcConfig(env)!;
    expect(cfg.redirectUri).toBe("https://tempa.devleaps.nl/api/auth/callback");
    expect(cfg.scopes).toBe(DEFAULT_SCOPES);
    expect(cfg.tokenUrl).toBe("https://login.microsoftonline.com/tid/oauth2/v2.0/token");
    expect(cfg.jwksUrl).toBe("https://login.microsoftonline.com/tid/discovery/v2.0/keys");
  });

  it("signs in through the organizations authority for any organisation (TEMPA-061)", () => {
    expect(oidcConfig(env)!.multiTenant).toBe(false);
    const cfg = oidcConfig({ ...env, TEMPA_WEB_ENTRA_MULTI_TENANT: "true" })!;
    expect(cfg.multiTenant).toBe(true);
    expect(cfg.authorizeUrl).toBe("https://login.microsoftonline.com/organizations/oauth2/v2.0/authorize");
    expect(cfg.tokenUrl).toBe("https://login.microsoftonline.com/organizations/oauth2/v2.0/token");
    expect(cfg.jwksUrl).toBe("https://login.microsoftonline.com/common/discovery/v2.0/keys");
    expect(oidcConfig({ ...env, TEMPA_WEB_ENTRA_MULTI_TENANT: "yes" })!.multiTenant).toBe(false);
  });

  it("recognises Entra's answer to an admin consent link", () => {
    expect(adminConsentOutcome(new URLSearchParams("code=c&state=s"))).toBeNull();
    expect(adminConsentOutcome(new URLSearchParams("admin_consent=True&tenant=t"))).toBe("consented");
    expect(adminConsentOutcome(new URLSearchParams("admin_consent=True&error=access_denied"))).toBe(
      "consent_refused",
    );
    expect(adminConsentOutcome(new URLSearchParams("admin_consent=False"))).toBe("consent_refused");
  });

  it("asks Entra for a code with PKCE S256 and the tempa-api scope", () => {
    const url = new URL(
      buildAuthorizeUrl(oidcConfig(env)!, {
        state: "st",
        challenge: codeChallenge("verifier"),
        nonce: "n-1",
      }),
    );
    expect(url.origin + url.pathname).toBe("https://login.microsoftonline.com/tid/oauth2/v2.0/authorize");
    expect(url.searchParams.get("response_type")).toBe("code");
    expect(url.searchParams.get("code_challenge_method")).toBe("S256");
    expect(url.searchParams.get("code_challenge")).toBe("iMnq5o6zALKXGivsnlom_0F5_WYda32GHkxlV7mq7hQ");
    expect(url.searchParams.get("state")).toBe("st");
    expect(url.searchParams.get("nonce")).toBe("n-1");
    expect(url.searchParams.get("scope")).toContain("openid");
    expect(url.searchParams.get("scope")).toContain("api://tempa/access_as_user");
    expect(url.searchParams.get("scope")).toContain("offline_access");
  });

  it("asks Entra for a step-up authentication context only when one is valid (TEMPA-173)", () => {
    const cfg = oidcConfig(env)!;
    const stepped = new URL(
      buildAuthorizeUrl(cfg, { state: "st", challenge: "ch", nonce: "n", stepUp: "c9" }),
    );
    expect(JSON.parse(stepped.searchParams.get("claims")!)).toEqual({
      access_token: { acrs: { essential: true, value: "c9" } },
    });
    expect(stepped.searchParams.get("prompt")).toBe("login");
    const plain = new URL(buildAuthorizeUrl(cfg, { state: "st", challenge: "ch", nonce: "n" }));
    expect(plain.searchParams.get("claims")).toBeNull();
    expect(plain.searchParams.get("prompt")).toBeNull();
    for (const bad of ["c0", "c26", "x1", 'c1"}']) {
      expect(stepUpContext(bad)).toBeNull();
    }
    expect(stepUpContext("c25")).toBe("c25");
    expect(stepUpContext(null)).toBeNull();
  });

  it("reads identity from the access token and keeps a minute of headroom", () => {
    const token = jwt({ oid: "o-1", preferred_username: "ada@example.com", name: "Ada" });
    const result = toTokenResult({ access_token: token, refresh_token: "r", expires_in: 3600 }, 0);
    expect(result.identity).toEqual({ sub: "o-1", name: "Ada", email: "ada@example.com" });
    expect(result.expiresAt).toBe(3540 * 1000);
    expect(result.refreshToken).toBe("r");
    expect(() => toTokenResult({})).toThrow();
    expect(identityFromClaims({ upn: "x@example.com", sub: "s" })).toEqual({
      sub: "s",
      name: "x@example.com",
      email: "x@example.com",
    });
    expect(() => decodeJwtClaims("nope")).toThrow();
  });

  it("builds redirects from configuration, never from request headers, when configured", () => {
    expect(canonicalOrigin(env)).toBe("https://tempa.devleaps.nl");
    expect(
      canonicalOrigin({
        TEMPA_WEB_ENTRA_REDIRECT_URI: "https://x.example/api/auth/callback",
      } as unknown as NodeJS.ProcessEnv),
    ).toBe("https://x.example");
    expect(canonicalOrigin({} as NodeJS.ProcessEnv)).toBeNull();
  });
});
