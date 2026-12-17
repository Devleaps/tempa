import { describe, expect, it } from "vitest";

import type { Profile } from "../src/generated/index.js";
import { SignatureError, canonicalJson, verifyProfile } from "../src/signature.js";
import { SIGNED_EXAMPLE, TEST_SIGNING_KEY, newKeyPair, publicKeyOf, signProfile } from "./profiles.js";

function clone(p: Profile): Profile {
  return JSON.parse(JSON.stringify(p)) as Profile;
}

describe("canonicalJson", () => {
  it("sorts keys recursively, keeps arrays and non-ASCII, no whitespace", () => {
    expect(canonicalJson({ b: 1, a: [{ d: "é", c: null }], é: true })).toBe(
      '{"a":[{"c":null,"d":"é"}],"b":1,"é":true}',
    );
  });
});

describe("verifyProfile", () => {
  it("accepts the cross-language fixture signed by tempa-api's signer", () => {
    expect(() => verifyProfile(SIGNED_EXAMPLE, [TEST_SIGNING_KEY])).not.toThrow();
  });

  it("refuses a tampered profile", () => {
    const tampered = clone(SIGNED_EXAMPLE);
    tampered.permissions.deny = [];
    expect(() => verifyProfile(tampered, [TEST_SIGNING_KEY])).toThrow(SignatureError);
    const description = clone(SIGNED_EXAMPLE);
    (description.standards[0] as { description: string }).description = "Cafe";
    expect(() => verifyProfile(description, [TEST_SIGNING_KEY])).toThrow(/does not verify/);
  });

  it("refuses unknown keys, wrong keys and unsigned profiles", () => {
    expect(() => verifyProfile(SIGNED_EXAMPLE, [])).toThrow(/unknown key test-key/);
    const other = newKeyPair("test-key");
    expect(() => verifyProfile(SIGNED_EXAMPLE, [publicKeyOf(other)])).toThrow(/does not verify/);
    const unsigned = clone(SIGNED_EXAMPLE);
    delete unsigned.signature;
    expect(() => verifyProfile(unsigned, [TEST_SIGNING_KEY])).toThrow(/not signed/);
  });

  it("round-trips with a fresh key", () => {
    const pair = newKeyPair("k2");
    const signed = signProfile(clone(SIGNED_EXAMPLE), pair);
    expect(() => verifyProfile(signed, [TEST_SIGNING_KEY, publicKeyOf(pair)])).not.toThrow();
  });
});
