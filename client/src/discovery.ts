// GET {endpoint}/.well-known/tempa.json: everything else is found from the one base URL.
import { createHash } from "node:crypto";
import { join } from "node:path";

import type { Context } from "./context.js";
import { readJsonLenient, writeJsonAtomic } from "./fsutil.js";
import { requestJson } from "./http.js";
import { isSecureUrl, sameOrigin } from "./urls.js";

export interface SigningKey {
  key_id: string;
  alg: string;
  /** Raw 32-byte Ed25519 public key, base64url. */
  public_key: string;
}

export interface Discovery {
  issuer: string;
  api_version: string;
  api_url: string;
  web_url?: string;
  mcp_url?: string;
  otel_endpoint?: string;
  device_authorization_endpoint: string;
  token_endpoint: string;
  signing_keys: SigningKey[];
  /**
   * A new signing key, signed by an older one (TEMPA-237): `{kind: "tempa-key-endorsement", key_id, public_key}`
   * with the old key's `signature`. The CLI takes a key it did not pin at login only with one of these.
   */
  key_endorsements?: KeyEndorsement[];
  /** The installation's CLI policy (TEMPA-114); `min_version` absent from an older control plane. */
  cli?: { latest_version?: string | null; min_version?: string | null; package?: string };
  /** What the installation runs (TEMPA-320); absent from an older control plane. */
  edition?: "community" | "enterprise" | "cloud";
  /** The active modules with their versions (TEMPA-320). */
  modules?: { id: string; version: string }[];
  /** The features the active modules add (TEMPA-320). */
  features?: string[];
}

export interface KeyEndorsement {
  kind: "tempa-key-endorsement";
  key_id: string;
  public_key: string;
  signature: { alg: string; key_id: string; value: string };
}

export class DiscoveryError extends Error {}

/** The control plane's own addresses: on the endpoint's origin, so tokens never go elsewhere (TEMPA-237). */
const SAME_ORIGIN = [
  "api_url",
  "device_authorization_endpoint",
  "token_endpoint",
  "mcp_url",
  "issuer",
] as const;
/** Addresses that may be elsewhere (the web app, the OTLP collector), but never over plain http. */
const SECURE = ["web_url", "otel_endpoint"] as const;

function checkUrls(d: Discovery, endpoint: string): void {
  for (const key of SAME_ORIGIN) {
    const value = d[key];
    if (value !== undefined && !(isSecureUrl(value) && sameOrigin(value, endpoint)))
      throw new DiscoveryError(`${discoveryUrl(endpoint)}: ${key} ${value} is not on ${endpoint}`);
  }
  for (const key of SECURE) {
    const value = d[key];
    if (value !== undefined && !isSecureUrl(value))
      throw new DiscoveryError(`${discoveryUrl(endpoint)}: ${key} ${value} is not an https URL`);
  }
}

export function discoveryUrl(endpoint: string): string {
  return `${endpoint.replace(/\/+$/, "")}/.well-known/tempa.json`;
}

export function parseDiscovery(value: unknown, endpoint: string): Discovery {
  const d = value as Partial<Discovery> | null;
  const missing = (["api_url", "device_authorization_endpoint", "token_endpoint"] as const).filter(
    (k) => typeof d?.[k] !== "string",
  );
  if (!d || typeof d !== "object" || missing.length || !Array.isArray(d.signing_keys)) {
    throw new DiscoveryError(
      `${discoveryUrl(endpoint)} is not a Tempa discovery document${missing.length ? ` (missing ${missing.join(", ")})` : ""}`,
    );
  }
  checkUrls(d as Discovery, endpoint);
  return d as Discovery;
}

export async function fetchDiscovery(ctx: Context, endpoint: string, timeoutMs = 10_000): Promise<Discovery> {
  const { body } = await requestJson<unknown>(ctx.fetch, discoveryUrl(endpoint), { timeoutMs });
  return parseDiscovery(body, endpoint);
}

// --- cache --------------------------------------------------------------------------------------------

/** Refetch the discovery document after this long, or at once when a profile names an unknown key. */
export const DISCOVERY_MAX_AGE_MS = 24 * 3600 * 1000;

interface CachedDiscovery {
  endpoint: string;
  fetched_at: string;
  document: Discovery;
}

/**
 * Where an endpoint's discovery document is cached: one file per endpoint (TEMPA-113), so logins to several
 * control planes each verify their profiles offline. `cache/discovery.json` is the one file of older CLIs.
 */
export function discoveryCachePath(ctx: Context, endpoint?: string): string {
  if (endpoint === undefined) return join(ctx.tempaHome, "cache", "discovery.json");
  const id = createHash("sha256").update(endpoint).digest("hex").slice(0, 16);
  return join(ctx.tempaHome, "cache", "discovery", `${id}.json`);
}

/** Keep a discovery document just fetched: doctor and the Claude Code env block read it from the cache. */
export function cacheDiscovery(ctx: Context, endpoint: string, document: Discovery): void {
  writeJsonAtomic(
    discoveryCachePath(ctx, endpoint),
    { endpoint, fetched_at: new Date(ctx.now()).toISOString(), document } satisfies CachedDiscovery,
    { dirMode: 0o700 },
  );
}

export function cachedDiscovery(ctx: Context, endpoint: string): CachedDiscovery | undefined {
  for (const path of [discoveryCachePath(ctx, endpoint), discoveryCachePath(ctx)]) {
    const cached = readJsonLenient<CachedDiscovery>(path);
    if (cached?.endpoint === endpoint && cached.document) return cached;
  }
  return undefined;
}

/**
 * The discovery document from the cache when it is young enough, else from the network (falling back to
 * an old cached copy when the network fails, so signatures can still be checked offline).
 */
export async function getDiscovery(
  ctx: Context,
  endpoint: string,
  options: { refresh?: boolean; timeoutMs?: number } = {},
): Promise<Discovery> {
  const cached = cachedDiscovery(ctx, endpoint);
  const age = cached ? ctx.now() - Date.parse(cached.fetched_at) : Infinity;
  if (cached && !options.refresh && age >= 0 && age < DISCOVERY_MAX_AGE_MS) return cached.document;
  try {
    const document = await fetchDiscovery(ctx, endpoint, options.timeoutMs);
    cacheDiscovery(ctx, endpoint, document);
    return document;
  } catch (err) {
    if (cached) return cached.document;
    throw err;
  }
}
