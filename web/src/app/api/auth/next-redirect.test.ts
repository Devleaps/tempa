import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type * as Oidc from "@/lib/oidc";
import type * as SignIn from "@/lib/sign-in";
import type * as TempaLogin from "@/lib/tempa-login";
import {
  OIDC_NEXT_COOKIE,
  OIDC_NONCE_COOKIE,
  OIDC_STATE_COOKIE,
  OIDC_VERIFIER_COOKIE,
  decodeFlowValue,
  encodeFlowValue,
} from "@/lib/session";
import { GET as entraCallback } from "./callback/route";
import { POST as devLogin } from "./dev/route";
import { POST as entraLogin } from "./login/route";
import { GET as providerCallback } from "./provider/callback/route";
import { POST as providerLogin } from "./provider/route";

/**
 * TEMPA-217: every place a post-login target (`next`) reaches, from the form field and from the
 * `tempa_oidc_next` cookie, keeps the browser on this origin, whatever the URL parser does with tab, LF, CR
 * and backslash, and with the encoded forms of them.
 */

const me = { user_id: "u1", name: "Ada", email: "ada@example.com", tenant: "acme", signin_tenant: "acme" };

vi.mock("@/lib/sign-in", async (importOriginal) => ({
  ...(await importOriginal<typeof SignIn>()),
  recordLogin: vi.fn(async () => ({ me })),
}));

const tokens = {
  accessToken: "access",
  refreshToken: "refresh",
  expiresAt: Date.now() + 3_600_000,
  identity: { sub: "s1", name: "Ada", email: "ada@example.com" },
};

vi.mock("@/lib/oidc", async (importOriginal) => ({
  ...(await importOriginal<typeof Oidc>()),
  exchangeCode: vi.fn(async () => tokens),
}));

// The id_token check has its own tests (src/lib/id-token.test.ts); here it passes.
vi.mock("@/lib/id-token", () => ({ verifyIdToken: vi.fn(async () => tokens.identity) }));

vi.mock("@/lib/tempa-login", async (importOriginal) => ({
  ...(await importOriginal<typeof TempaLogin>()),
  redeemLoginCode: vi.fn(async () => ({ ...tokens, accepted: [] })),
}));

const SITE = "https://tempa.test";

/** Raw, still-encoded `next` values, as an attacker puts them in a link or a form. */
const ENCODED = [
  "%2F%09%2Fevil.example",
  "%2F%0A%2Fevil.example",
  "%2F%0D%0A%2Fevil.example",
  "%2F%0D%2Fevil.example",
  "%2F%5Cevil.example",
  "%5C%5Cevil.example",
  "%2F%2Fevil.example",
  "%2F.%2F%2Fevil.example",
  "%2F%2e%2e%2F%2Fevil.example",
  "https%3A%2F%2Fevil.example",
  "%09%2F%2Fevil.example",
];

beforeEach(() => {
  vi.stubEnv("TEMPA_WEB_URL", SITE);
  vi.stubEnv("TEMPA_WEB_API_PUBLIC_URL", "https://api.tempa.test");
  vi.stubEnv("TEMPA_WEB_API_URL", "https://api.tempa.test");
  vi.stubEnv("TEMPA_WEB_ENTRA_TENANT_ID", "tid");
  vi.stubEnv("TEMPA_WEB_ENTRA_CLIENT_ID", "cid");
  vi.stubEnv("TEMPA_WEB_ENTRA_CLIENT_SECRET", "secret");
  vi.stubEnv("TEMPA_WEB_DEV_TOKEN", "dev-token");
});

afterEach(() => {
  vi.unstubAllEnvs();
});

function formPost(path: string, body: string): NextRequest {
  return new NextRequest(`${SITE}${path}`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded", origin: SITE },
    body,
  });
}

/** A callback whose flow cookies this app signed (TEMPA-230), the target one holding `encodedNext`. */
function callback(path: string, encodedNext: string): NextRequest {
  const signed = (value: string) => encodeURIComponent(encodeFlowValue(value));
  const next = signed(decodeURIComponent(encodedNext));
  return new NextRequest(`${SITE}${path}?code=c&state=st`, {
    headers: {
      cookie: `${OIDC_STATE_COOKIE}=${signed("st")}; ${OIDC_VERIFIER_COOKIE}=${signed("v")}; ${OIDC_NONCE_COOKIE}=${signed("n")}; ${OIDC_NEXT_COOKIE}=${next}`,
    },
  });
}

function nextCookie(response: Response): string | null | undefined {
  const header = response.headers.getSetCookie().find((c) => c.startsWith(`${OIDC_NEXT_COOKIE}=`));
  if (!header) return undefined;
  return decodeFlowValue(decodeURIComponent(header.split(";")[0]!.slice(OIDC_NEXT_COOKIE.length + 1)));
}

function landsOnSite(response: Response): void {
  const location = response.headers.get("location");
  expect(location).not.toBeNull();
  expect(new URL(location!).origin).toBe(SITE);
}

describe("next on the sign-in start routes", () => {
  it.each(ENCODED)("Entra start keeps %s out of the cookie", async (raw) => {
    const response = await entraLogin(formPost("/api/auth/login", `next=${raw}`));
    expect(nextCookie(response)).toBe("/");
  });

  it.each(ENCODED)("provider start keeps %s out of the cookie", async (raw) => {
    const response = await providerLogin(formPost("/api/auth/provider", `provider=github&next=${raw}`));
    expect(nextCookie(response)).toBe("/");
  });

  it("keeps a same-origin target", async () => {
    const response = await providerLogin(
      formPost("/api/auth/provider", "provider=github&next=%2Faudit%3Fa%3D1"),
    );
    expect(nextCookie(response)).toBe("/audit?a=1");
  });

  it.each(ENCODED)("dev sign-in lands on this site for %s", async (raw) => {
    const response = await devLogin(formPost("/api/auth/dev", `next=${raw}`));
    landsOnSite(response);
    expect(response.headers.get("location")).toBe(`${SITE}/`);
  });
});

describe("next from the cookie on the callbacks", () => {
  it.each(ENCODED)("Entra callback lands on this site for %s", async (raw) => {
    const response = await entraCallback(callback("/api/auth/callback", raw));
    landsOnSite(response);
    expect(response.headers.get("location")).toBe(`${SITE}/`);
  });

  it.each(ENCODED)("provider callback lands on this site for %s", async (raw) => {
    const response = await providerCallback(callback("/api/auth/provider/callback", raw));
    landsOnSite(response);
    expect(response.headers.get("location")).toBe(`${SITE}/`);
  });

  it("goes on to a same-origin target", async () => {
    const response = await providerCallback(callback("/api/auth/provider/callback", "%2Faudit%3Fa%3D1"));
    expect(response.headers.get("location")).toBe(`${SITE}/audit?a=1`);
  });
});
