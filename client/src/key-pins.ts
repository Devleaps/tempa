// The profile signing keys this laptop trusts, per endpoint (TEMPA-237): pinned at `tempa login`, so a later answer
// from the control plane (or something posing as it) cannot bring its own key. A key the CLI did not pin is taken
// only with an endorsement, signed by a pinned key, in the discovery document. A login from before this CLI has no
// pins: the keys it sees first are pinned then (trust on first use, once).
import { join } from "node:path";

import type { Context } from "./context.js";
import type { Discovery, KeyEndorsement, SigningKey } from "./discovery.js";
import { readJsonLenient, writeJsonAtomic } from "./fsutil.js";
import { SignatureError, verifySigned } from "./signature.js";

type Pins = Record<string, Record<string, string>>;

function pinsPath(ctx: Context): string {
  return join(ctx.tempaHome, "pinned-keys.json");
}

function readPins(ctx: Context): Pins {
  return readJsonLenient<Pins>(pinsPath(ctx)) ?? {};
}

/** The keys pinned for an endpoint; undefined when it has none yet. */
export function pinnedKeys(ctx: Context, endpoint: string): SigningKey[] | undefined {
  const pinned = readPins(ctx)[endpoint];
  if (!pinned || !Object.keys(pinned).length) return undefined;
  return Object.entries(pinned).map(([key_id, public_key]) => ({ key_id, alg: "Ed25519", public_key }));
}

/** Pin keys for an endpoint: `replace` at login (the developer chose to trust it now), else added. */
export function pinKeys(ctx: Context, endpoint: string, keys: SigningKey[], replace = false): void {
  const all = readPins(ctx);
  const current = replace ? {} : { ...all[endpoint] };
  for (const k of keys) if (k.alg === "Ed25519") current[k.key_id] = k.public_key;
  all[endpoint] = current;
  writeJsonAtomic(pinsPath(ctx), all, { mode: 0o600, dirMode: 0o700 });
}

function endorsedBy(endorsement: KeyEndorsement, pins: SigningKey[]): boolean {
  if (endorsement.kind !== "tempa-key-endorsement") return false;
  try {
    verifySigned(endorsement, pins, "key endorsement");
    return true;
  } catch {
    return false;
  }
}

/**
 * The key `keyId` from the discovery document when a pinned key vouches for it: the discovery document names it
 * and an endorsement signed by a pinned key says the same public key. Throws SignatureError otherwise.
 */
export function endorsedKey(discovery: Discovery, pins: SigningKey[], keyId: string): SigningKey {
  const key = discovery.signing_keys.find((k) => k.key_id === keyId);
  if (!key) throw new SignatureError(`The profile is signed with unknown key ${keyId}`);
  const vouched = (discovery.key_endorsements ?? []).some(
    (e) => e.key_id === keyId && e.public_key === key.public_key && endorsedBy(e, pins),
  );
  if (!vouched)
    throw new SignatureError(
      `The profile is signed with key ${keyId}, which no key pinned at login vouches for. ` +
        "If your Tempa administrator rotated the signing key, run 'tempa login' again to trust the new one.",
    );
  return key;
}
