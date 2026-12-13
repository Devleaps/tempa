/**
 * The Context page (gap audit 5.4, step 8): the company context agents reach through MCP. What the API
 * answers is already scoped to the viewer (`GET /v1/context`: config.read; sign-in counts: platform owners
 * of the whole tenant); this file only words and groups it. Pure, so it is tested without React or Next.
 */
import type { ContextEndpoint, ContextNode, McpAuth, TenantSignInCounts } from "./api-types";

/** Where an endpoint is added, changed or removed: a config draft, reviewed and published under Changes. */
export const CONTEXT_DRAFTS_HREF = "/config/drafts";

/** How the Tempa proxy reaches the endpoint, said plainly. */
export const AUTH_LABEL: Record<McpAuth, string> = {
  "tempa-device": "Shared credential, through Tempa",
  "per-user": "Each person signs in",
  none: "No sign-in",
};

/** The tool allowlist: null exposes every tool the server offers. */
export function toolsLabel(tools: string[] | null): string {
  if (tools === null) return "every tool";
  if (!tools.length) return "no tools";
  return tools.join(", ");
}

/** The nodes in view whose developers get this endpoint. */
export function nodesWith(name: string, nodes: readonly ContextNode[]): ContextNode[] {
  return nodes.filter((node) => node.endpoints.some((e) => e.name === name));
}

/** Why a node in view has no endpoint: a kill switch's minimal profile, or simply none set. */
export function noneReason(node: ContextNode): string {
  if (node.via === "minimal") return "A kill switch serves the minimal profile here: no MCP endpoints.";
  return "No MCP endpoint reaches this node.";
}

/** The sign-in counts of an endpoint people sign in to themselves; null when the viewer gets no counts. */
export function signInsOf(
  counts: TenantSignInCounts | null,
  endpoint: Pick<ContextEndpoint, "name" | "auth">,
): { connected: number; needs_reconnect: number } | null {
  if (!counts || endpoint.auth !== "per-user") return null;
  return counts.endpoints[endpoint.name] ?? { connected: 0, needs_reconnect: 0 };
}

/** "3 signed in, 1 needs a reconnect", counts only. */
export function signInsLabel(found: { connected: number; needs_reconnect: number }): string {
  const people = found.connected === 1 ? "1 person signed in" : `${found.connected} people signed in`;
  if (!found.needs_reconnect) return people;
  const again = found.needs_reconnect === 1 ? "1 needs" : `${found.needs_reconnect} need`;
  return `${people}, ${again} to reconnect`;
}
