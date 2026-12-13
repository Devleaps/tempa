// Which of the laptop's logins a repo uses (TEMPA-066), cached in ~/.tempa/repo-tenants.json.
//
// A person can be logged in to several tenants (one device token each). A repo belongs to the tenant whose
// repo registry contains it: the CLI asks every tenant it is logged in to (`GET /v1/repos/resolve`) and
// remembers the answer for a day. A repo no tenant registered (and a directory outside git) uses the default
// tenant, the one the sign-in itself belongs to. A repo registered in two of the person's tenants: a choice made
// with `tempa sync --tenant <id>` wins and is kept; else the default tenant when it is one of them, else the
// first by id, and the CLI says how to choose. Hooks never ask the network: they read the cached answer.
//
// Strict mode (TEMPA-290): when one of the person's tenants answers `strict_repos`, a repo none of them
// registered (or a directory outside git), and a repo several registered that the person did not choose, get the
// root rule: the default tenant's root profile (its top-level standards, guardrails and settings, no team's),
// asked for with `X-Tempa-Root-Only: 1`, so the server serves it without MCP endpoints and with telemetry off.
// Tempa keeps deciding tool calls with it; no telemetry token and no MCP session are asked for, and the repo's
// spooled events are dropped. With one login there is no other tenant to keep apart, so it does not apply.
// Which tenants are strict is remembered per login in ~/.tempa/strict-tenants.json, so the hooks decide without
// the network and a repo nothing is cached for yet gets the root rule too.
import { join } from "node:path";

import { authedRequest } from "./auth.js";
import { repoKey } from "./cache.js";
import { loginKey } from "./cli-version.js";
import { resolveEndpoint } from "./config.js";
import type { Context } from "./context.js";
import { defaultEndpoint, defaultTenant, listLogins, readStore, tenantOf } from "./credentials.js";
import { readJsonLenient, writeJsonAtomic } from "./fsutil.js";
import { HttpError } from "./http.js";
import { normalizeRemote } from "./repo.js";

/** How long a resolved (not chosen) answer is trusted before the tenants are asked again. */
export const RESOLVE_MAX_AGE_MS = 24 * 3_600_000;

export type TenantChoice =
  /** The only login on this laptop. */
  | "only-login"
  /** Registered in exactly this one of the person's tenants. */
  | "registered"
  /** Registered in several: picked by the rule, `candidates` lists them. */
  | "ambiguous"
  /** Registered in none of them (or outside git): the default tenant. */
  | "default"
  /** Chosen with `tempa sync --tenant`. */
  | "chosen"
  /**
   * Strict mode (TEMPA-290): registered in none of them, or in several and not chosen; the default tenant's
   * root profile (the root rule).
   */
  | "unregistered";

export interface RepoTenant {
  tenant: string;
  how: TenantChoice;
  /** The tenants that registered the repo, when there were several. */
  candidates?: string[];
  resolved_at: string;
  /**
   * The control plane the repo was pinned to with `tempa sync --endpoint` (TEMPA-113); absent: the default
   * endpoint, whichever that is.
   */
  endpoint?: string;
}

/** Which login a repo uses: an endpoint and a tenant there. */
export interface RepoLogin {
  endpoint: string;
  tenant: string;
  /** Strict mode's root rule (TEMPA-290): the profile and decisions come from the tenant's root node. */
  rootOnly?: true;
}

/** What asks the server for the root rule (TEMPA-290) on `/v1/profile` and `/v1/decide`. */
export const ROOT_ONLY_HEADER = "X-Tempa-Root-Only";

/** The headers a request for this login carries: the root rule's, or none. */
export function rootOnlyHeaders(login: RepoLogin | undefined): Record<string, string> {
  return login?.rootOnly ? { [ROOT_ONLY_HEADER]: "1" } : {};
}

function mapPath(ctx: Context): string {
  return join(ctx.tempaHome, "repo-tenants.json");
}

function readMap(ctx: Context): Record<string, RepoTenant> {
  const map = readJsonLenient<Record<string, RepoTenant>>(mapPath(ctx));
  return map && typeof map === "object" ? map : {};
}

function writeMap(ctx: Context, map: Record<string, RepoTenant>): void {
  try {
    writeJsonAtomic(mapPath(ctx), map, { dirMode: 0o700 });
  } catch {
    // the mapping is a cache: the next sync asks again
  }
}

/** The cache key of a remote: what `repoContext` uses (normalised, else raw, else the default team). */
export function remoteKey(remote: string | null): string {
  return repoKey(normalizeRemote(remote) ?? remote);
}

/**
 * Pure: the tenant for a repo that `registered` tenants have in their registry. Deterministic: the default
 * tenant when it is one of them, else the first by id. In strict mode (TEMPA-290) none, or several, is the
 * default tenant's root rule.
 */
export function pickTenant(
  registered: string[],
  fallback: string,
  strict = false,
): Pick<RepoTenant, "tenant" | "how" | "candidates"> {
  const sorted = [...new Set(registered)].sort();
  if (sorted.length === 1) return { tenant: sorted[0] as string, how: "registered" };
  if (strict)
    return sorted.length
      ? { tenant: fallback, how: "unregistered", candidates: sorted }
      : { tenant: fallback, how: "unregistered" };
  if (sorted.length === 0) return { tenant: fallback, how: "default" };
  return {
    tenant: sorted.includes(fallback) ? fallback : (sorted[0] as string),
    how: "ambiguous",
    candidates: sorted,
  };
}

// --- strict mode (TEMPA-290) ---------------------------------------------------------------------------------

function strictPath(ctx: Context): string {
  return join(ctx.tempaHome, "strict-tenants.json");
}

function readStrict(ctx: Context): Record<string, boolean> {
  const map = readJsonLenient<Record<string, boolean>>(strictPath(ctx));
  return map && typeof map === "object" ? map : {};
}

/** Remember what tenants answered about strict mode; a tenant that said nothing (an older server) is off. */
function rememberStrict(
  ctx: Context,
  endpoint: string,
  answers: { tenant: string; strict: boolean }[],
): void {
  const map = readStrict(ctx);
  const next = { ...map };
  for (const { tenant, strict } of answers) {
    if (strict) next[loginKey(endpoint, tenant)] = true;
    else delete next[loginKey(endpoint, tenant)];
  }
  if (JSON.stringify(next) === JSON.stringify(map)) return;
  try {
    writeJsonAtomic(strictPath(ctx), next, { dirMode: 0o700 });
  } catch {
    // a cache: the next answer writes it again
  }
}

/** Whether one of these logins of `endpoint` was last known to ask for strict mode. */
function knownStrict(ctx: Context, endpoint: string, tenants: Iterable<string>): boolean {
  const map = readStrict(ctx);
  return [...tenants].some((tenant) => map[loginKey(endpoint, tenant)] === true);
}

/** A cached answer the default tenant picked (none or several registered) gets the root rule once strict mode is on. */
function underStrict(answer: RepoTenant, strict: boolean, fallback: string | undefined): RepoTenant {
  if (!strict || (answer.how !== "default" && answer.how !== "ambiguous")) return answer;
  const { candidates, resolved_at } = answer;
  return {
    tenant: fallback ?? answer.tenant,
    how: "unregistered",
    ...(candidates ? { candidates } : {}),
    resolved_at,
  };
}

function repoAccess(ctx: Context, key: string): RepoLogin | undefined {
  const cached = readMap(ctx)[key];
  if (cached?.endpoint !== undefined && readStore(ctx, cached.endpoint).logins[cached.tenant]) {
    return { endpoint: cached.endpoint, tenant: cached.tenant };
  }
  const endpoint = defaultEndpoint(ctx);
  if (endpoint === undefined) return undefined;
  const store = readStore(ctx, endpoint);
  const tenants = Object.keys(store.logins);
  // With one login there is no other tenant to keep apart: strict mode decides between several only.
  const several = tenants.length > 1;
  const strict = several && knownStrict(ctx, endpoint, tenants);
  const home =
    cached && cached.endpoint === undefined ? underStrict(cached, strict, store.default) : undefined;
  // The root rule (TEMPA-290): an unregistered or unchosen repo, or one nothing is resolved for yet.
  const root = several && (home ? home.how === "unregistered" : strict);
  if (root)
    return store.default !== undefined ? { endpoint, tenant: store.default, rootOnly: true } : undefined;
  if (home && store.logins[home.tenant]) return { endpoint, tenant: home.tenant };
  return store.default !== undefined ? { endpoint, tenant: store.default } : undefined;
}

/**
 * The login a repo uses, without the network (hooks, the MCP proxy, telemetry): the repo's pinned endpoint
 * (`tempa sync --endpoint`, TEMPA-113) while it has the pinned login, else the default endpoint: its cached
 * answer while that login exists, else its default tenant. Undefined when not logged in there at all. In strict
 * mode's root rule (TEMPA-290) the default tenant's login, with `rootOnly`.
 */
export function loginForRepo(ctx: Context, key: string): RepoLogin | undefined {
  return repoAccess(ctx, key);
}

/** Strict mode's root rule applies to this repo (TEMPA-290): no tenant registered it, or several did, unchosen. */
export function isRootOnly(ctx: Context, key: string): boolean {
  return repoAccess(ctx, key)?.rootOnly === true;
}

/** A request strict mode's root rule does not make for a repo (TEMPA-290): no telemetry, no MCP session. */
export class RootOnlyError extends Error {
  constructor(repo: string) {
    super(
      `${repo} is not registered in the tenant whose top-level rules apply (strict mode): ` +
        "no MCP tools or telemetry for it.",
    );
  }
}

/** What to tell the developer about a repo under strict mode's root rule, if anything. */
export function rootRuleNotice(repo: string, choice: RepoTenant | undefined): string | undefined {
  if (choice?.how !== "unregistered") return undefined;
  const applies =
    `strict mode is on, so only the top-level rules of ${choice.tenant} apply here (its standards, ` +
    "guardrails and settings; no team's, no MCP tools, no telemetry).";
  if (choice.candidates?.length)
    return (
      `${repo} is registered in several of your tenants (${choice.candidates.join(", ")}) and ${applies} ` +
      "Run 'tempa sync --tenant <id>' in the repo to choose."
    );
  return (
    `${repo} is not registered in any of your tenants and ${applies} Ask the platform team of the tenant ` +
    "it belongs to to register it, then run 'tempa sync'."
  );
}

/**
 * The login for a remote's requests (telemetry token, MCP session); undefined: the default login, as before.
 * Throws under strict mode's root rule: the tenant may not own the repo, so none of these are asked for.
 */
export function requireLoginForRemote(ctx: Context, remote: string | null): RepoLogin | undefined {
  const login = repoAccess(ctx, remoteKey(remote));
  if (login?.rootOnly) throw new RootOnlyError(normalizeRemote(remote) ?? remote ?? "This directory");
  return login;
}

/** The control plane a repo uses: its pinned endpoint while logged in there, else the default endpoint. */
export function repoEndpoint(ctx: Context, key: string): string {
  return loginForRepo(ctx, key)?.endpoint ?? resolveEndpoint(ctx).endpoint;
}

export function loginForRemote(ctx: Context, remote: string | null): RepoLogin | undefined {
  return loginForRepo(ctx, remoteKey(remote));
}

/** The tenant of the login a repo uses (see `loginForRepo`). */
export function tenantForRepo(ctx: Context, key: string): string | undefined {
  return loginForRepo(ctx, key)?.tenant;
}

export function tenantForRemote(ctx: Context, remote: string | null): string | undefined {
  return tenantForRepo(ctx, remoteKey(remote));
}

/**
 * `tempa sync --tenant` (and `--endpoint`, TEMPA-113): this repo uses this tenant (of this endpoint) from now
 * on, whatever the registries say. Without `endpoint`, or with the default one, the choice follows the default
 * endpoint.
 */
export function chooseRepoTenant(ctx: Context, key: string, tenant: string, endpoint?: string): RepoTenant {
  const pinned = endpoint !== undefined && endpoint !== defaultEndpoint(ctx) ? { endpoint } : {};
  const choice: RepoTenant = {
    tenant,
    how: "chosen",
    resolved_at: new Date(ctx.now()).toISOString(),
    ...pinned,
  };
  writeMap(ctx, { ...readMap(ctx), [key]: choice });
  return choice;
}

/**
 * Forget resolved answers (a login changed which tenants there are): all of them, or only those for `tenant`
 * on `endpoint` (the default endpoint when not given), or everything pinned to `endpoint` when no tenant is
 * given. Choices made with `tempa sync --tenant` stay, except for a login that is gone. Repos under strict mode's
 * root rule are asked about again whenever a login of their endpoint goes (TEMPA-290): the rest may not be strict.
 */
export function forgetRepoTenants(ctx: Context, tenant?: string, endpoint?: string): void {
  const map = readMap(ctx);
  const home = defaultEndpoint(ctx);
  const on = (v: RepoTenant) => (v.endpoint ?? home) === (endpoint ?? home);
  const gone = (v: RepoTenant): boolean => {
    if (tenant === undefined && endpoint === undefined) return v.how !== "chosen";
    if (tenant === undefined) return on(v);
    return on(v) && (v.tenant === tenant || v.how === "unregistered");
  };
  const kept = Object.fromEntries(Object.entries(map).filter(([, v]) => !gone(v)));
  if (Object.keys(kept).length !== Object.keys(map).length) writeMap(ctx, kept);
  const where = endpoint ?? home;
  if (tenant !== undefined && where !== undefined) rememberStrict(ctx, where, [{ tenant, strict: false }]);
}

interface Resolve {
  registered: boolean;
  /** The tenant's strict mode (TEMPA-290); absent from a server before it: off. */
  strict_repos?: boolean;
}

/**
 * The tenant for a repo, asking each logged-in tenant when the cached answer is missing, stale or `refresh`
 * is set. Never throws for a tenant that cannot answer: an answer is cached only when every tenant answered.
 * In strict mode (TEMPA-290) a repo no tenant can be picked for is `unregistered` (the root rule), also when a
 * tenant did not answer: an unreachable tenant never opens a repo to the default tenant's team profile.
 */
export async function resolveRepoTenant(
  ctx: Context,
  repo: { key: string; remote: string | null },
  options: { timeoutMs?: number; refresh?: boolean; offline?: boolean } = {},
): Promise<RepoTenant | undefined> {
  const pinned = readMap(ctx)[repo.key];
  if (pinned?.endpoint !== undefined && readStore(ctx, pinned.endpoint).logins[pinned.tenant]) return pinned;
  // Everything else is resolved among the default endpoint's logins.
  const logins = listLogins(ctx);
  const fallback = defaultTenant(ctx);
  const endpoint = defaultEndpoint(ctx);
  if (!logins.length || fallback === undefined || endpoint === undefined) return undefined;
  const now = new Date(ctx.now()).toISOString();
  if (logins.length === 1) return { tenant: tenantOf(logins[0]!), how: "only-login", resolved_at: now };
  const tenants = new Set(logins.map(tenantOf));
  const strictBefore = knownStrict(ctx, endpoint, tenants);
  const held: RepoTenant = { tenant: fallback, how: "unregistered", resolved_at: now };
  const map = readMap(ctx);
  const cached = map[repo.key];
  const known =
    cached && cached.endpoint === undefined ? underStrict(cached, strictBefore, fallback) : undefined;
  // The root rule is always the current default tenant's, whichever was default when it was cached.
  const usable =
    known?.how === "unregistered"
      ? { ...known, tenant: fallback }
      : known && tenants.has(known.tenant)
        ? known
        : undefined;
  if (usable?.how === "chosen") return usable;
  const fresh = usable && ctx.now() - Date.parse(usable.resolved_at) < RESOLVE_MAX_AGE_MS;
  if (usable && (options.offline || (fresh && !options.refresh))) return usable;
  if (!repo.remote || options.offline) {
    if (!strictBefore) return { tenant: fallback, how: "default", resolved_at: now };
    // Outside git (or a repo without a remote) nothing can be registered: the root rule while strict mode is on.
    if (!repo.remote) writeMap(ctx, { ...map, [repo.key]: held });
    return held;
  }

  const query = new URLSearchParams({ remote: repo.remote });
  const answers = await Promise.allSettled(
    [...tenants].map(async (tenant) => {
      try {
        const { body } = await authedRequest<Resolve>(ctx, `/repos/resolve?${query}`, {
          tenant,
          timeoutMs: options.timeoutMs ?? 3000,
        });
        return { tenant, registered: body?.registered === true, strict: body?.strict_repos === true };
      } catch (err) {
        // A control plane from before TEMPA-066 does not know the endpoint: nothing is registered there.
        if (err instanceof HttpError && err.status === 404)
          return { tenant, registered: false, strict: false };
        throw err;
      }
    }),
  );
  const answered = answers.flatMap((a) => (a.status === "fulfilled" ? [a.value] : []));
  const registered = answered.flatMap((a) => (a.registered ? [a.tenant] : []));
  const complete = answered.length === answers.length;
  rememberStrict(ctx, endpoint, answered);
  // What the tenants said now; a tenant that did not answer keeps what it said last.
  const silent = [...tenants].filter((tenant) => !answered.some((a) => a.tenant === tenant));
  const strict = answered.some((a) => a.strict) || knownStrict(ctx, endpoint, silent);
  if (!complete && !registered.length)
    return strict ? held : (usable ?? { tenant: fallback, how: "default", resolved_at: now });
  const answer: RepoTenant = { ...pickTenant(registered, fallback, strict), resolved_at: now };
  if (complete) writeMap(ctx, { ...map, [repo.key]: answer });
  return answer;
}

/** What to tell the developer about a repo registered in several of their tenants, if anything. */
export function ambiguityWarning(repo: string, choice: RepoTenant | undefined): string | undefined {
  if (choice?.how !== "ambiguous") return undefined;
  return (
    `${repo} is registered in several of your tenants (${(choice.candidates ?? []).join(", ")}); ` +
    `using ${choice.tenant}. Run 'tempa sync --tenant <id>' in the repo to choose.`
  );
}
