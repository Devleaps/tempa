// MCP servers each person signs in to themselves (`auth: per-user`, TEMPA-283). tempa-api holds the sign-in; the
// CLI only learns which of the profile's per-user endpoints are not connected yet, and where to connect them
// (tempa-web, Me, MCP servers). No token ever reaches this side but the access token of a proxy session, kept
// in memory by the proxy (upstream.ts).
import { authedRequest } from "../auth.js";
import type { Context } from "../context.js";
import type { Profile } from "../generated/index.js";
import { HttpError } from "../http.js";
import type { RepoLogin } from "../tenants.js";

export interface McpSignIn {
  endpoint: string;
  description: string | null;
  status: "not_connected" | "connected" | "needs_reconnect";
  in_profile: boolean;
  connect_url: string | null;
}

/** The proxy's MCP session answered 428: the person has not connected this endpoint (or must reconnect). */
export class NotConnectedError extends Error {
  constructor(
    message: string,
    readonly endpoint: string,
    readonly connectUrl: string | null,
  ) {
    super(message);
    this.name = "NotConnectedError";
  }
}

export function hasPerUser(profile: Profile | undefined): boolean {
  return !!profile?.mcp.some((m) => m.auth === "per-user");
}

/**
 * The per-user endpoints of the person's profile that still need a sign-in. An API without the route (older
 * than TEMPA-283) has none; any other failure is thrown, for the caller to ignore or show.
 */
export async function unconnected(
  ctx: Context,
  login: RepoLogin | undefined,
  timeoutMs: number,
): Promise<McpSignIn[]> {
  try {
    const { body } = await authedRequest<{ connections: McpSignIn[] }>(ctx, "/me/connections", {
      timeoutMs,
      ...(login?.tenant ? { tenant: login.tenant } : {}),
      ...(login?.endpoint ? { endpoint: login.endpoint } : {}),
    });
    return (body.connections ?? []).filter((c) => c.in_profile && c.status !== "connected");
  } catch (err) {
    if (err instanceof HttpError && err.status === 404) return [];
    throw err;
  }
}

/** One line per endpoint: what is not connected and the one-click link to fix it. */
export function signInNotice(item: McpSignIn): string {
  const name = item.description ? `${item.description} (${item.endpoint})` : item.endpoint;
  const what =
    item.status === "needs_reconnect" ? "needs you to connect it again" : "is not connected for you yet";
  const where = item.connect_url
    ? `Open ${item.connect_url} to connect (one click).`
    : "Connect it in Tempa, Me, MCP servers.";
  return `${name} ${what}. ${where}`;
}
