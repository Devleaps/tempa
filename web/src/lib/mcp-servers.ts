/**
 * Me, MCP servers (TEMPA-283): the MCP servers a person signs in to themselves (`auth: per-user`), such as the
 * second brain. tempa-api brokers the sign-in and keeps the tokens; tempa-web only starts it in the browser and
 * shows the status. Pure, so it is tested without React or Next.
 */
import type { McpSignIn, McpSignInStatus } from "./api-types";

/**
 * The browser binding of a connect flow: a random value in an httpOnly cookie that only tempa-api's callback
 * reads (its path), and whose hash the flow keeps. The callback refuses a browser without it, so a sign-in
 * link someone else started cannot attach their account to this person or this person's to theirs.
 */
export const CONNECT_COOKIE = "tempa_connect";
export const CONNECT_COOKIE_PATH = "/v1/connections/callback";
export const CONNECT_COOKIE_SECONDS = 600;

/** Only an https authorization server (http only on this machine), never a script or another scheme. */
export function safeAuthorizeUrl(url: unknown): string | null {
  if (typeof url !== "string") return null;
  try {
    const parsed = new URL(url);
    const local = parsed.hostname === "localhost" || parsed.hostname === "127.0.0.1";
    if (parsed.protocol === "https:" || (parsed.protocol === "http:" && local)) return parsed.toString();
  } catch {
    return null;
  }
  return null;
}

export const ENDPOINT_NAME = /^[a-z0-9][a-z0-9-]{0,63}$/;

export const STATUS_LABEL: Record<McpSignInStatus, string> = {
  connected: "Connected",
  not_connected: "Not connected",
  needs_reconnect: "Needs a reconnect",
};

/** The endpoint as people know it: its description with the name, or the name. */
export function serverName(item: Pick<McpSignIn, "endpoint" | "description">): string {
  return item.description ? `${item.description} (${item.endpoint})` : item.endpoint;
}

/** What the person can do with it now. Outside the profile a sign-in can only be disconnected. */
export function actionsFor(item: McpSignIn): {
  connect: "Connect" | "Reconnect" | null;
  disconnect: boolean;
} {
  const connect = !item.in_profile ? null : item.status === "not_connected" ? "Connect" : "Reconnect";
  return { connect, disconnect: item.status !== "not_connected" };
}

/** The per-user servers of the person's profile without a working sign-in, for the overview's setup step. */
export function missingSignIns(items: McpSignIn[]): McpSignIn[] {
  return items.filter((i) => i.in_profile && i.status !== "connected");
}
