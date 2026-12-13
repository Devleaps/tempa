import { generateKeyPairSync, sign } from "node:crypto";
import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearSigningKeys } from "@/lib/id-token";
import type * as Oidc from "@/lib/oidc";
import type * as SignIn from "@/lib/sign-in";
import {
  OIDC_NEXT_COOKIE,
  OIDC_NONCE_COOKIE,
  OIDC_STATE_COOKIE,
  OIDC_VERIFIER_COOKIE,
  SESSION_COOKIE,
  decodeSession,
  encodeFlowValue,
} from "@/lib/session";
import { POST as start } from "../login/route";
import { GET } from "./route";

/**
 * TEMPA-236: the Entra sign-in sends a nonce, and the callback signs someone in only with an id_token that
 * Microsoft signed for this app, for this sign-in (the nonce), naming the same person as the access token.
 */

const TENANT = "11111111-2222-3333-4444-555555555555";
const SITE = "https://tempa.test";
const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
const JWKS = { keys: [{ ...publicKey.export({ format: "jwk" }), kid: "k1", use: "sig" }] };

function b64(value: unknown): string {
  return Buffer.from(JSON.stringify(value)).toString("base64url");
}

function idToken(claims: Record<string, unknown> = {}): string {
  const now = Math.floor(Date.now() / 1000);
  const body = {
    iss: `https://login.microsoftonline.com/${TENANT}/v2.0`,
    aud: "cid",
    tid: TENANT,
    oid: "o-1",
    preferred_username: "ada@example.com",
    name: "Ada",
    nonce: "n-1",
    iat: now,
    exp: now + 3600,
    ...claims,
  };
  const input = `${b64({ alg: "RS256", kid: "k1" })}.${b64(body)}`;
  return `${input}.${sign("RSA-SHA256", Buffer.from(input), privateKey).toString("base64url")}`;
}

const exchanged = vi.hoisted(() => ({ idToken: null as string | null, sub: "o-1" }));

vi.mock("@/lib/oidc", async (importOriginal) => ({
  ...(await importOriginal<typeof Oidc>()),
  exchangeCode: vi.fn(async () => ({
    accessToken: "access",
    refreshToken: "refresh",
    expiresAt: Date.now() + 3_600_000,
    identity: { sub: exchanged.sub, name: "Ada", email: "ada@example.com" },
    idToken: exchanged.idToken,
  })),
}));

vi.mock("@/lib/sign-in", async (importOriginal) => ({
  ...(await importOriginal<typeof SignIn>()),
  recordLogin: vi.fn(async () => ({
    me: { user_id: "u1", name: null, email: "", tenant: "acme", signin_tenant: "acme" },
  })),
}));

beforeEach(() => {
  clearSigningKeys();
  vi.stubEnv("TEMPA_WEB_URL", SITE);
  vi.stubEnv("TEMPA_WEB_ENTRA_TENANT_ID", TENANT);
  vi.stubEnv("TEMPA_WEB_ENTRA_CLIENT_ID", "cid");
  vi.stubEnv("TEMPA_WEB_ENTRA_CLIENT_SECRET", "secret");
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json(JWKS)),
  );
  exchanged.idToken = idToken();
  exchanged.sub = "o-1";
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

function callback(cookies: Record<string, string>): NextRequest {
  const cookie = Object.entries(cookies)
    .map(([k, v]) => `${k}=${v}`)
    .join("; ");
  return new NextRequest(`${SITE}/api/auth/callback?code=c&state=st`, { headers: { cookie } });
}

/** A flow cookie's value as this app writes it: signed (TEMPA-230). */
function signed(value: string): string {
  return encodeURIComponent(encodeFlowValue(value));
}

const COOKIES = {
  [OIDC_STATE_COOKIE]: signed("st"),
  [OIDC_VERIFIER_COOKIE]: signed("v"),
  [OIDC_NONCE_COOKIE]: signed("n-1"),
  [OIDC_NEXT_COOKIE]: signed("/audit"),
};

function sessionOf(response: Response) {
  const header = response.headers.getSetCookie().find((c) => c.startsWith(`${SESSION_COOKIE}=`));
  return header
    ? decodeSession(decodeURIComponent(header.split(";")[0]!.slice(SESSION_COOKIE.length + 1)))
    : null;
}

describe("the Entra sign-in's nonce and id_token", () => {
  it("sends a fresh nonce to Entra and keeps it in a short-lived cookie", async () => {
    const response = await start(
      new NextRequest(`${SITE}/api/auth/login`, {
        method: "POST",
        headers: { "content-type": "application/x-www-form-urlencoded" },
        body: "next=%2F",
      }),
    );
    const sent = new URL(response.headers.get("location")!).searchParams.get("nonce");
    const kept = response.headers.getSetCookie().find((c) => c.startsWith(`${OIDC_NONCE_COOKIE}=`));
    expect(sent).toMatch(/^[A-Za-z0-9_-]{20,}$/);
    expect(kept).toContain(`${OIDC_NONCE_COOKIE}=${signed(sent!)}`);
    expect(kept).toMatch(/HttpOnly/i);
  });

  // TEMPA-230: a flow cookie this app did not sign (planted by another host, or edited) counts as absent.
  it.each([OIDC_STATE_COOKIE, OIDC_VERIFIER_COOKIE, OIDC_NONCE_COOKIE])(
    "refuses an unsigned or edited %s",
    async (name) => {
      const raw = decodeURIComponent(COOKIES[name]!);
      for (const value of [raw.slice(0, raw.lastIndexOf(".")), `${raw}x`]) {
        const response = await GET(callback({ ...COOKIES, [name]: encodeURIComponent(value) }));
        expect(response.headers.get("location"), value).toBe(`${SITE}/login?error=invalid_state`);
      }
    },
  );

  it("ignores an unsigned target and goes home instead", async () => {
    const response = await GET(callback({ ...COOKIES, [OIDC_NEXT_COOKIE]: "%2Faudit" }));
    expect(response.headers.get("location")).toBe(`${SITE}/`);
  });

  it("signs in with the identity of a verified id_token", async () => {
    const response = await GET(callback(COOKIES));
    expect(response.headers.get("location")).toBe(`${SITE}/audit`);
    expect(sessionOf(response)).toMatchObject({ sub: "o-1", name: "Ada", email: "ada@example.com" });
  });

  it("refuses a callback without this sign-in's nonce cookie", async () => {
    const without = Object.fromEntries(
      Object.entries(COOKIES).filter(([name]) => name !== OIDC_NONCE_COOKIE),
    );
    const response = await GET(callback(without));
    expect(response.headers.get("location")).toBe(`${SITE}/login?error=invalid_state`);
  });

  it.each<[string, () => void]>([
    ["no id_token", () => (exchanged.idToken = null)],
    ["another sign-in's nonce", () => (exchanged.idToken = idToken({ nonce: "n-2" }))],
    ["another app's id_token", () => (exchanged.idToken = idToken({ aud: "other" }))],
    ["an id_token for someone else than the access token", () => (exchanged.sub = "o-2")],
  ])("refuses %s", async (_name, arrange) => {
    arrange();
    const response = await GET(callback(COOKIES));
    expect(response.headers.get("location")).toBe(`${SITE}/login?error=id_token_invalid`);
    expect(sessionOf(response)).toBeNull();
  });
});
