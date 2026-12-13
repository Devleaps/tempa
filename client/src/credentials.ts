// ~/.tempa/credentials.json: the device's logins, per control plane (endpoint) and tenant, readable by the user
// only.
//
// A device token is for exactly one tenant of one control plane, but a laptop can hold logins for several
// tenants (TEMPA-066) on several control plane endpoints (TEMPA-113: a dedicated installation next to the
// shared one, dev next to prd). The file stays readable by older CLIs:
//
// - the top level is the default login of the default endpoint, with the same fields a single login always
//   had (CLI 0.1.x reads only this);
// - `tenants` holds the default endpoint's other logins, keyed by tenant id (TEMPA-066 CLIs read these too);
// - `endpoints` holds every other endpoint: `{"<endpoint>": {"default": "<tenant>", "tenants": {...}}}`.
//
// Every login names its own `endpoint`, so reading does not depend on where a login sits: an old file (one
// login, no tenant; its tenant comes from the token) and a TEMPA-066 file (no `endpoints`) are migrated on read
// and rewritten in this layout at the next write. The default endpoint is the one `tempa` talks to
// (config.ts: managed file, ~/.tempa/config.json, the built-in default). An older CLI that rewrites the file
// keeps the top-level login (and, for a TEMPA-066 CLI, `tenants`); it may drop the rest.
import { rmSync } from "node:fs";
import { join } from "node:path";

import { ConfigError, normalizeEndpoint, resolveEndpoint } from "./config.js";
import type { Context } from "./context.js";
import { ensurePrivateDir, readJsonFile, writeJsonAtomic } from "./fsutil.js";

export interface Credentials {
  endpoint: string;
  api_url: string;
  token_endpoint: string;
  access_token: string;
  refresh_token: string;
  /** ISO time the access token expires. */
  expires_at: string;
  device_id: string;
  user: { id: string; email: string; name?: string | null };
  logged_in_at: string;
  /** The tenant the device token is for; absent in files written before TEMPA-066. */
  tenant?: string;
}

/** What the token endpoint returns on success. */
export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  refresh_token: string;
  device_id: string;
  /** The tenant the device was logged in to (tempa-api since TEMPA-066). */
  tenant?: string;
  user: { id: string; email: string; name?: string | null };
}

/** The tenant of a login whose tenant is unknown (an old file with a token that names none). */
export const UNKNOWN_TENANT = "default";

/** One endpoint's logins, by tenant, and which one is its default (the sign-in's own tenant). */
export interface CredentialStore {
  default?: string;
  logins: Record<string, Credentials>;
}

/** Every endpoint's logins, by endpoint. */
export type AllLogins = Record<string, CredentialStore>;

interface EndpointSection {
  default?: string;
  tenants?: Record<string, Credentials>;
}

interface CredentialsFile extends Partial<Credentials> {
  tenants?: Record<string, Credentials>;
  endpoints?: Record<string, EndpointSection>;
}

export function credentialsPath(ctx: Context): string {
  return join(ctx.tempaHome, "credentials.json");
}

/** The `tid` claim of a device token, without verifying it (only to name a login from an old file). */
export function tokenTenant(token: string): string | undefined {
  const payload = token.split(".")[1];
  if (!payload) return undefined;
  try {
    const claims = JSON.parse(Buffer.from(payload, "base64url").toString("utf8")) as { tid?: unknown };
    return typeof claims.tid === "string" && claims.tid ? claims.tid : undefined;
  } catch {
    return undefined;
  }
}

export function tenantOf(creds: Credentials): string {
  return creds.tenant ?? tokenTenant(creds.access_token) ?? UNKNOWN_TENANT;
}

function usable(creds: Partial<Credentials> | undefined): creds is Credentials {
  return !!creds?.access_token && !!creds.refresh_token && typeof creds.endpoint === "string";
}

function sameEndpoint(value: string): string {
  try {
    return normalizeEndpoint(value);
  } catch {
    return value;
  }
}

/** The endpoint `tempa` talks to by default; undefined when the settings cannot be read. */
export function defaultEndpoint(ctx: Context): string | undefined {
  try {
    return resolveEndpoint(ctx).endpoint;
  } catch (err) {
    if (err instanceof ConfigError) return undefined;
    throw err;
  }
}

/** Every login of every endpoint. A missing or unreadable file is no logins; older layouts migrate on read. */
export function readAll(ctx: Context): AllLogins {
  let file: CredentialsFile | undefined;
  try {
    file = readJsonFile<CredentialsFile>(credentialsPath(ctx));
  } catch {
    file = undefined;
  }
  const all: AllLogins = {};
  if (!file || typeof file !== "object") return all;
  const add = (creds: Credentials, tenant: string, makeDefault: boolean) => {
    const endpoint = sameEndpoint(creds.endpoint);
    const store = (all[endpoint] ??= { logins: {} });
    if (store.logins[tenant]) return; // the first place a login appears wins
    store.logins[tenant] = { ...creds, endpoint, tenant };
    if (makeDefault && !store.default) store.default = tenant;
  };
  const { tenants, endpoints, ...top } = file;
  if (usable(top)) add(top, tenantOf(top), true);
  for (const [tenant, creds] of Object.entries(tenants ?? {})) {
    // TEMPA-066 wrote the default endpoint's other tenants here, each with its endpoint.
    const withEndpoint = { ...creds, endpoint: creds?.endpoint ?? top.endpoint } as Partial<Credentials>;
    if (usable(withEndpoint)) add(withEndpoint, tenant, false);
  }
  for (const [endpoint, section] of Object.entries(endpoints ?? {})) {
    for (const [tenant, creds] of Object.entries(section?.tenants ?? {})) {
      const withEndpoint = { ...creds, endpoint } as Partial<Credentials>;
      if (usable(withEndpoint)) add(withEndpoint, tenant, tenant === section.default);
    }
  }
  for (const store of Object.values(all)) {
    if (!store.default || !store.logins[store.default]) store.default = Object.keys(store.logins).sort()[0];
  }
  return all;
}

export function writeAll(ctx: Context, all: AllLogins): void {
  const endpoints = Object.keys(all)
    .filter((e) => Object.keys(all[e]?.logins ?? {}).length)
    .sort();
  if (!endpoints.length) {
    rmSync(credentialsPath(ctx), { force: true });
    return;
  }
  const home = defaultEndpoint(ctx);
  const file: CredentialsFile = {};
  const others: Record<string, EndpointSection> = {};
  for (const endpoint of endpoints) {
    const store = all[endpoint] as CredentialStore;
    const tenants = Object.keys(store.logins).sort();
    const first = store.default && store.logins[store.default] ? store.default : (tenants[0] as string);
    if (endpoint === home) {
      const rest: Record<string, Credentials> = {};
      for (const t of tenants) if (t !== first) rest[t] = store.logins[t] as Credentials;
      Object.assign(file, store.logins[first], Object.keys(rest).length ? { tenants: rest } : {});
    } else {
      others[endpoint] = { default: first, tenants: { ...store.logins } };
    }
  }
  if (Object.keys(others).length) file.endpoints = others;
  ensurePrivateDir(ctx.tempaHome);
  writeJsonAtomic(credentialsPath(ctx), file, { mode: 0o600, dirMode: 0o700 });
}

/** The logins of one endpoint: `endpoint`, else the default endpoint. */
export function readStore(ctx: Context, endpoint?: string): CredentialStore {
  const where = endpoint !== undefined ? sameEndpoint(endpoint) : defaultEndpoint(ctx);
  const store = where !== undefined ? readAll(ctx)[where] : undefined;
  return store ?? { logins: {} };
}

/** The endpoints this laptop has logins for, the default endpoint first. */
export function listEndpoints(ctx: Context): string[] {
  const home = defaultEndpoint(ctx);
  return Object.keys(readAll(ctx)).sort((a, b) => (a === home ? -1 : b === home ? 1 : a.localeCompare(b)));
}

/** The default tenant of an endpoint (the default one when not given): the one its sign-in belongs to. */
export function defaultTenant(ctx: Context, endpoint?: string): string | undefined {
  return readStore(ctx, endpoint).default;
}

/** Every login of an endpoint (the default one when not given), its default first, then by tenant id. */
export function listLogins(ctx: Context, endpoint?: string): Credentials[] {
  const store = readStore(ctx, endpoint);
  return Object.values(store.logins).sort((a, b) =>
    a.tenant === store.default ? -1 : b.tenant === store.default ? 1 : tenantOf(a).localeCompare(tenantOf(b)),
  );
}

/**
 * The login for `tenant` on `endpoint` (the default endpoint when not given), or that endpoint's default login
 * when no tenant is given (or the tenant has none).
 */
export function loadCredentials(ctx: Context, tenant?: string, endpoint?: string): Credentials | undefined {
  const store = readStore(ctx, endpoint);
  if (tenant !== undefined && store.logins[tenant]) return store.logins[tenant];
  return store.default ? store.logins[store.default] : undefined;
}

/** The login for exactly `tenant` on `endpoint` (the default endpoint when not given), never another's. */
export function loginFor(ctx: Context, tenant: string, endpoint?: string): Credentials | undefined {
  return readStore(ctx, endpoint).logins[tenant];
}

/**
 * Store a login under its endpoint and tenant, next to every other login. `makeDefault` makes it its endpoint's
 * default (a plain `tempa login`); an endpoint's first login is always its default.
 */
export function saveCredentials(
  ctx: Context,
  creds: Credentials,
  options: { makeDefault?: boolean } = {},
): void {
  const all = readAll(ctx);
  const tenant = tenantOf(creds);
  const endpoint = sameEndpoint(creds.endpoint);
  const store = (all[endpoint] ??= { logins: {} });
  store.logins[tenant] = { ...creds, endpoint, tenant };
  if (options.makeDefault || !store.default || !store.logins[store.default]) store.default = tenant;
  writeAll(ctx, all);
}

/**
 * Forget logins: `tenant` on `endpoint` (the default endpoint when not given), every login of `endpoint` when
 * no tenant is given, or every login of every endpoint when neither is. When an endpoint's default goes, its
 * first remaining tenant becomes the default. Returns whether there was something to forget.
 */
export function deleteCredentials(ctx: Context, tenant?: string, endpoint?: string): boolean {
  const all = readAll(ctx);
  if (tenant === undefined && endpoint === undefined) {
    const existed = Object.keys(all).length > 0;
    rmSync(credentialsPath(ctx), { force: true });
    return existed;
  }
  const where = endpoint !== undefined ? sameEndpoint(endpoint) : defaultEndpoint(ctx);
  const store = where !== undefined ? all[where] : undefined;
  if (!store || where === undefined) return false;
  if (tenant === undefined) {
    delete all[where];
  } else {
    if (!store.logins[tenant]) return false;
    delete store.logins[tenant];
    if (store.default === tenant) store.default = Object.keys(store.logins).sort()[0];
    if (!Object.keys(store.logins).length) delete all[where];
  }
  writeAll(ctx, all);
  return true;
}

export function credentialsFromTokens(
  ctx: Context,
  tokens: TokenResponse,
  base: Pick<Credentials, "endpoint" | "api_url" | "token_endpoint"> & {
    logged_in_at?: string;
    tenant?: string;
  },
): Credentials {
  const tenant = tokens.tenant ?? base.tenant ?? tokenTenant(tokens.access_token);
  return {
    endpoint: base.endpoint,
    api_url: base.api_url,
    token_endpoint: base.token_endpoint,
    access_token: tokens.access_token,
    refresh_token: tokens.refresh_token,
    expires_at: new Date(ctx.now() + tokens.expires_in * 1000).toISOString(),
    device_id: tokens.device_id,
    user: tokens.user,
    logged_in_at: base.logged_in_at ?? new Date(ctx.now()).toISOString(),
    ...(tenant ? { tenant } : {}),
  };
}
