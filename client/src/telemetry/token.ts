// Short-lived OTLP tokens from POST /v1/telemetry/token, cached per repo in ~/.tempa/telemetry/ (0600).
import { createHash } from "node:crypto";
import { readdirSync, rmSync } from "node:fs";
import { join } from "node:path";

import { authedRequest } from "../auth.js";
import type { Context } from "../context.js";
import { readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import type { Harness, Telemetry } from "../generated/index.js";
import { defaultEndpoint, defaultTenant } from "../credentials.js";
import { normalizeRemote } from "../repo.js";
import { requireLoginForRemote } from "../tenants.js";

export interface TelemetryToken {
  token: string;
  expires_at: string;
  otel_endpoint: string;
  headers: Record<string, string>;
  telemetry: Telemetry;
}

/** Fetch a new token when the cached one has less than this left (Claude Code asks every 29 minutes). */
export const REFRESH_BEFORE_MS = 30 * 60_000;

function tokenDir(ctx: Context): string {
  return join(ctx.tempaHome, "telemetry");
}

function tokenPath(ctx: Context, repo: string | null, tenant: string | undefined): string {
  // Raw and normalised forms of the same remote share one cached token; each tenant's login has its own.
  const key = createHash("sha256")
    .update(`${normalizeRemote(repo) ?? repo ?? "@default"}${tenant ? `\n${tenant}` : ""}`)
    .digest("hex");
  return join(tokenDir(ctx), `${key}.json`);
}

function remaining(ctx: Context, token: TelemetryToken): number {
  return Date.parse(token.expires_at) - ctx.now();
}

/**
 * A telemetry token for the repo (raw or normalised remote, null for the default team): the cached one while
 * it has more than 30 minutes left, else a new one; a still-valid cached one if the control plane fails.
 */
export async function telemetryToken(
  ctx: Context,
  repo: string | null,
  options: {
    timeoutMs?: number;
    harness?: Harness;
    /** Fetch a new token unless the cached one has this long left (default 30 minutes). */
    freshForMs?: number;
  } = {},
): Promise<TelemetryToken> {
  // The repo's login (tenant TEMPA-066, control plane TEMPA-113): its telemetry belongs there. The default
  // login keeps the token file it always had; another login's file names its tenant (and endpoint). A repo strict
  // mode holds back (TEMPA-290) gets no token from any of them.
  const login = requireLoginForRemote(ctx, repo);
  const home = !login || login.endpoint === defaultEndpoint(ctx);
  const tenant = login?.tenant;
  const owner = home ? (tenant === defaultTenant(ctx) ? undefined : tenant) : `${tenant}@${login?.endpoint}`;
  const path = tokenPath(ctx, repo, owner);
  const cached = readJsonLenient<TelemetryToken>(path);
  if (cached?.headers && remaining(ctx, cached) > (options.freshForMs ?? REFRESH_BEFORE_MS)) return cached;
  try {
    const { body } = await authedRequest<TelemetryToken>(ctx, "/telemetry/token", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ repo, harness: options.harness ?? "claude-code" }),
      timeoutMs: options.timeoutMs ?? 5000,
      ...login,
    });
    writeJsonAtomic(path, body, { mode: 0o600, dirMode: 0o700 });
    return body;
  } catch (err) {
    if (cached?.headers && remaining(ctx, cached) > 0) return cached;
    throw err;
  }
}

export function clearTelemetryTokens(ctx: Context): void {
  try {
    for (const name of readdirSync(tokenDir(ctx))) rmSync(join(tokenDir(ctx), name), { force: true });
  } catch {
    // nothing cached
  }
}
