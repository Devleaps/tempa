import { createPublicKey, verify, type JsonWebKey } from "node:crypto";
import { identityFromClaims, type Identity, type OidcConfig } from "./oidc";

/**
 * The Entra id_token check for tempa-web's own sign-in (TEMPA-236), with node:crypto only: RS256 signature
 * against Microsoft's published keys, issuer, audience, expiry and the nonce this sign-in sent. Mirrors
 * tempa-api's `EntraVerifier` (api/tempa_api/auth/entra.py): one directory's keys and issuer, or with
 * `multiTenant` the common keys and the issuer of the token's own directory, never personal accounts.
 */

export interface SigningKey extends JsonWebKey {
  kid?: string;
  use?: string;
}

export interface IdTokenExpectations {
  clientId: string;
  tenantId: string;
  multiTenant: boolean;
  nonce: string;
}

/** Personal Microsoft accounts (outlook.com, live.com): never accepted, as in tempa-api (TEMPA-061). */
const MSA_DIRECTORY = "9188040d-6c67-4c5b-b112-36a304b66dad";
const DIRECTORY_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
/** Clock skew allowed on exp and nbf, in seconds. */
const LEEWAY_SECONDS = 300;
/** How long fetched keys are used before they are fetched again. */
const KEYS_TTL_MS = 60 * 60 * 1000;

export class InvalidIdToken extends Error {}

function fail(reason: string): never {
  throw new InvalidIdToken(`id_token refused: ${reason}`);
}

function part(value: string | undefined): Record<string, unknown> {
  if (!value) fail("not a JWT");
  try {
    const parsed: unknown = JSON.parse(Buffer.from(value, "base64url").toString("utf8"));
    if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
  } catch {
    // reported below
  }
  return fail("not a JWT");
}

function checkSignature(token: string, keys: SigningKey[]): Record<string, unknown> {
  const pieces = token.split(".");
  if (pieces.length !== 3) fail("not a JWT");
  const [head, body, signature] = pieces as [string, string, string];
  const header = part(head);
  if (header.alg !== "RS256") fail("not RS256");
  const key = keys.find((k) => k.kty === "RSA" && k.kid === header.kid && (!k.use || k.use === "sig"));
  if (!key) fail("unknown signing key");
  const publicKey = createPublicKey({ key: { kty: "RSA", n: key.n, e: key.e }, format: "jwk" });
  const ok = verify(
    "RSA-SHA256",
    Buffer.from(`${head}.${body}`),
    publicKey,
    Buffer.from(signature, "base64url"),
  );
  if (!ok) fail("bad signature");
  return part(body);
}

function checkIssuer(claims: Record<string, unknown>, expect: IdTokenExpectations): void {
  const tid = claims.tid;
  if (typeof tid !== "string" || !DIRECTORY_ID.test(tid)) fail("no directory");
  if (claims.iss !== `https://login.microsoftonline.com/${tid}/v2.0`)
    fail("issuer is not the token's directory");
  if (expect.multiTenant) {
    if (tid === MSA_DIRECTORY) fail("personal Microsoft account");
  } else if (tid !== expect.tenantId) {
    fail("another directory");
  }
}

function checkTimes(claims: Record<string, unknown>, now: number): void {
  const seconds = now / 1000;
  if (typeof claims.exp !== "number" || claims.exp + LEEWAY_SECONDS < seconds) fail("expired");
  if (typeof claims.nbf === "number" && claims.nbf - LEEWAY_SECONDS > seconds) fail("not valid yet");
}

/** The id_token's claims when every check passes; throws InvalidIdToken otherwise. Pure. */
export function checkIdToken(
  token: string,
  keys: SigningKey[],
  expect: IdTokenExpectations,
  now: number = Date.now(),
): Record<string, unknown> {
  const claims = checkSignature(token, keys);
  if (claims.aud !== expect.clientId) fail("another audience");
  checkIssuer(claims, expect);
  checkTimes(claims, now);
  if (!expect.nonce || claims.nonce !== expect.nonce) fail("nonce does not match this sign-in");
  return claims;
}

const keyCache = new Map<string, { keys: SigningKey[]; at: number }>();

/** Forget fetched keys (tests). */
export function clearSigningKeys(): void {
  keyCache.clear();
}

async function fetchKeys(url: string, fetchImpl: typeof fetch): Promise<SigningKey[]> {
  const res = await fetchImpl(url, { cache: "no-store" });
  if (!res.ok) throw new InvalidIdToken(`signing keys unavailable: ${res.status}`);
  const json = (await res.json()) as { keys?: unknown };
  const keys = Array.isArray(json.keys) ? (json.keys as SigningKey[]) : [];
  keyCache.set(url, { keys, at: Date.now() });
  return keys;
}

function kidOf(token: string): unknown {
  try {
    return part(token.split(".")[0]).kid;
  } catch {
    return undefined;
  }
}

async function signingKeys(url: string, token: string, fetchImpl: typeof fetch): Promise<SigningKey[]> {
  const cached = keyCache.get(url);
  const fresh = cached && Date.now() - cached.at < KEYS_TTL_MS;
  // A key id we have not seen: Entra rotated its keys, so fetch them again once.
  if (fresh && cached.keys.some((k) => k.kid === kidOf(token))) return cached.keys;
  return fetchKeys(url, fetchImpl);
}

/** Who signed in, from an id_token that passed every check; throws when there is none or it fails one. */
export async function verifyIdToken(
  cfg: OidcConfig,
  token: string | null | undefined,
  nonce: string | null | undefined,
  fetchImpl: typeof fetch = fetch,
): Promise<Identity> {
  if (!token) fail("missing");
  const keys = await signingKeys(cfg.jwksUrl, token, fetchImpl);
  const claims = checkIdToken(token, keys, {
    clientId: cfg.clientId,
    tenantId: cfg.tenantId,
    multiTenant: cfg.multiTenant,
    nonce: nonce ?? "",
  });
  return identityFromClaims(claims);
}
