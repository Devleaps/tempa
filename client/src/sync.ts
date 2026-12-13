// Fetch, verify and cache the effective profile for a directory.
import { resolve } from "node:path";

import { AuthError, NOT_LOGGED_IN, authedRequest } from "./auth.js";
import type { CacheMeta, CachedProfile } from "./cache.js";
import { isExpired, readCachedProfile, repoKey, writeCachedProfile } from "./cache.js";
import { loginKey, rememberCliUpdate } from "./cli-version.js";
import { normalizeEndpoint, resolveEndpoint } from "./config.js";
import type { Context } from "./context.js";
import { defaultTenant, listEndpoints, loadCredentials, loginFor, tenantOf } from "./credentials.js";
import { cachedDiscovery, getDiscovery } from "./discovery.js";
import type { Profile } from "./generated/index.js";
import type { GitInfo } from "./git.js";
import { gitInfo } from "./git.js";
import { rememberFailMode } from "./hook/no-profile.js";
import { endorsedKey, pinKeys, pinnedKeys } from "./key-pins.js";
import { normalizeRemote } from "./repo.js";
import { SignatureError, verifyProfile } from "./signature.js";
import type { RepoTenant } from "./tenants.js";
import { ROOT_ONLY_HEADER, chooseRepoTenant, isRootOnly, resolveRepoTenant } from "./tenants.js";

export const HARNESS = "claude-code";
export const DEFAULT_SYNC_INTERVAL_MS = 15 * 60 * 1000;

export interface RepoContext {
  dir: string;
  git?: GitInfo;
  /** Raw remote, sent to the server as `repo`. */
  remote: string | null;
  /** Normalised remote, `github.com/org/repo`. */
  repo: string | null;
  /** Cache key: the normalised remote, or the default-team key. */
  key: string;
}

export function repoContext(dir: string): RepoContext {
  const abs = resolve(dir);
  const git = gitInfo(abs);
  const remote = git?.remote ?? null;
  const repo = normalizeRemote(remote);
  // A remote we cannot normalise is still sent; the server falls back to the default team for it.
  return { dir: abs, ...(git ? { git } : {}), remote, repo, key: repoKey(repo ?? remote) };
}

export type SyncSource = "remote" | "cache";

export interface SyncResult extends CachedProfile {
  source: SyncSource;
  repo: RepoContext;
  /** The tenant whose login was used for the repo, and why (TEMPA-066). */
  tenant?: RepoTenant;
  /** Why the control plane was not used, when the cache answered instead. */
  remoteError?: Error;
}

export interface SyncOptions {
  /** Use the cache without asking the server when it was fetched less than this long ago. */
  maxAgeMs?: number;
  /** Budget for each request to the control plane. */
  timeoutMs?: number;
  /** Never touch the network. */
  offline?: boolean;
  /** Use this tenant for the repo from now on (`tempa sync --tenant`); it must be logged in. */
  tenant?: string;
  /**
   * Use this control plane for the repo from now on (`tempa sync --endpoint`, TEMPA-113): its default tenant,
   * or `tenant` there. It must be logged in.
   */
  endpoint?: string;
  /** Ask the tenants again which one has the repo, even when the cached answer is fresh (`tempa sync`). */
  refreshTenant?: boolean;
}

export class NoProfileError extends Error {}

/** `15m`, `1h`, `30s`, `7d` → milliseconds. */
export function parseDuration(value: unknown): number | undefined {
  if (typeof value === "number" && value > 0) return value * 1000;
  if (typeof value !== "string") return undefined;
  const m = /^(\d+)\s*(s|m|h|d)$/.exec(value.trim());
  if (!m) return undefined;
  const unit = { s: 1000, m: 60_000, h: 3_600_000, d: 86_400_000 }[m[2] as "s" | "m" | "h" | "d"];
  return Number(m[1]) * unit;
}

export function syncIntervalMs(profile: Profile): number {
  return parseDuration(profile.settings?.sync_interval?.value) ?? DEFAULT_SYNC_INTERVAL_MS;
}

/**
 * The cached profile for this key, if it is still usable offline: same endpoint, not expired, and its
 * signature verifies against the cached discovery keys. No network.
 */
export function loadVerifiedCache(
  ctx: Context,
  endpoint: string,
  key: string,
  tenant?: string,
  rootOnly: boolean = isRootOnly(ctx, key),
): CachedProfile | undefined {
  const cached = readCachedProfile(ctx, key);
  if (!cached || cached.meta.endpoint !== endpoint || isExpired(ctx, cached.profile)) return undefined;
  // Fetched with another tenant's login (the repo moved to another tenant): not this tenant's profile.
  if (tenant !== undefined && cached.meta.tenant && cached.meta.tenant !== tenant) return undefined;
  // Strict mode's root rule (TEMPA-290): a team's profile cached before it applied is not used.
  if (rootOnly && cached.meta.matched_by !== "root") return undefined;
  // The keys pinned at login (TEMPA-237); a login from before pinning still has the cached discovery's.
  const keys = pinnedKeys(ctx, endpoint) ?? cachedDiscovery(ctx, endpoint)?.document.signing_keys;
  if (!keys) return undefined;
  try {
    verifyProfile(cached.profile, keys);
  } catch {
    return undefined;
  }
  return cached;
}

/**
 * Verify against the keys pinned at login (TEMPA-237). A key that is not pinned is taken only when the discovery
 * document (fetched again, the control plane may have rotated) has an endorsement of it signed by a pinned key;
 * it is pinned then. A login from before pinning pins the published keys the first time (trust on first use).
 */
async function verifyWithRotation(ctx: Context, endpoint: string, profile: Profile, timeoutMs?: number) {
  const keyId = profile.signature?.key_id ?? "";
  const pins = pinnedKeys(ctx, endpoint);
  if (!pins) {
    const discovery = await getDiscovery(ctx, endpoint, { timeoutMs });
    const known = discovery.signing_keys.some((k) => k.key_id === keyId);
    const keys = known
      ? discovery.signing_keys
      : (await getDiscovery(ctx, endpoint, { refresh: true, timeoutMs })).signing_keys;
    verifyProfile(profile, keys);
    pinKeys(ctx, endpoint, keys);
    return;
  }
  if (pins.some((k) => k.key_id === keyId)) return verifyProfile(profile, pins);
  const fresh = await getDiscovery(ctx, endpoint, { refresh: true, timeoutMs });
  const key = endorsedKey(fresh, pins, keyId);
  verifyProfile(profile, [key]);
  pinKeys(ctx, endpoint, [key]);
}

/**
 * A verification with the pinned keys never fetches the discovery document, while the Claude Code env block and
 * doctor read it from the cache. A login from a CLI that did not cache it at login gets it here, once; a network
 * failure only leaves it for the next sync.
 */
async function ensureDiscoveryCached(ctx: Context, endpoint: string, timeoutMs?: number): Promise<void> {
  if (cachedDiscovery(ctx, endpoint)) return;
  try {
    await getDiscovery(ctx, endpoint, { timeoutMs });
  } catch {
    // The profile is verified already; the cache is filled at a later sync.
  }
}

/**
 * The signature covers the profile's tenant and repo (TEMPA-237): one signed for another tenant than the login's,
 * or for another repo than the one asked about, is refused, so a valid profile cannot be replayed elsewhere.
 */
function checkBinding(profile: Profile, tenant: string, repo: RepoContext): void {
  if (profile.tenant.id !== tenant)
    throw new SignatureError(`The profile is signed for tenant ${profile.tenant.id}, not ${tenant}`);
  const asked = repo.repo?.toLowerCase();
  const signed = profile.repo?.toLowerCase();
  if (asked && signed && asked !== signed)
    throw new SignatureError(`The profile is signed for ${profile.repo}, not ${repo.repo}`);
}

/** Fetch from the control plane, verify, cache. Throws on any failure (network, auth, signature). */
export async function fetchProfile(
  ctx: Context,
  endpoint: string,
  repo: RepoContext,
  timeoutMs?: number,
  tenant?: string,
  rootOnly = false,
): Promise<CachedProfile> {
  const creds = loadCredentials(ctx, tenant, endpoint);
  if (!creds) {
    const others = listEndpoints(ctx).filter((e) => e !== endpoint);
    throw new AuthError(
      "not-logged-in",
      others.length
        ? `Logged in to ${others.join(", ")}, not to ${endpoint}. Run 'tempa login --endpoint ${endpoint}'.`
        : NOT_LOGGED_IN,
    );
  }
  const query = new URLSearchParams({ harness: HARNESS });
  if (repo.remote) query.set("repo", repo.remote);
  const res = await authedRequest<Profile>(ctx, `/profile?${query}`, {
    timeoutMs,
    tenant,
    endpoint,
    headers: rootOnly ? { [ROOT_ONLY_HEADER]: "1" } : {},
  });
  // Strict mode's root rule (TEMPA-290): a server that does not know the header picks a team; not used then.
  if (rootOnly && res.headers.get("x-tempa-matched-by") !== "root")
    throw new SignatureError("The control plane did not apply the root rule; update tempa-api");
  const profile = res.body;
  if (!profile || typeof profile !== "object" || typeof profile.version !== "string") {
    throw new SignatureError("The control plane returned something that is not a profile");
  }
  await verifyWithRotation(ctx, endpoint, profile, timeoutMs);
  await ensureDiscoveryCached(ctx, endpoint, timeoutMs);
  checkBinding(profile, tenantOf(creds), repo);
  if (isExpired(ctx, profile))
    throw new SignatureError(`The control plane sent an expired profile (${profile.expires_at})`);
  rememberCliUpdate(ctx, loginKey(endpoint, tenantOf(creds)), res.headers);
  // The tenant's offline default, apart from the profile cache, for a session without a profile (TEMPA-224).
  rememberFailMode(ctx, loginKey(endpoint, tenantOf(creds)), profile);
  const meta: CacheMeta = {
    repo_key: repo.key,
    remote: repo.remote,
    endpoint,
    fetched_at: new Date(ctx.now()).toISOString(),
    profile_version: profile.version,
    expires_at: profile.expires_at,
    node: res.headers.get("x-tempa-node"),
    matched_by: res.headers.get("x-tempa-matched-by"),
    etag: res.headers.get("etag"),
    tenant: tenantOf(creds),
  };
  return writeCachedProfile(ctx, profile, meta);
}

/**
 * The profile for `repo`: from the cache when it is fresh enough (or `offline`), else from the control plane,
 * falling back to a still-valid cache when the control plane fails.
 */
export async function syncProfile(
  ctx: Context,
  repo: RepoContext,
  options: SyncOptions = {},
): Promise<SyncResult> {
  const choice = await repoTenant(ctx, repo, options);
  // Strict mode's root rule (TEMPA-290): the default tenant's root profile, asked for as such.
  const rootOnly = choice ? choice.how === "unregistered" : isRootOnly(ctx, repo.key);
  // The repo's control plane: the one it was pinned to (`tempa sync --endpoint`, TEMPA-113), else the default.
  const endpoint = choice?.endpoint ?? resolveEndpoint(ctx).endpoint;
  const tenant = choice?.tenant;
  const withTenant = choice ? { tenant: choice } : {};
  const cached = loadVerifiedCache(ctx, endpoint, repo.key, tenant, rootOnly);
  if (cached) {
    const age = ctx.now() - Date.parse(cached.meta.fetched_at);
    if (options.offline || (options.maxAgeMs !== undefined && age >= 0 && age < options.maxAgeMs)) {
      return { ...cached, source: "cache", repo, ...withTenant };
    }
  } else if (options.offline) {
    throw new NoProfileError("No valid cached profile for this repo");
  }
  try {
    const fresh = await fetchProfile(ctx, endpoint, repo, options.timeoutMs, tenant, rootOnly);
    return { ...fresh, source: "remote", repo, ...withTenant };
  } catch (err) {
    if (cached) return { ...cached, source: "cache", repo, remoteError: err as Error, ...withTenant };
    throw err;
  }
}

/** The tenant for the repo (TEMPA-066): the one chosen now, else resolved from the logged-in tenants. */
async function repoTenant(
  ctx: Context,
  repo: RepoContext,
  options: SyncOptions,
): Promise<RepoTenant | undefined> {
  if (options.endpoint !== undefined || options.tenant !== undefined) {
    const endpoint = options.endpoint !== undefined ? normalizeEndpoint(options.endpoint) : undefined;
    const tenant = options.tenant ?? defaultTenant(ctx, endpoint);
    const flags = `${endpoint ? ` --endpoint ${endpoint}` : ""}${options.tenant ? ` --tenant ${options.tenant}` : ""}`;
    if (tenant === undefined || !loginFor(ctx, tenant, endpoint)) {
      const what = options.tenant ? `tenant ${options.tenant}` : "it";
      throw new AuthError(
        "not-logged-in",
        `Not logged in to ${what}${endpoint ? ` on ${endpoint}` : ""}. Run 'tempa login${flags}'.`,
      );
    }
    return chooseRepoTenant(ctx, repo.key, tenant, endpoint);
  }
  try {
    return await resolveRepoTenant(ctx, repo, {
      ...(options.timeoutMs !== undefined ? { timeoutMs: options.timeoutMs } : {}),
      ...(options.refreshTenant ? { refresh: true } : {}),
      ...(options.offline ? { offline: true } : {}),
    });
  } catch {
    return undefined; // the default login, as before
  }
}
