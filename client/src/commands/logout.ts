import type { ParsedArgs } from "../args.js";
import { rejectUnknown, stringOption } from "../args.js";
import { withCredentialsLock } from "../auth.js";
import { clearCache, clearTenantCache } from "../cache.js";
import { normalizeEndpoint } from "../config.js";
import type { Context } from "../context.js";
import {
  defaultEndpoint,
  defaultTenant,
  deleteCredentials,
  listEndpoints,
  listLogins,
} from "../credentials.js";
import { removeClaudeSettings } from "../telemetry/claude-settings.js";
import { clearTelemetryTokens } from "../telemetry/token.js";
import { forgetRepoTenants } from "../tenants.js";

/**
 * Forget this device's tokens and cached profiles (they belong to this user), and take Tempa's env block and
 * otelHeadersHelper out of Claude Code's settings.json (in ~/.claude and each CLAUDE_CONFIG_DIR Tempa wrote to). The
 * device stays registered until an admin revokes it, and the installation ID stays, so a later login is the same
 * device again.
 * With --tenant only that tenant's login goes (TEMPA-066), with --endpoint only that control plane's logins
 * (or, with both, that tenant there; TEMPA-113); the others stay.
 */
export async function logout(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["endpoint", "tenant"]);
  const tenant = stringOption(args, "tenant");
  const flag = stringOption(args, "endpoint");
  const endpoint = flag !== undefined ? normalizeEndpoint(flag) : undefined;
  const everything = listEndpoints(ctx);
  const onlyLogin =
    everything.length <= 1 &&
    (endpoint === undefined || everything[0] === endpoint) &&
    (tenant === undefined || listLogins(ctx, endpoint).length <= 1);
  if ((tenant !== undefined || endpoint !== undefined) && !onlyLogin)
    return logoutSome(ctx, tenant, endpoint);
  const existed = await withCredentialsLock(ctx, () => deleteCredentials(ctx, tenant, endpoint));
  if (tenant !== undefined && !existed) {
    ctx.io.stdout(`Not logged in to tenant ${tenant}.`);
    return 0;
  }
  clearCache(ctx);
  clearTelemetryTokens(ctx);
  forgetRepoTenants(ctx, tenant, endpoint);
  try {
    for (const path of removeClaudeSettings(ctx))
      ctx.io.stdout(`Removed Tempa's telemetry settings from ${path}.`);
  } catch (err) {
    ctx.io.stderr(`tempa: ${(err as Error).message}`);
  }
  ctx.io.stdout(existed ? "Logged out. Run 'tempa login' to connect again." : "Not logged in.");
  return 0;
}

/** Some logins out of several: their tokens, their cached profiles and the repos mapped to them. */
async function logoutSome(
  ctx: Context,
  tenant: string | undefined,
  endpoint: string | undefined,
): Promise<number> {
  const where = endpoint ?? defaultEndpoint(ctx);
  const what = tenant !== undefined ? `tenant ${tenant}${endpoint ? ` on ${endpoint}` : ""}` : `${endpoint}`;
  const existed = await withCredentialsLock(ctx, () => deleteCredentials(ctx, tenant, endpoint));
  if (!existed) {
    ctx.io.stdout(`Not logged in to ${what}.`);
    return 0;
  }
  clearTenantCache(ctx, tenant, where);
  clearTelemetryTokens(ctx); // cheap to fetch again; they are not kept per login
  forgetRepoTenants(ctx, tenant, endpoint);
  const left = defaultTenant(ctx, endpoint);
  ctx.io.stdout(
    tenant !== undefined && left !== undefined
      ? `Logged out of ${what}. Default tenant: ${left}.`
      : `Logged out of ${what}.`,
  );
  return 0;
}
