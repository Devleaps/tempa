// ~/.tempa/cache/<sha256(repo key)>/{profile.json,meta.json}: the last verified profile per repo.
import { createHash } from "node:crypto";
import { readdirSync, rmSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "./context.js";
import { readJsonLenient, writeJsonAtomic } from "./fsutil.js";
import type { Profile } from "./generated/index.js";

/** Cache key for directories outside git, or repos without a remote: the developer's default team. */
export const DEFAULT_REPO_KEY = "@default";

export interface CacheMeta {
  repo_key: string;
  /** Raw remote sent as `repo`, null for the default profile. */
  remote: string | null;
  endpoint: string;
  fetched_at: string;
  profile_version: string;
  expires_at: string;
  node: string | null;
  matched_by: string | null;
  etag: string | null;
  /** The tenant whose login fetched it (TEMPA-066); absent in caches from before. */
  tenant?: string | null;
}

export interface CachedProfile {
  profile: Profile;
  meta: CacheMeta;
  dir: string;
}

export function repoKey(normalizedRepo: string | null): string {
  return normalizedRepo ?? DEFAULT_REPO_KEY;
}

export function cacheRoot(ctx: Context): string {
  return join(ctx.tempaHome, "cache");
}

export function cacheDir(ctx: Context, key: string): string {
  return join(cacheRoot(ctx), createHash("sha256").update(key, "utf8").digest("hex"));
}

export function readCachedProfile(ctx: Context, key: string): CachedProfile | undefined {
  const dir = cacheDir(ctx, key);
  const profile = readJsonLenient<Profile>(join(dir, "profile.json"));
  const meta = readJsonLenient<CacheMeta>(join(dir, "meta.json"));
  if (!profile || !meta || meta.repo_key !== key) return undefined;
  return { profile, meta, dir };
}

export function writeCachedProfile(ctx: Context, profile: Profile, meta: CacheMeta): CachedProfile {
  const dir = cacheDir(ctx, meta.repo_key);
  writeJsonAtomic(join(dir, "profile.json"), profile, { dirMode: 0o700 });
  writeJsonAtomic(join(dir, "meta.json"), meta, { dirMode: 0o700 });
  return { profile, meta, dir };
}

export function isExpired(ctx: Context, profile: Profile): boolean {
  const expires = Date.parse(profile.expires_at);
  return !Number.isFinite(expires) || expires <= ctx.now();
}

/** Drop every cached profile and the discovery document (logout, or a different control plane). */
export function clearCache(ctx: Context): void {
  rmSync(cacheRoot(ctx), { recursive: true, force: true });
}

/** Drop the cached profiles one tenant's login fetched (`tempa logout --tenant`, TEMPA-066). */
export function clearTenantCache(ctx: Context, tenant: string | undefined, endpoint?: string): number {
  let dropped = 0;
  let entries: string[];
  try {
    entries = readdirSync(cacheRoot(ctx));
  } catch {
    return 0;
  }
  for (const name of entries) {
    const meta = readJsonLenient<CacheMeta>(join(cacheRoot(ctx), name, "meta.json"));
    // One tenant's profiles (of `endpoint`, when given), or every profile of `endpoint` (TEMPA-113).
    const ofTenant = tenant === undefined || meta?.tenant === tenant;
    const ofEndpoint = endpoint === undefined || meta?.endpoint === endpoint;
    if (meta && ofTenant && ofEndpoint) {
      rmSync(join(cacheRoot(ctx), name), { recursive: true, force: true });
      dropped += 1;
    }
  }
  return dropped;
}
