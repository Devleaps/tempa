// Decisions Tempa takes on the laptop, without the control plane. Pure. Tools are classified by kind
// (client/src/harness/tools.ts), so the same rules hold for every harness.
import type { McpTool, Profile } from "../generated/index.js";
import type { NormalisedTool, ToolTable } from "../harness/tools.js";
import { CLAUDE_CODE_TOOLS, TEMPA_MCP_SERVERS, TEMPA_OWN_TOOLS, isReadOnly } from "../harness/tools.js";

export interface LocalVerdict {
  decision: "deny";
  reason: string;
}

/**
 * An MCP name as Codex shows it: every character other than `[A-Za-z0-9_]` becomes `_`
 * (`sanitize_responses_api_tool_name` in codex-rs/codex-mcp, seen on Codex 0.157.1 in TEMPA-149), so the proxy's
 * `company-docs__fetch` reaches the hook as `mcp__tempa__company_docs__fetch`.
 */
export const sanitisedMcpName = (name: string) => name.replace(/[^A-Za-z0-9_]/g, "_");

/**
 * The proxy tool with the profile's own endpoint and tool names, when the harness reported them sanitised
 * (Codex). Unchanged when the names match the profile as they are, or match nothing.
 */
export function profileMcp(mcp: McpTool | undefined, profile: Profile | undefined): McpTool | undefined {
  if (!mcp || !profile || !TEMPA_MCP_SERVERS.has(mcp.server) || !mcp.endpoint) return mcp;
  if (profile.mcp.some((e) => e.name === mcp.endpoint)) return mcp;
  const entry = profile.mcp.find((e) => sanitisedMcpName(e.name) === mcp.endpoint);
  if (!entry) return mcp;
  const tool = entry.tools?.find((t) => t === mcp.tool || sanitisedMcpName(t) === mcp.tool) ?? mcp.tool;
  return { ...mcp, endpoint: entry.name, tool };
}

/**
 * The same MCP rule as the server, on the structured MCP tool: only the tempa proxy's tools, and of those
 * only endpoints in the profile with the tool on their allowlist (null = all). Other servers are only denied
 * by a valid profile that blocks them; without one (none cached, or expired) the remote decision applies the
 * tenant's setting, so a stale cache never turns the tenant's allow into a deny (#133).
 */
export function checkMcp(mcp: McpTool | undefined, profile: Profile | undefined): LocalVerdict | undefined {
  if (!mcp) return undefined;
  if (!TEMPA_MCP_SERVERS.has(mcp.server)) {
    if (!profile || profile.policies.allow_external_mcp) return undefined;
    return {
      decision: "deny",
      reason: `Tempa: MCP server '${mcp.server}' is not allowed by your profile. Shared context comes through the 'tempa' MCP server.`,
    };
  }
  const endpoint = mcp.endpoint ?? null;
  if (!profile || (endpoint === null && TEMPA_OWN_TOOLS.has(mcp.tool))) return undefined;
  // A proxy tool without an endpoint (`mcp__tempa__x`) is read as endpoint `x` with no tool, as before.
  const endpointName = endpoint ?? mcp.tool;
  const toolPart = endpoint === null ? "" : mcp.tool;
  const entry = profile.mcp.find((e) => e.name === endpointName);
  if (!entry) {
    return { decision: "deny", reason: `Tempa: MCP endpoint '${endpointName}' is not in your profile.` };
  }
  if (entry.tools && !entry.tools.includes(toolPart)) {
    return {
      decision: "deny",
      reason: `Tempa: tool '${toolPart}' of MCP endpoint '${endpointName}' is not on your profile's allowlist.`,
    };
  }
  return undefined;
}

export type OfflineDecision = { decision: "allow" | "deny" | "ask"; reason: string };

/**
 * Why the hook decides offline: no answer in time, the control plane's rate limit (a 429), the organisation
 * is suspended (a 403, TEMPA-055), the control plane refused the request as invalid (a 400 or 422: usually a
 * control plane older than the CLI, TEMPA-195) or failed on it (a 5xx).
 */
export type OfflineCause = "unreachable" | "rate-limited" | "suspended" | "rejected" | "server-error";

const OFFLINE_WHY: Record<OfflineCause, string> = {
  unreachable: "Tempa control plane unreachable",
  "rate-limited": "Tempa rate limit reached",
  suspended: "Tempa organisation suspended",
  rejected: "Tempa control plane rejected the decision request (it may be older than this CLI)",
  "server-error": "Tempa control plane failed on the decision request",
};

/** How to go on after the offline rules of a tenant that fails closed (`fail_mode: closed`, TEMPA-294) blocked a call. */
export const OFFLINE_FIX =
  "Your organisation blocks what Tempa cannot check. Try again once the control plane answers; 'tempa doctor' says what is wrong.";

/**
 * The cached profile's offline rules for a tool, when the control plane cannot be reached (or refuses with
 * its rate limit). `allow_tools` holds Claude Code's tool names (or the harness's own); another harness's tool
 * matches through its table's `claudeCodeNames`. Read-only kinds are always allowed.
 */
export function offlineDecision(
  profile: Profile,
  tool: Pick<NormalisedTool, "name" | "kind">,
  table: ToolTable = CLAUDE_CODE_TOOLS,
  cause: OfflineCause = "unreachable",
): OfflineDecision {
  const offline = profile.offline ?? { allow_tools: [], default_decision: "ask" };
  const name = tool.name;
  const claudeName = table.claudeCodeNames?.[name];
  const listed =
    offline.allow_tools.includes(name) || (!!claudeName && offline.allow_tools.includes(claudeName));
  if (listed || isReadOnly(table, tool)) {
    return { decision: "allow", reason: `Tempa offline: ${name} is allowed by the cached profile` };
  }
  const reason = `${OFFLINE_WHY[cause]}; offline rules of cached profile ${profile.version}`;
  switch (offline.default_decision) {
    case "allow":
      return { decision: "allow", reason };
    case "deny":
      return { decision: "deny", reason: `${reason}: ${name} is blocked (fail mode closed). ${OFFLINE_FIX}` };
    default:
      return { decision: "ask", reason: `${reason}: confirm ${name}` };
  }
}

export const NO_PROFILE_REASON = "Tempa control plane unreachable, no profile cached";

/** NO_PROFILE_REASON for a control plane that answered, but not with a decision. */
export const noProfileReason = (cause: OfflineCause): string =>
  cause === "unreachable" ? NO_PROFILE_REASON : `${OFFLINE_WHY[cause]}, no profile cached`;
