// The compiled policy modules on disk (TEMPA-123b): ~/.tempa/cache/policies/<sha256>.wasm, content-addressed.
// Downloaded at session start and `tempa sync` (never in a tool call), verified against the signed profile's
// sha256 before the atomic write and again before loading, pruned to the modules of the cached profiles.
import { createHash } from "node:crypto";
import { readFileSync, readdirSync, rmSync } from "node:fs";
import { join } from "node:path";

import { authedBytes } from "../auth.js";
import { cacheRoot } from "../cache.js";
import type { Context } from "../context.js";
import { readJsonLenient, writeFileAtomic } from "../fsutil.js";
import type { PolicyWasm, Profile } from "../generated/index.js";

const SHA256 = /^[0-9a-f]{64}$/;

export function modulesDir(ctx: Context): string {
  return join(cacheRoot(ctx), "policies");
}

export function modulePath(ctx: Context, sha256: string): string {
  if (!SHA256.test(sha256)) throw new Error(`not a sha256: ${sha256}`);
  return join(modulesDir(ctx), `${sha256}.wasm`);
}

export function sha256Hex(bytes: Uint8Array): string {
  return createHash("sha256").update(bytes).digest("hex");
}

/** The module's bytes when they are on disk and match the profile's hash; undefined otherwise. */
export function readModule(ctx: Context, wasm: PolicyWasm): Uint8Array | undefined {
  let bytes: Uint8Array;
  try {
    bytes = new Uint8Array(readFileSync(modulePath(ctx, wasm.sha256)));
  } catch {
    return undefined;
  }
  return sha256Hex(bytes) === wasm.sha256 ? bytes : undefined;
}

export type ModuleStatus = "none" | "cached" | "downloaded";

export interface ModuleLogin {
  tenant: string;
  endpoint: string;
}

/**
 * Make sure the profile's module is on disk: nothing to do without one (`policies.wasm` null) or when it is
 * cached; else GET /v1/policy/wasm/{sha256} with the repo's login, check size and hash, write it with mode 0600.
 * Throws when the download fails or the bytes do not match; the hook then keeps asking /v1/decide.
 */
export async function ensureModule(
  ctx: Context,
  profile: Profile,
  login: ModuleLogin | undefined,
  timeoutMs: number,
): Promise<ModuleStatus> {
  const wasm = profile.policies.wasm;
  if (!wasm) return "none";
  if (readModule(ctx, wasm)) return "cached";
  const { body } = await authedBytes(ctx, `/policy/wasm/${wasm.sha256}`, {
    timeoutMs,
    headers: { accept: "application/wasm" },
    ...(login ? { tenant: login.tenant, endpoint: login.endpoint } : {}),
  });
  if (body.length !== wasm.size || sha256Hex(body) !== wasm.sha256) {
    throw new Error(`the policy module from the control plane does not match the profile (${wasm.sha256})`);
  }
  writeFileAtomic(modulePath(ctx, wasm.sha256), body, { mode: 0o600, dirMode: 0o700 });
  return "downloaded";
}

/** The modules every cached profile names. */
function referencedModules(ctx: Context): Set<string> {
  const keep = new Set<string>();
  let entries: string[];
  try {
    entries = readdirSync(cacheRoot(ctx));
  } catch {
    return keep;
  }
  for (const name of entries) {
    const sha = readJsonLenient<Profile>(join(cacheRoot(ctx), name, "profile.json"))?.policies?.wasm?.sha256;
    if (sha) keep.add(sha);
  }
  return keep;
}

/** Remove the modules no cached profile names any more. Returns how many went. Never throws. */
export function pruneModules(ctx: Context): number {
  let files: string[];
  try {
    files = readdirSync(modulesDir(ctx));
  } catch {
    return 0;
  }
  const keep = referencedModules(ctx);
  let removed = 0;
  for (const file of files) {
    // Another process's download in progress (<sha>.wasm.<pid>.<n>.tmp) is not ours to remove
    const sha = /^([0-9a-f]{64})\.wasm$/.exec(file)?.[1];
    if (!sha || keep.has(sha)) continue;
    try {
      rmSync(join(modulesDir(ctx), file), { force: true });
      removed += 1;
    } catch {
      // best effort
    }
  }
  return removed;
}
