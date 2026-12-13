import { generateKeyPairSync, sign, type KeyObject } from "node:crypto";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { checkIdToken, clearSigningKeys, verifyIdToken, type SigningKey } from "./id-token";
import { oidcConfig } from "./oidc";

/**
 * TEMPA-236: the Entra sign-in checks the id_token (signature against Microsoft's published keys, issuer,
 * audience, expiry and the nonce this sign-in sent) before it trusts who signed in.
 */

const TENANT = "11111111-2222-3333-4444-555555555555";
const OTHER = "99999999-8888-7777-6666-555555555555";
const NOW = 1_800_000_000_000;

function keyPair(kid: string): { key: KeyObject; jwk: SigningKey } {
  const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  return {
    key: privateKey,
    jwk: { ...(publicKey.export({ format: "jwk" }) as SigningKey), kid, use: "sig" },
  };
}

const good = keyPair("k1");
const stranger = keyPair("k1");

function b64(value: unknown): string {
  return Buffer.from(JSON.stringify(value)).toString("base64url");
}

function idToken(
  claims: Record<string, unknown> = {},
  opts: { key?: KeyObject; header?: Record<string, unknown> } = {},
): string {
  const body = {
    iss: `https://login.microsoftonline.com/${TENANT}/v2.0`,
    aud: "cid",
    tid: TENANT,
    oid: "o-1",
    preferred_username: "ada@example.com",
    name: "Ada",
    nonce: "n-1",
    iat: NOW / 1000 - 10,
    nbf: NOW / 1000 - 10,
    exp: NOW / 1000 + 3600,
    ...claims,
  };
  const input = `${b64({ alg: "RS256", typ: "JWT", kid: "k1", ...opts.header })}.${b64(body)}`;
  return `${input}.${sign("RSA-SHA256", Buffer.from(input), opts.key ?? good.key).toString("base64url")}`;
}

const expected = { clientId: "cid", tenantId: TENANT, multiTenant: false, nonce: "n-1" };

describe("checkIdToken", () => {
  it("accepts a token Entra signed for this app and this sign-in", () => {
    expect(checkIdToken(idToken(), [good.jwk], expected, NOW).oid).toBe("o-1");
  });

  it.each<[string, () => string]>([
    ["another key's signature", () => idToken({}, { key: stranger.key })],
    ["an unknown key id", () => idToken({}, { header: { kid: "k2" } })],
    ["alg none", () => idToken({}, { header: { alg: "none" } })],
    ["HS256", () => idToken({}, { header: { alg: "HS256" } })],
    ["another audience", () => idToken({ aud: "someone-else" })],
    ["another directory's issuer", () => idToken({ iss: `https://login.microsoftonline.com/${OTHER}/v2.0` })],
    [
      "another directory (tid and iss)",
      () => idToken({ tid: OTHER, iss: `https://login.microsoftonline.com/${OTHER}/v2.0` }),
    ],
    ["the v1 issuer", () => idToken({ iss: `https://sts.windows.net/${TENANT}/` })],
    ["another nonce", () => idToken({ nonce: "n-2" })],
    ["no nonce", () => idToken({ nonce: undefined })],
    ["an expired token", () => idToken({ exp: NOW / 1000 - 600 })],
    ["a token not valid yet", () => idToken({ nbf: NOW / 1000 + 600 })],
    ["no exp", () => idToken({ exp: undefined })],
    [
      "a tampered body",
      () => {
        const [h, , s] = idToken().split(".");
        return `${h}.${b64({ oid: "o-evil", aud: "cid", nonce: "n-1" })}.${s}`;
      },
    ],
    ["junk", () => "not.a.jwt"],
  ])("refuses %s", (_name, make) => {
    expect(() => checkIdToken(make(), [good.jwk], expected, NOW)).toThrow();
  });

  it("for any organisation, accepts each directory with its own issuer only, never personal accounts", () => {
    const any = { ...expected, tenantId: "organizations", multiTenant: true };
    const other = idToken({ tid: OTHER, iss: `https://login.microsoftonline.com/${OTHER}/v2.0` });
    expect(checkIdToken(other, [good.jwk], any, NOW).tid).toBe(OTHER);
    const mixed = idToken({ tid: OTHER, iss: `https://login.microsoftonline.com/${TENANT}/v2.0` });
    expect(() => checkIdToken(mixed, [good.jwk], any, NOW)).toThrow();
    const msa = "9188040d-6c67-4c5b-b112-36a304b66dad";
    const personal = idToken({ tid: msa, iss: `https://login.microsoftonline.com/${msa}/v2.0` });
    expect(() => checkIdToken(personal, [good.jwk], any, NOW)).toThrow();
  });
});

describe("verifyIdToken", () => {
  const cfg = oidcConfig({
    TEMPA_WEB_ENTRA_TENANT_ID: TENANT,
    TEMPA_WEB_ENTRA_CLIENT_ID: "cid",
    TEMPA_WEB_ENTRA_CLIENT_SECRET: "secret",
    TEMPA_WEB_URL: "https://tempa.test",
  } as unknown as NodeJS.ProcessEnv)!;

  beforeEach(() => {
    clearSigningKeys();
    vi.useFakeTimers({ now: NOW });
    return () => vi.useRealTimers();
  });

  function keysFetch(...sets: SigningKey[][]) {
    const calls: string[] = [];
    const impl = vi.fn(async (url: string | URL | Request) => {
      calls.push(String(url));
      return Response.json({ keys: sets[Math.min(calls.length - 1, sets.length - 1)] });
    });
    return { impl: impl as unknown as typeof fetch, calls };
  }

  it("fetches the directory's keys once and returns who signed in", async () => {
    const { impl, calls } = keysFetch([good.jwk]);
    const identity = await verifyIdToken(cfg, idToken(), "n-1", impl);
    expect(identity).toEqual({ sub: "o-1", name: "Ada", email: "ada@example.com" });
    await verifyIdToken(cfg, idToken(), "n-1", impl);
    expect(calls).toEqual([`https://login.microsoftonline.com/${TENANT}/discovery/v2.0/keys`]);
  });

  it("fetches the keys again once when Entra signs with a new key", async () => {
    const rotated = keyPair("k2");
    const { impl, calls } = keysFetch([good.jwk], [good.jwk, rotated.jwk]);
    await verifyIdToken(cfg, idToken(), "n-1", impl);
    const token = idToken({}, { key: rotated.key, header: { kid: "k2" } });
    await expect(verifyIdToken(cfg, token, "n-1", impl)).resolves.toMatchObject({ sub: "o-1" });
    expect(calls).toHaveLength(2);
  });

  it("refuses a sign-in without an id_token or with the wrong nonce", async () => {
    const { impl } = keysFetch([good.jwk]);
    await expect(verifyIdToken(cfg, null, "n-1", impl)).rejects.toThrow();
    await expect(verifyIdToken(cfg, idToken(), "n-2", impl)).rejects.toThrow();
    await expect(verifyIdToken(cfg, idToken(), "", impl)).rejects.toThrow();
  });
});
