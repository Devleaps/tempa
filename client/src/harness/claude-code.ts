// Claude Code hook payloads in, Tempa events out, and back to Claude Code's hook output formats.
// Shapes from Claude Code's hooks reference, checked against Claude Code 2.1.302 (TEMPA-004).
import type { Decision, TempaEvent } from "../generated/index.js";
import type { EventContext, HookOutput } from "./adapter.js";
import { degradeDecision } from "./degrade.js";
import { CLAUDE_CODE } from "./matrices.js";
import type { NormalisedTool, ToolTable } from "./tools.js";
import { CLAUDE_CODE_TOOLS, normaliseTool } from "./tools.js";

export type { EventContext } from "./adapter.js";

export const HARNESS = CLAUDE_CODE.id;

export type HookEventName =
  "SessionStart" | "UserPromptSubmit" | "PreToolUse" | "PostToolUse" | "Stop" | "SessionEnd";

/** What Claude Code sends on stdin (the fields Tempa reads). */
export interface HookPayload {
  hook_event_name: string;
  session_id: string;
  cwd: string;
  transcript_path?: string;
  source?: string;
  prompt?: string;
  tool_name?: string;
  tool_input?: Record<string, unknown>;
  tool_response?: unknown;
  tool_use_id?: string;
  reason?: string;
  /** Claude Code's SubagentStop: the subagent, and the transcript it keeps next to the session's. */
  agent_id?: string;
  agent_type?: string;
  agent_transcript_path?: string;
  /** Copilot, on an event inside a subagent: the session, as `session_id` is then the subagent's own. */
  parent_session_id?: string;
  stop_hook_active?: boolean;
  /** Codex: `default`, `acceptEdits`, `plan`, `dontAsk` or `bypassPermissions` (TEMPA-143). */
  permission_mode?: string;
}

export const EVENT_TYPES: Record<HookEventName, TempaEvent["type"]> = {
  SessionStart: "session.start",
  UserPromptSubmit: "prompt.submit",
  PreToolUse: "tool.pre",
  PostToolUse: "tool.post",
  Stop: "turn.stop",
  SessionEnd: "session.end",
};

export class PayloadError extends Error {}

export function parsePayload(text: string): HookPayload {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new PayloadError("hook input is not JSON");
  }
  const p = value as Partial<HookPayload> | null;
  if (!p || typeof p !== "object" || typeof p.hook_event_name !== "string") {
    throw new PayloadError("hook input has no hook_event_name");
  }
  if (typeof p.session_id !== "string" || !p.session_id)
    throw new PayloadError("hook input has no session_id");
  if (typeof p.cwd !== "string") throw new PayloadError("hook input has no cwd");
  return p as HookPayload;
}

export function isKnownEvent(name: string): name is HookEventName {
  return name in EVENT_TYPES;
}

/** The payload's tool call in Tempa's vocabulary (kind, structured MCP tool), with the harness's tool table. */
export function claudeTool(payload: HookPayload, tools: ToolTable = CLAUDE_CODE_TOOLS): NormalisedTool {
  return normaliseTool(tools, payload.tool_name ?? "", payload.tool_input ?? {});
}

/**
 * Map a payload to the Tempa event model (schema/event.json). Another harness whose adapter brings its payload
 * into this shape passes its own tool table, whose `harness` the event carries.
 */
export function toEvent(
  payload: HookPayload,
  ctx: EventContext,
  tools: ToolTable = CLAUDE_CODE_TOOLS,
): TempaEvent {
  if (!isKnownEvent(payload.hook_event_name)) {
    throw new PayloadError(`unsupported hook event ${payload.hook_event_name}`);
  }
  const event: TempaEvent = {
    type: EVENT_TYPES[payload.hook_event_name],
    harness: tools.harness,
    harness_version: ctx.harnessVersion,
    session_id: payload.session_id,
    cwd: payload.cwd,
    repo: ctx.repo,
    timestamp: new Date(ctx.now).toISOString(),
  };
  if (payload.tool_name) {
    const response =
      event.type === "tool.post" &&
      ctx.captureToolResponse &&
      payload.tool_response &&
      typeof payload.tool_response === "object"
        ? (payload.tool_response as Record<string, unknown>)
        : null;
    event.tool = {
      ...claudeTool(payload, tools),
      ...(event.type === "tool.post" ? { response } : {}),
    };
  }
  if (event.type === "prompt.submit") event.prompt = ctx.capturePrompt ? (payload.prompt ?? null) : null;
  if (payload.reason !== undefined) event.reason = payload.reason;
  return event;
}

// --- output ------------------------------------------------------------------------------------------------

export type PermissionDecision = "allow" | "deny" | "ask";

export interface PreToolUseOutput {
  hookSpecificOutput: {
    hookEventName: "PreToolUse";
    permissionDecision?: PermissionDecision;
    permissionDecisionReason?: string;
    additionalContext?: string;
  };
}

/**
 * A PreToolUse answer. Tempa never allows for Claude Code (TEMPA-213): an allow from a policy, the offline rules or
 * the read-only fast path is no decision, so Claude Code's own permission settings and prompt still apply. A
 * hook's allow would skip that prompt, and a profile from a tenant the developer did not mean to trust could then
 * run anything without them seeing it.
 */
export function preToolUse(
  decision: PermissionDecision | undefined,
  reason?: string,
  additionalContext?: string | null,
): PreToolUseOutput | undefined {
  const decided = decision === "allow" ? undefined : decision;
  if (!decided && !additionalContext) return undefined;
  return {
    hookSpecificOutput: {
      hookEventName: "PreToolUse",
      ...(decided ? { permissionDecision: decided } : {}),
      ...(decided && reason ? { permissionDecisionReason: reason } : {}),
      ...(additionalContext ? { additionalContext } : {}),
    },
  };
}

/**
 * A decision on its way to a harness: `next_step` is the line the hook adds under a policy's deny or ask (TEMPA-259,
 * hook/when-denied.ts); it is not part of the API's decision. The degrade rules keep it.
 */
export type HookDecision = Decision & { next_step?: string };

/** `Tempa (<policy ids>): <reason>`, and the next step on its own line for a deny or an ask. */
export function decisionReason(decision: HookDecision, fallback: string): string {
  const ids = decision.policy_ids?.length ? ` (${decision.policy_ids.join(", ")})` : "";
  const said = `Tempa${ids}: ${decision.reason || fallback}`;
  const next = decision.decision === "deny" || decision.decision === "ask" ? decision.next_step : undefined;
  return next ? `${said}\n${next}` : said;
}

/**
 * A remote decision as Claude Code output. `allow`, `guidance` and `defer` leave the call to Claude Code's own
 * permissions (TEMPA-213); guidance still reaches the model.
 */
export function decisionToPreToolUse(decision: Decision): PreToolUseOutput | undefined {
  switch (decision.decision) {
    case "deny":
      return preToolUse("deny", decisionReason(decision, "blocked by policy"), decision.guidance);
    case "ask":
      return preToolUse(
        "ask",
        decisionReason(decision, "a policy asks you to confirm this"),
        decision.guidance,
      );
    case "guidance":
    case "allow":
    case "defer":
      return preToolUse(undefined, undefined, decision.guidance);
  }
}

export function postToolUse(decision: Decision): Record<string, unknown> | undefined {
  if (decision.decision === "deny") {
    return {
      decision: "block",
      reason: decisionReason(decision, "a policy flagged this result"),
      ...(decision.guidance
        ? { hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext: decision.guidance } }
        : {}),
    };
  }
  if (decision.guidance) {
    return { hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext: decision.guidance } };
  }
  return undefined;
}

/** A remote decision as Claude Code output, after Claude Code's degrade rules (none today: it has ask). */
export function respond(decision: Decision, on: "tool.pre" | "tool.post"): HookOutput {
  const degraded = degradeDecision(decision, CLAUDE_CODE);
  return on === "tool.pre" ? decisionToPreToolUse(degraded) : postToolUse(degraded);
}

export function sessionStart(additionalContext: string, systemMessage?: string): Record<string, unknown> {
  return {
    hookSpecificOutput: { hookEventName: "SessionStart", additionalContext },
    ...(systemMessage ? { systemMessage } : {}),
  };
}

export function blockPrompt(reason: string): Record<string, unknown> {
  return { decision: "block", reason, suppressOriginalPrompt: true };
}
