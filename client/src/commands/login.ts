import type { ParsedArgs } from "../args.js";
import { rejectUnknown, stringOption } from "../args.js";
import { authedRequest, pollForTokens, requestDeviceCode, withCredentialsLock } from "../auth.js";
import { readUserConfig, resolveEndpoint, writeUserConfig } from "../config.js";
import type { Context } from "../context.js";
import { credentialsFromTokens, listLogins, saveCredentials, tenantOf } from "../credentials.js";
import { cacheDiscovery, fetchDiscovery } from "../discovery.js";
import { pinKeys } from "../key-pins.js";
import { isSecureUrl, sameOrigin } from "../urls.js";
import { rememberRuntime } from "../runtime.js";
import { forgetRepoTenants } from "../tenants.js";

export interface MyTenants {
  current: string;
  signin: string | null;
  tenants: { id: string; name: string; roles: string[]; current: boolean; signin: boolean }[];
}

/**
 * `tempa login [--endpoint URL] [--tenant ID] [--default]`: the device flow. A device token is for one tenant
 * of one control plane; a laptop keeps one login per endpoint and tenant (TEMPA-066, TEMPA-113).
 *
 * Without --tenant the device is logged in to the tenant the sign-in belongs to, which becomes that endpoint's
 * default, and the person's other tenants are listed. With --tenant the tenant is asked for with the device
 * code: the browser page names it and the server approves the device for it only when the person belongs
 * there (a control plane from before TEMPA-113 checks it when the tokens are collected instead).
 *
 * --endpoint adds a login for that control plane next to the others. It becomes the default endpoint when
 * there is no login for the current default yet, or with --default; otherwise repos use it once pinned with
 * `tempa sync --endpoint`.
 */
export async function login(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["endpoint", "tenant", "default"]);
  const flag = stringOption(args, "endpoint");
  const wanted = stringOption(args, "tenant");
  const resolved = resolveEndpoint(ctx, flag);
  if (resolved.ignoredFlag) {
    ctx.io.stderr(
      `Your organisation pins the Tempa endpoint to ${resolved.endpoint}; ignoring --endpoint ${resolved.ignoredFlag}.`,
    );
  }
  const { endpoint } = resolved;
  const previous = resolveEndpoint(ctx).endpoint;
  const discovery = await fetchDiscovery(ctx, endpoint);
  const code = await requestDeviceCode(ctx, discovery.device_authorization_endpoint, wanted);
  const url = code.verification_uri_complete ?? code.verification_uri;

  ctx.io.stdout(`Logging in to ${endpoint}${wanted ? `, tenant ${wanted}` : ""}`);
  ctx.io.stdout("");
  ctx.io.stdout(`  Open ${code.verification_uri} and enter the code ${code.user_code}`);
  if (code.verification_uri_complete) ctx.io.stdout(`  or go straight to ${code.verification_uri_complete}`);
  ctx.io.stdout("");
  ctx.io.stdout("Waiting for you to sign in in the browser...");
  // Only an https page of this control plane is opened (TEMPA-237): never a file: or another site's URL.
  if (isSecureUrl(url) && sameOrigin(url, endpoint)) ctx.openUrl(url);
  else
    ctx.io.stderr(
      `tempa: not opening ${url} (not an https page of ${endpoint}); open the page above yourself.`,
    );

  // The tenant goes with the poll too: a control plane from before TEMPA-113 only reads it there.
  const tokens = await pollForTokens(ctx, discovery.token_endpoint, code, wanted);
  const creds = credentialsFromTokens(ctx, tokens, {
    endpoint,
    api_url: discovery.api_url,
    token_endpoint: discovery.token_endpoint,
  });
  const tenant = tenantOf(creds);
  // The default endpoint changes before the login is stored, so the file keeps the new default's login at
  // its top level (where CLI 0.1.x reads it).
  const becomesDefault =
    resolved.source === "flag" &&
    endpoint !== previous &&
    (args.options.default === true || listLogins(ctx, previous).length === 0);
  if (becomesDefault) writeUserConfig(ctx, { ...readUserConfig(ctx), endpoint });
  await withCredentialsLock(ctx, () => saveCredentials(ctx, creds, { makeDefault: !wanted }));
  // The profile signing keys this login trusts from now on (TEMPA-237).
  pinKeys(ctx, endpoint, discovery.signing_keys, true);
  // The document itself too: syncs verify with the pins and never fetch it, and the telemetry env block and
  // doctor read it from the cache.
  cacheDiscovery(ctx, endpoint, discovery);
  forgetRepoTenants(ctx); // which tenant has which repo is asked again with this login
  rememberRuntime(ctx);
  if (wanted && tenant !== wanted) {
    ctx.io.stderr(
      `tempa: this control plane logged the device in to ${tenant}: it does not support choosing a tenant yet.`,
    );
  }
  ctx.io.stdout(`Logged in as ${tokens.user.email} to tenant ${tenant} (device ${tokens.device_id}).`);
  if (endpoint !== resolveEndpoint(ctx).endpoint) {
    ctx.io.stdout(
      `Your default endpoint stays ${resolveEndpoint(ctx).endpoint}. Run 'tempa sync --endpoint ${endpoint}' ` +
        `in a repo to use this login there, or 'tempa login --endpoint ${endpoint} --default' to switch.`,
    );
  }
  if (!wanted) await listOtherTenants(ctx, endpoint, tenant);
  return 0;
}

/** The person's other tenants, and how to log in to them too. Best effort: older servers do not know them. */
async function listOtherTenants(ctx: Context, endpoint: string, tenant: string): Promise<void> {
  let mine: MyTenants;
  try {
    ({ body: mine } = await authedRequest<MyTenants>(ctx, "/me/tenants", {
      tenant,
      endpoint,
      timeoutMs: 5000,
    }));
  } catch {
    return;
  }
  const here = new Set(listLogins(ctx, endpoint).map(tenantOf));
  const others = (mine?.tenants ?? []).filter((t) => !here.has(t.id));
  if (!others.length) return;
  ctx.io.stdout("");
  ctx.io.stdout("You also belong to:");
  for (const t of others) ctx.io.stdout(`  ${t.id}${t.name && t.name !== t.id ? ` (${t.name})` : ""}`);
  const where = endpoint === resolveEndpoint(ctx).endpoint ? "" : ` --endpoint ${endpoint}`;
  ctx.io.stdout(`Run 'tempa login${where} --tenant <id>' to work in one of them on this laptop too.`);
}
