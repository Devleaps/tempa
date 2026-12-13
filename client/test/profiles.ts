// Test profiles signed with the well-known TEST key from schema/examples.
import { execFileSync } from "node:child_process";
import { createPrivateKey, generateKeyPairSync, sign } from "node:crypto";
import { readFileSync } from "node:fs";

import type { Profile } from "../src/generated/index.js";
import { signedBytes } from "../src/signature.js";

function example<T>(name: string): T {
  return JSON.parse(
    readFileSync(new URL(`../../schema/examples/${name}.json`, import.meta.url), "utf8"),
  ) as T;
}

export const TEST_KEY = example<{ key_id: string; private_seed: string; public_key: string }>(
  "signing-test-key",
);
export const SIGNED_EXAMPLE = example<Profile>("signed-profile");
export const TEST_SIGNING_KEY = { key_id: TEST_KEY.key_id, alg: "Ed25519", public_key: TEST_KEY.public_key };

export interface KeyPair {
  key_id: string;
  seed: string;
  public_key: string;
}

export const TEST_PAIR: KeyPair = {
  key_id: TEST_KEY.key_id,
  seed: TEST_KEY.private_seed,
  public_key: TEST_KEY.public_key,
};

export function newKeyPair(key_id: string): KeyPair {
  const { privateKey } = generateKeyPairSync("ed25519");
  const jwk = privateKey.export({ format: "jwk" });
  return { key_id, seed: jwk.d as string, public_key: jwk.x as string };
}

export function publicKeyOf(pair: KeyPair) {
  return { key_id: pair.key_id, alg: "Ed25519", public_key: pair.public_key };
}

export function signProfile(profile: Profile, pair: KeyPair = TEST_PAIR): Profile {
  return signDocument(profile, pair);
}

/** `next` vouched for by `by`, as the discovery document lists it (TEMPA-237, tempa_api.profile.signing). */
export function endorse(next: KeyPair, by: KeyPair) {
  return signDocument(
    { kind: "tempa-key-endorsement", key_id: next.key_id, public_key: next.public_key, signature: undefined },
    by,
  );
}

/** Any document signed the way the control plane signs profiles (and cloud agent bundles, TEMPA-226). */
export function signDocument<T extends { signature?: unknown }>(doc: T, pair: KeyPair = TEST_PAIR): T {
  const key = createPrivateKey({
    key: { kty: "OKP", crv: "Ed25519", d: pair.seed, x: pair.public_key },
    format: "jwk",
  });
  const unsigned = { ...doc };
  delete unsigned.signature;
  const value = sign(null, signedBytes(unsigned as unknown as Profile), key).toString("base64url");
  return { ...unsigned, signature: { alg: "Ed25519", key_id: pair.key_id, value } };
}

/** A signed profile valid for a week from `now`, with overrides. */
export function makeProfile(
  now: number,
  overrides: Partial<Profile> = {},
  pair: KeyPair = TEST_PAIR,
): Profile {
  return signProfile(
    {
      ...SIGNED_EXAMPLE,
      issued_at: new Date(now).toISOString(),
      expires_at: new Date(now + 7 * 86_400_000).toISOString(),
      ...overrides,
    },
    pair,
  );
}

/** `git init` a fixture repo with optional remotes and an initial commit. */
export function gitRepo(dir: string, remotes: Record<string, string> = {}): string {
  const run = (...args: string[]) => execFileSync("git", ["-C", dir, ...args], { stdio: "pipe" });
  run("init", "-q", "-b", "main");
  run("config", "user.email", "test@example.com");
  run("config", "user.name", "Test");
  run("config", "commit.gpgsign", "false");
  for (const [name, url] of Object.entries(remotes)) run("remote", "add", name, url);
  return dir;
}
