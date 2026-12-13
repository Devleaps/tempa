import type { ParsedArgs } from "../args.js";
import { rejectUnknown } from "../args.js";
import { AuthError, authedRequest } from "../auth.js";
import { SOURCE_LABEL, resolveEndpoint } from "../config.js";
import type { Context } from "../context.js";
import { defaultTenant, listEndpoints, listLogins, loadCredentials, tenantOf } from "../credentials.js";
import { HttpError, NetworkError, isSuspended, serverMessage } from "../http.js";
import { signInNotice, unconnected } from "../mcp/sign-ins.js";
import { VERSION } from "../version.js";

export interface Me {
  user_id: string;
  email: string;
  name?: string | null;
  tenant: string;
  default_node?: string | null;
  roles: { node: string; path: string; role: string }[];
}

export type LoginState =
  "logged-in" | "logged-out" | "other-endpoint" | "revoked" | "expired" | "unreachable" | "suspended";

export interface StatusReport {
  endpoint: string;
  endpointSource: string;
  state: LoginState;
  user?: string;
  deviceId?: string;
  tenant?: string;
  defaultNode?: string | null;
  detail?: string;
}

/**
 * Login state of one tenant's login (the default login when `tenant` is not given), checked against the
 * control plane unless `offline`.
 */
export async function loginStatus(
  ctx: Context,
  offline = false,
  tenant?: string,
  endpoint?: string,
): Promise<StatusReport> {
  const resolved = resolveEndpoint(ctx);
  const where = endpoint ?? resolved.endpoint;
  const base = {
    endpoint: where,
    endpointSource: where === resolved.endpoint ? SOURCE_LABEL[resolved.source] : "another endpoint",
  };
  const creds = loadCredentials(ctx, tenant, where);
  if (!creds) {
    const others = listEndpoints(ctx).filter((e) => e !== where);
    if (others.length) {
      return {
        ...base,
        state: "other-endpoint",
        detail: `Logged in to ${others.join(", ")}, not to ${where}. Run 'tempa login'.`,
      };
    }
    return { ...base, state: "logged-out", detail: "Run 'tempa login'." };
  }
  const who = { user: creds.user.email, deviceId: creds.device_id, tenant: tenantOf(creds) };
  if (offline) return { ...base, ...who, state: "logged-in" };
  try {
    const { body } = await authedRequest<Me>(ctx, "/me", {
      timeoutMs: 5000,
      tenant: who.tenant,
      endpoint: where,
    });
    return {
      ...base,
      ...who,
      user: body.email,
      tenant: body.tenant,
      defaultNode: body.default_node ?? null,
      state: "logged-in",
    };
  } catch (err) {
    if (err instanceof AuthError) {
      return { ...base, ...who, state: err.kind === "revoked" ? "revoked" : "expired", detail: err.message };
    }
    if (isSuspended(err)) {
      // The organisation is suspended (TEMPA-055): the login stays, the hook uses the cached profile.
      return { ...base, ...who, state: "suspended", detail: serverMessage(err.body) ?? err.message };
    }
    if (err instanceof NetworkError || err instanceof HttpError) {
      return { ...base, ...who, state: "unreachable", detail: err.message };
    }
    throw err;
  }
}

const STATE_LABEL: Record<LoginState, string> = {
  "logged-in": "logged in",
  "logged-out": "not logged in",
  "other-endpoint": "logged in to another endpoint",
  revoked: "device revoked",
  expired: "login expired",
  unreachable: "logged in (control plane unreachable, not verified)",
  suspended: "logged in, but your organisation is suspended (working offline on the cached profile)",
};

/** A suspended organisation is nothing this device can fix: the login itself is fine (TEMPA-055). */
function ok(report: StatusReport): boolean {
  return ["logged-in", "unreachable", "suspended"].includes(report.state);
}

/**
 * The CLI, the endpoint and every login: the default endpoint's default tenant in full, then its other
 * tenants, then every other endpoint with its tenants (TEMPA-113).
 */
export async function status(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["offline"]);
  const offline = args.options.offline === true;
  const report = await loginStatus(ctx, offline);
  const others = listLogins(ctx).slice(1);
  const rows: [string, string | undefined][] = [
    ["CLI", VERSION],
    ["Endpoint", `${report.endpoint} (${report.endpointSource})`],
    ["Login", STATE_LABEL[report.state]],
    ["User", report.user],
    ["Tenant", report.tenant && others.length ? `${report.tenant} (default)` : report.tenant],
    ["Default team", report.defaultNode ?? undefined],
    ["Device", report.deviceId],
  ];
  for (const [label, value] of rows) if (value) ctx.io.stdout(`${`${label}:`.padEnd(14)}${value}`);
  if (report.detail) ctx.io.stdout(report.detail);
  if (report.state === "logged-in" && !offline) {
    // MCP servers of your profile you sign in to yourself and have not yet (TEMPA-283).
    const login = report.tenant ? { endpoint: report.endpoint, tenant: report.tenant } : undefined;
    const signIns = await unconnected(ctx, login, 5000).catch(() => []);
    if (signIns.length) ctx.io.stdout("MCP servers to connect:");
    for (const item of signIns) ctx.io.stdout(`  ${signInNotice(item)}`);
  }
  let allOk = ok(report);
  if (others.length) {
    ctx.io.stdout("Other tenants:");
    for (const creds of others) {
      const tenant = tenantOf(creds);
      const other = await loginStatus(ctx, offline, tenant);
      allOk &&= ok(other);
      const team = other.defaultNode ? `, team ${other.defaultNode}` : "";
      ctx.io.stdout(
        `  ${tenant}: ${STATE_LABEL[other.state]} as ${other.user} (device ${other.deviceId}${team})`,
      );
      if (!ok(other) && other.detail) ctx.io.stdout(`    ${other.detail}`);
    }
  }
  const elsewhere = listEndpoints(ctx).filter((e) => e !== report.endpoint);
  if (elsewhere.length) {
    ctx.io.stdout("Other endpoints:");
    for (const endpoint of elsewhere) {
      ctx.io.stdout(`  ${endpoint}`);
      for (const creds of listLogins(ctx, endpoint)) {
        const tenant = tenantOf(creds);
        const other = await loginStatus(ctx, offline, tenant, endpoint);
        allOk &&= ok(other);
        const team = other.defaultNode ? `, team ${other.defaultNode}` : "";
        const mark = tenant === defaultTenant(ctx, endpoint) ? " (default)" : "";
        ctx.io.stdout(
          `    ${tenant}${mark}: ${STATE_LABEL[other.state]} as ${other.user} (device ${other.deviceId}${team})`,
        );
        if (!ok(other) && other.detail) ctx.io.stdout(`      ${other.detail}`);
      }
    }
  }
  return allOk ? 0 : 1;
}
