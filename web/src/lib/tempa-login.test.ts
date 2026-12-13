import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import type { SigninTokens } from "./api-types";
import { decodeSession, encodeSession } from "./session";
import {
  apiPublicUrl,
  isLoginProvider,
  isStartProvider,
  loginError,
  redeemError,
  redeemLoginCode,
  refreshTempaToken,
  startStatus,
  startUrl,
  toTempaTokens,
} from "./tempa-login";

const TOKENS: SigninTokens = {
  access_token: "eyJ.user.token",
  token_type: "Bearer",
  expires_in: 3600,
  refresh_token: "eyJ.refresh.token",
  tenant: "acme",
  user: { id: "u-1", email: "ann@acme-corp.com", name: null },
  accepted: [{ node: "team-data", path: "acme.team-data", role: "team_lead", granted: true }],
};

function fakeFetch(status: number, body: unknown) {
  return vi.fn<typeof fetch>(
    async () =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }),
  );
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("Google and GitHub sign-in through tempa-api", () => {
  it("knows the providers tempa-api runs", () => {
    expect(isLoginProvider("google")).toBe(true);
    expect(isLoginProvider("github")).toBe(true);
    expect(isLoginProvider("oidc")).toBe(true);
    expect(isLoginProvider("email")).toBe(true);
    expect(isLoginProvider("entra")).toBe(false);
    expect(isLoginProvider(undefined)).toBe(false);
  });

  it("keeps the e-mail sign-in's POST on the way to tempa-api, so the address stays out of the URL", () => {
    expect(startStatus("google")).toBe(303);
    expect(startStatus("github")).toBe(303);
    expect(startStatus("email")).toBe(307);
    const url = new URL(startUrl("https://tempa.test", "email", { state: "st", challenge: "ch" }));
    expect(url.pathname).toBe("/v1/auth/email/start");
    expect([...url.searchParams.keys()]).toEqual(["state", "code_challenge"]);
  });

  it("sends the browser to tempa-api on this app's host unless told otherwise", () => {
    const env = { TEMPA_WEB_URL: "https://tempa.devleaps.nl/" } as unknown as NodeJS.ProcessEnv;
    expect(apiPublicUrl(env)).toBe("https://tempa.devleaps.nl");
    expect(apiPublicUrl({ ...env, TEMPA_WEB_API_PUBLIC_URL: "http://127.0.0.1:8000/" })).toBe(
      "http://127.0.0.1:8000",
    );
    expect(apiPublicUrl({} as NodeJS.ProcessEnv)).toBeNull();
  });

  it("starts with this app's state and PKCE challenge, and the tenant or invite when there is one", () => {
    const url = new URL(
      startUrl("https://tempa.test", "github", {
        state: "st",
        challenge: "ch",
        tenant: "acme",
        invite: "tinv_x",
      }),
    );
    expect(url.origin + url.pathname).toBe("https://tempa.test/v1/auth/github/start");
    expect(Object.fromEntries(url.searchParams)).toEqual({
      state: "st",
      code_challenge: "ch",
      tenant: "acme",
      invite: "tinv_x",
    });
    const plain = new URL(startUrl("https://tempa.test", "google", { state: "st", challenge: "ch" }));
    expect([...plain.searchParams.keys()]).toEqual(["state", "code_challenge"]);
  });

  it("keeps the tokens like an Entra sign-in's, refreshing a minute early", () => {
    const result = toTempaTokens(TOKENS, 1_000_000);
    expect(result.accessToken).toBe("eyJ.user.token");
    expect(result.refreshToken).toBe("eyJ.refresh.token");
    expect(result.expiresAt).toBe(1_000_000 + 3540 * 1000);
    expect(result.identity).toEqual({ sub: "u-1", name: "ann@acme-corp.com", email: "ann@acme-corp.com" });
    expect(result.tenant).toBe("acme");
    expect(result.accepted).toHaveLength(1);
    expect(result.sessionEndsAt).toBeUndefined(); // an older tempa-api does not say
    expect(toTempaTokens({ ...TOKENS, session_expires_at: 5_000 }).sessionEndsAt).toBe(5_000_000);
  });

  it("redeems the login code form-encoded with the verifier", async () => {
    vi.stubEnv("TEMPA_API_URL", "http://tempa-api:8000");
    const fetch = fakeFetch(200, TOKENS);
    const result = await redeemLoginCode("the-code", "the-verifier", fetch);
    expect(result.accessToken).toBe("eyJ.user.token");
    const [url, init] = fetch.mock.calls[0]!;
    expect(String(url)).toBe("http://tempa-api:8000/v1/auth/token");
    expect(init?.method).toBe("POST");
    expect((init?.headers as Record<string, string>)["content-type"]).toBe(
      "application/x-www-form-urlencoded",
    );
    expect(Object.fromEntries(new URLSearchParams(String(init?.body)))).toEqual({
      grant_type: "authorization_code",
      code: "the-code",
      code_verifier: "the-verifier",
    });
  });

  it("renews with the refresh token, and gives up when tempa-api refuses", async () => {
    const ok = fakeFetch(200, TOKENS);
    expect((await refreshTempaToken("eyJ.refresh.token", ok))?.accessToken).toBe("eyJ.user.token");
    expect(Object.fromEntries(new URLSearchParams(String(ok.mock.calls[0]![1]?.body)))).toEqual({
      grant_type: "refresh_token",
      refresh_token: "eyJ.refresh.token",
    });
    expect(await refreshTempaToken("x", fakeFetch(401, { error: "invalid_grant" }))).toBeNull();
    expect(await refreshTempaToken("x", fakeFetch(403, { error: "access_denied" }))).toBeNull();
  });

  it("asks tempa-api once when several requests renew with the same refresh token at once", async () => {
    const api = fakeFetch(200, TOKENS);
    const answers = await Promise.all([
      refreshTempaToken("eyJ.shared.token", api),
      refreshTempaToken("eyJ.shared.token", api),
      refreshTempaToken("eyJ.shared.token", api),
    ]);
    expect(api).toHaveBeenCalledTimes(1);
    expect(answers.map((a) => a?.refreshToken)).toEqual(Array(3).fill(TOKENS.refresh_token));
    // Another refresh token is another sign-in, and a later request asks again.
    await Promise.all([
      refreshTempaToken("eyJ.other.token", api),
      refreshTempaToken("eyJ.shared.token", api),
    ]);
    expect(api).toHaveBeenCalledTimes(3);
  });

  it("turns tempa-api's reasons into the login page's messages", () => {
    expect(loginError("cancelled")).toBe("provider_cancelled");
    expect(loginError("failed")).toBe("provider_failed");
    expect(loginError("no_organisation")).toBe("no_organisation");
    expect(loginError("suspended")).toBe("suspended");
    // The tenant's login policy (TEMPA-067).
    expect(loginError("provider_not_allowed")).toBe("provider_not_allowed");
    expect(loginError("mfa_required")).toBe("mfa_required");
    // Not admitted yet (TEMPA-216).
    expect(loginError("join_pending")).toBe("join_pending");
    expect(loginError("join_denied")).toBe("join_denied");
    expect(loginError("<script>")).toBe("provider_failed");
    expect(redeemError(new ApiError("signinToken", 0, "down"))).toBe("api_unreachable");
    expect(redeemError(new ApiError("signinToken", 403, "suspended"))).toBe("suspended");
    expect(redeemError(new ApiError("signinToken", 400, "invalid_grant"))).toBe("exchange_failed");
  });

  it("starts a sign-in that came to create an organisation with signup=1 (TenantLifecycle.offer_signup)", () => {
    const url = new URL(
      startUrl("https://tempa.test", "google", { state: "s", challenge: "c", signup: true }),
    );
    expect(url.pathname).toBe("/v1/auth/google/start");
    expect(url.searchParams.get("signup")).toBe("1");
    const plain = new URL(startUrl("https://tempa.test", "google", { state: "s", challenge: "c" }));
    expect(plain.searchParams.has("signup")).toBe(false);
  });

  it("runs Microsoft through tempa-api only for such a sign-in", () => {
    expect(isStartProvider("entra", true)).toBe(true);
    expect(isStartProvider("entra", false)).toBe(false);
    expect(isStartProvider("google", false)).toBe(true);
    expect(isStartProvider("saml", true)).toBe(false);
    expect(startStatus("entra")).toBe(303);
    const url = new URL(
      startUrl("https://tempa.test", "entra", { state: "s", challenge: "c", signup: true }),
    );
    expect(url.pathname).toBe("/v1/auth/entra/start");
  });

  it("keeps a Tempa-issued session as such in the cookie", () => {
    const secret = "x".repeat(40);
    const session = {
      sub: "u-1",
      name: "Ann",
      email: "ann@acme-corp.com",
      accessExpiresAt: 1,
      via: "tempa" as const,
    };
    expect(decodeSession(encodeSession(session, secret), secret)?.via).toBe("tempa");
  });
});
