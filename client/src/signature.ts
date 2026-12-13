// Ed25519 profile signatures (docs/profiles.md): over the canonical JSON of the profile without `signature`.
import { createPublicKey, verify } from "node:crypto";

import type { SigningKey } from "./discovery.js";
import type { Profile } from "./generated/index.js";

function sortDeep(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortDeep);
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(value).sort()) out[key] = sortDeep((value as Record<string, unknown>)[key]);
    return out;
  }
  return value;
}

/**
 * Keys sorted recursively, no whitespace, non-ASCII kept as is: the same bytes as Python's
 * `json.dumps(p, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
 * Python sorts by code point and JS by UTF-16 unit; they only differ for keys outside the BMP.
 */
export function canonicalJson(value: unknown): string {
  return JSON.stringify(sortDeep(value));
}

export class SignatureError extends Error {}

/** A document the control plane signs the way it signs profiles (a profile, a cloud agent bundle). */
export interface Signed {
  signature?: { alg: string; key_id: string; value: string } | undefined;
}

export function signedBytes(doc: Signed | Profile): Buffer {
  const unsigned: Partial<Signed> = { ...doc };
  delete unsigned.signature;
  return Buffer.from(canonicalJson(unsigned), "utf8");
}

/** Throws SignatureError unless the profile carries a valid signature from one of `keys`. */
export function verifyProfile(profile: Profile, keys: SigningKey[]): void {
  verifySigned(profile, keys, "profile");
}

/** Throws SignatureError unless `doc` carries a valid signature from one of `keys`; `what` names it in errors. */
export function verifySigned(doc: Signed, keys: SigningKey[], what: string): void {
  const sig = doc.signature;
  if (!sig) throw new SignatureError(`The ${what} is not signed`);
  if (sig.alg !== "Ed25519") throw new SignatureError(`Unsupported signature algorithm ${sig.alg}`);
  const key = keys.find((k) => k.key_id === sig.key_id);
  if (!key) throw new SignatureError(`The ${what} is signed with unknown key ${sig.key_id}`);
  let ok = false;
  try {
    const publicKey = createPublicKey({
      key: { kty: "OKP", crv: "Ed25519", x: key.public_key },
      format: "jwk",
    });
    ok = verify(null, signedBytes(doc), publicKey, Buffer.from(sig.value, "base64url"));
  } catch (err) {
    throw new SignatureError(`Cannot check the ${what} signature: ${(err as Error).message}`);
  }
  if (!ok) throw new SignatureError(`The ${what} signature does not verify (key ${sig.key_id})`);
}
