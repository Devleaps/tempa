// Device flow (RFC 8628), token refresh and authenticated requests.
import { closeSync, openSync, rmSync, statSync } from "node:fs";
import { hostname } from "node:os";
import { join } from "node:path";

import type { Context } from "./context.js";
import type { Credentials, TokenResponse } from "./credentials.js";
import {
  credentialsFromTokens,
  loadCredentials,
  loginFor,
  saveCredentials,
  tenantOf,
} from "./credentials.js";
import { ensurePrivateDir } from "./fsutil.js";
import type { JsonResponse, RequestOptions } from "./http.js";
import { FORM_HEADERS, HttpError, formBody, requestBytes, requestJson, serverMessage } from "./http.js";
import { installationId } from "./installation.js";

export const CLIENT_ID = "tempa-cli";
export const DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code";
/** Refresh this long before the access token expires. */
export const REFRESH_MARGIN_MS = 60_000;

export type AuthErrorKind = "not-logged-in" | "revoked" | "expired" | "denied";

/** Something the developer fixes with `tempa login`. The message is shown as is. */
export class AuthError extends Error {
  constructor(
    readonly kind: AuthErrorKind,
    message: string,
  ) {
    super(message);
  }
}

export const NOT_LOGGED_IN = "Not logged in to Tempa. Run 'tempa login'.";

function isRevoked(message: string | undefined): boolean {
  return !!message && /revoked/i.test(message);
}

// --- device flow ---------------------------------------------------------------------------------------

export interface DeviceCode {
  device_code: string;
  user_code: string;
  verification_uri: string;
  verification_uri_complete?: string;
  expires_in: number;
  interval: number;
  /** The tenant the code asked for, echoed by a control plane that supports it (TEMPA-113). */
  tenant?: string;
}

/**
 * Start the device flow. With `tenant` (`tempa login --tenant`, TEMPA-113) the verification page names that
 * tenant and approves the device for it only; a control plane from before TEMPA-113 ignores it (the CLI then
 * names the tenant again when it collects the tokens, as TEMPA-066 did). The installation ID makes the new login
 * replace the previous one on this computer; an older control plane ignores it.
 */
export async function requestDeviceCode(
  ctx: Context,
  deviceAuthorizationEndpoint: string,
  tenant?: string,
): Promise<DeviceCode> {
  const { body } = await requestJson<DeviceCode>(ctx.fetch, deviceAuthorizationEndpoint, {
    method: "POST",
    headers: FORM_HEADERS,
    body: formBody({
      client_id: CLIENT_ID,
      device_name: hostname(),
      os: osLabel(ctx.platform),
      installation_id: installationId(ctx),
      tenant,
    }),
  });
  return body;
}

export function osLabel(platform: NodeJS.Platform): string {
  return platform === "darwin" ? "macos" : platform === "win32" ? "windows" : platform;
}

/**
 * Poll the token endpoint until the developer has signed in, honouring `interval` and `slow_down`. With
 * `tenant` (`tempa login --tenant`, TEMPA-066) the device is logged in to that tenant of the person instead of
 * the one their sign-in belongs to; the server checks they are a member there.
 */
export async function pollForTokens(
  ctx: Context,
  tokenEndpoint: string,
  code: DeviceCode,
  tenant?: string,
): Promise<TokenResponse> {
  let interval = Math.max(1, code.interval || 5) * 1000;
  const deadline = ctx.now() + code.expires_in * 1000;
  for (;;) {
    await ctx.sleep(interval);
    try {
      const { body } = await requestJson<TokenResponse>(ctx.fetch, tokenEndpoint, {
        method: "POST",
        headers: FORM_HEADERS,
        body: formBody({
          grant_type: DEVICE_GRANT,
          device_code: code.device_code,
          client_id: CLIENT_ID,
          tenant,
        }),
      });
      return body;
    } catch (err) {
      if (!(err instanceof HttpError)) throw err;
      const error = (err.body as { error?: string } | null)?.error;
      const description = serverMessage(err.body);
      if (error === "authorization_pending") {
        // keep polling
      } else if (error === "slow_down") {
        interval += 5000;
      } else if (error === "expired_token") {
        throw new AuthError(
          "expired",
          "The login code expired before it was confirmed. Run 'tempa login' again.",
        );
      } else if (error === "access_denied") {
        throw new AuthError(
          "denied",
          description ? `Login refused: ${description.replace(/\.$/, "")}.` : "Sign-in was cancelled.",
        );
      } else {
        throw new AuthError("denied", `Login failed: ${description ?? err.message}`);
      }
    }
    if (ctx.now() > deadline) {
      throw new AuthError(
        "expired",
        "The login code expired before it was confirmed. Run 'tempa login' again.",
      );
    }
  }
}

// --- refresh ---------------------------------------------------------------------------------------------

const LOCK_STALE_MS = 15_000;
const LOCK_WAIT_MS = 10_000;

/**
 * Refresh tokens rotate and a reused one revokes the device's tokens, so two hook processes must never
 * refresh at once. A lock file next to the credentials serialises them; the loser reuses the winner's tokens.
 */
async function withRefreshLock<T>(ctx: Context, fn: () => Promise<T>): Promise<T> {
  ensurePrivateDir(ctx.tempaHome);
  const lock = join(ctx.tempaHome, "credentials.lock");
  const start = ctx.now();
  for (;;) {
    try {
      closeSync(openSync(lock, "wx", 0o600));
      break;
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== "EEXIST") throw err;
      let age = 0;
      try {
        age = Date.now() - statSync(lock).mtimeMs;
      } catch {
        continue;
      }
      if (age > LOCK_STALE_MS) {
        rmSync(lock, { force: true });
        continue;
      }
      if (ctx.now() - start > LOCK_WAIT_MS) throw new Error("Timed out waiting for another tempa to refresh");
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
  }
  const work = fn();
  underLock.set(lock, work);
  try {
    return await work;
  } finally {
    underLock.delete(lock);
    rmSync(lock, { force: true });
  }
}

/** What this process is doing under the credentials lock right now, by lock file. */
const underLock = new Map<string, Promise<unknown>>();

/**
 * Before a hook process exits: give a refresh that is still under way up to `withinMs` to finish, then
 * release the lock either way. A hook stops waiting for its decision at a deadline; when the token endpoint
 * answers just after it, the server has rotated the refresh token, and exiting at once would lose the new one
 * (the next refresh then presents a spent token) and leave the lock file behind for the next hook to wait on.
 */
export async function settleRefreshes(withinMs: number): Promise<void> {
  if (underLock.size === 0) return;
  let timer: NodeJS.Timeout | undefined;
  const gaveUp = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, withinMs);
  });
  await Promise.race([Promise.allSettled(underLock.values()), gaveUp]);
  clearTimeout(timer);
  for (const lock of underLock.keys()) rmSync(lock, { force: true });
}

export function needsRefresh(ctx: Context, creds: Credentials): boolean {
  return Date.parse(creds.expires_at) - ctx.now() < REFRESH_MARGIN_MS;
}

/**
 * Change the credentials file under the same lock as a refresh, so a login for one tenant and a refresh of
 * another never overwrite each other's tokens (they share one file, TEMPA-066).
 */
export function withCredentialsLock<T>(ctx: Context, fn: () => T): Promise<T> {
  return withRefreshLock(ctx, async () => fn());
}

/**
 * Exchange the refresh token for new tokens and store them at once (the old refresh token is now spent). Each
 * tenant's login refreshes on its own; the others in the file are kept.
 */
export async function refreshTokens(ctx: Context, stale: Credentials): Promise<Credentials> {
  return withRefreshLock(ctx, async () => {
    const current = loginFor(ctx, tenantOf(stale), stale.endpoint);
    if (!current) throw new AuthError("not-logged-in", NOT_LOGGED_IN);
    if (current.refresh_token !== stale.refresh_token) return current; // another process refreshed
    try {
      const { body } = await requestJson<TokenResponse>(ctx.fetch, current.token_endpoint, {
        method: "POST",
        headers: FORM_HEADERS,
        body: formBody({
          grant_type: "refresh_token",
          refresh_token: current.refresh_token,
          client_id: CLIENT_ID,
        }),
      });
      const next = credentialsFromTokens(ctx, body, current);
      saveCredentials(ctx, next);
      return next;
    } catch (err) {
      if (err instanceof HttpError && (err.status === 400 || err.status === 401)) {
        const message = serverMessage(err.body) ?? err.message;
        if (isRevoked(message)) throw new AuthError("revoked", message);
        throw new AuthError(
          "expired",
          `Your Tempa login is no longer valid (${message}). Run 'tempa login'.`,
        );
      }
      throw err;
    }
  });
}

/**
 * Credentials with an access token that is valid for at least another minute: the login for `tenant` on
 * `endpoint` (the default endpoint when not given), or that endpoint's default login when no tenant is given
 * or the tenant has no login of its own.
 */
export async function freshCredentials(
  ctx: Context,
  tenant?: string,
  endpoint?: string,
): Promise<Credentials> {
  const creds = loadCredentials(ctx, tenant, endpoint);
  if (!creds) {
    throw new AuthError(
      "not-logged-in",
      endpoint ? `Not logged in to ${endpoint}. Run 'tempa login --endpoint ${endpoint}'.` : NOT_LOGGED_IN,
    );
  }
  return needsRefresh(ctx, creds) ? refreshTokens(ctx, creds) : creds;
}

export interface AuthedOptions extends RequestOptions {
  /** Use this tenant's login (TEMPA-066); the default login when absent. */
  tenant?: string;
  /** Use a login of this control plane (TEMPA-113); the default endpoint when absent. */
  endpoint?: string;
}

/**
 * A request to tempa-api with the device token. Refreshes before expiry, and once more on a 401 that is not
 * a revocation. A revocation surfaces the server's own message.
 */
export function authedRequest<T>(
  ctx: Context,
  pathOrUrl: string,
  options: AuthedOptions = {},
): Promise<JsonResponse<T>> {
  return withDeviceToken(ctx, pathOrUrl, options, (url, request) => requestJson<T>(ctx.fetch, url, request));
}

/** `authedRequest` for a binary answer (a policy module, TEMPA-123b). */
export function authedBytes(
  ctx: Context,
  pathOrUrl: string,
  options: AuthedOptions = {},
): Promise<JsonResponse<Uint8Array>> {
  return withDeviceToken(ctx, pathOrUrl, options, (url, request) => requestBytes(ctx.fetch, url, request));
}

async function withDeviceToken<R>(
  ctx: Context,
  pathOrUrl: string,
  options: AuthedOptions,
  send: (url: string, request: RequestOptions) => Promise<R>,
): Promise<R> {
  const { tenant, endpoint, ...request } = options;
  let creds = await freshCredentials(ctx, tenant, endpoint);
  const url = /^https?:\/\//.test(pathOrUrl) ? pathOrUrl : `${creds.api_url.replace(/\/+$/, "")}${pathOrUrl}`;
  for (let attempt = 0; ; attempt++) {
    try {
      return await send(url, {
        ...request,
        headers: { ...request.headers, authorization: `Bearer ${creds.access_token}` },
      });
    } catch (err) {
      if (!(err instanceof HttpError) || err.status !== 401) throw err;
      const message = serverMessage(err.body) ?? err.message;
      if (isRevoked(message)) throw new AuthError("revoked", message);
      if (attempt > 0)
        throw new AuthError("expired", `Tempa rejected the device token (${message}). Run 'tempa login'.`);
      creds = await refreshTokens(ctx, creds);
    }
  }
}
