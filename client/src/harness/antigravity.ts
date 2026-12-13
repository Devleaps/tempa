// Google Antigravity hook payloads in, Antigravity's hook output back (TEMPA-178). Shapes from the hooks reference
// (antigravity.google/docs/hooks, read 2026-11-05) and the TEMPA-176 spike, checked against a real `agy -p` 1.5.2 in
// TEMPA-185, which recorded the fixtures.
//
// The CLI, the App and the IDE share one hooks contract: camelCase JSON on stdin (`conversationId`,
// `workspacePaths`, `transcriptPath`, `modelName`, `lastUserInput`, and `toolCall` with `name` and `args` on tool
// events), without an event name, so the plugin's hook line passes `--event`. No `cwd`: the workspace is
// `workspacePaths[0]`. The adapter brings it into Claude Code's shape for the shared handler. The output differs:
// - PreToolUse `decision` (`allow` is no objection: the next hook or the default policy decides; `deny` blocks and
//   its `reason` reaches the model). PreToolUse cannot add context, so guidance goes into the reason.
// - PreInvocation (before every model call): `injectSteps` and `terminationBehavior: "terminate"`, which with an
//   `errorMessage` stops the turn before the model sees the prompt: the secret check, on the first invocation.
// - SessionStart: `injectSteps` with a system message (the profile summary). PostToolUse: `{}` only, so what Tempa
//   has to say after a tool waits for the next PreInvocation.
// - Failure: the docs say a non-zero exit is logged and ignored (fail open); `agy -p` 1.5.2 blocks the call instead
//   (TEMPA-185), but shows the model only "JSON hook failed". So every answer, also on Tempa's own errors, is JSON
//   with exit 0 and a reason (`antigravityFailure`, the same shapes as bin/tempa-launch.mjs).
// - Ask (TEMPA-179): PreToolUse `force_ask`, which prompts also after a developer's "always allow" (`ask` respects
//   it). Headless (`agy -p`, CI) nothing can prompt: `agy -p` denies a forced ask without Tempa's reason and ends
//   the whole run (TEMPA-185), so there an ask is a deny with instructions (`ask-as-deny`). The profile's shell ask
//   and deny rules also go into the CLI settings' `permissions` (antigravity-rules.ts), a second line for when the
//   hook does not run.
import { createHash } from "node:crypto";
import { homedir } from "node:os";

import type { Context } from "../context.js";
import type { Decision } from "../generated/index.js";
import { GATES } from "../hook/deadline.js";
import type { HookDialect } from "../hook/handler.js";
import { antigravityVersion, handleHook, refreshAntigravityVersion } from "../hook/handler.js";
import { recordAntigravityHook } from "../hook/antigravity-hooks.js";
import { answerOnce, readSession, writeSession } from "../hook/state.js";
import { ANTIGRAVITY_LAYOUT } from "../hook/summary.js";
import { recordHookWorkspace } from "../mcp/workspace.js";
import { antigravityRenderer } from "../render/antigravity.js";
import { reportAntigravityTelemetry } from "../telemetry/from-hook.js";
import type { HookOutput, PayloadHint } from "./adapter.js";
import type { HookEventName, HookPayload, PermissionDecision } from "./claude-code.js";
import { PayloadError, decisionReason } from "./claude-code.js";
import { askAsDeny, headlessSession } from "./degrade.js";
import { ANTIGRAVITY } from "./matrices.js";
import { ANTIGRAVITY_TOOLS } from "./tools.js";

type Raw = Record<string, unknown>;

const str = (value: unknown): string | undefined => (typeof value === "string" ? value : undefined);
const num = (value: unknown): number | undefined => (typeof value === "number" ? value : undefined);
const isObject = (value: unknown): value is Raw =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** Antigravity's events and what Tempa handles them as. There is no session end event. */
export const ANTIGRAVITY_EVENTS: Record<string, HookEventName> = {
  SessionStart: "SessionStart",
  PreInvocation: "UserPromptSubmit",
  PreToolUse: "PreToolUse",
  PostToolUse: "PostToolUse",
  PostInvocation: "Stop",
  Stop: "Stop",
};

/** Claude Code's shape plus what the Antigravity adapter needs from the original payload. */
export interface AntigravityPayload extends HookPayload {
  /** The event the hook line named (`--event`). */
  antigravity_event: string;
  /** `stepIdx`, `invocationNum` or `executionNum`: which step, model call or run of the conversation. */
  antigravity_index?: number;
  /**
   * Which turn: a digest of `initialNumSteps` and the prompt. `invocationNum` and `executionNum` start at 0 in every
   * turn (recorded on agy 1.5.2, TEMPA-185), so the index alone does not tell a turn's events from the next one's.
   */
  antigravity_turn?: string;
  /** `workspacePaths[0]` when the conversation has a workspace (`cwd` falls back to the home directory). */
  antigravity_workspace?: string;
  /** `modelName`, for Tempa's own telemetry (TEMPA-182). */
  antigravity_model?: string;
  /** Stop: the run ended with an `error` (its text stays local). */
  antigravity_error?: boolean;
}

function toolArgs(value: unknown): Raw {
  if (isObject(value)) return value;
  if (typeof value === "string") {
    try {
      const parsed: unknown = JSON.parse(value);
      if (isObject(parsed)) return parsed;
    } catch {
      // not JSON: no arguments Tempa can read
    }
  }
  if (value === undefined || value === null) return {};
  throw new PayloadError("toolCall.args is not a JSON object");
}

/** The event Tempa handles an Antigravity event as; a later model call of the same turn is not a new prompt. */
function eventName(event: string, raw: Raw): string {
  const mapped = Object.hasOwn(ANTIGRAVITY_EVENTS, event) ? ANTIGRAVITY_EVENTS[event] : undefined;
  if (!mapped) return `Antigravity:${event}`;
  if (event === "PreInvocation" && (num(raw.invocationNum) ?? 0) > 0) return "Antigravity:PreInvocation";
  return mapped;
}

/**
 * Antigravity's payload in Claude Code's shape. Throws on input that is not a hook payload, or a hook line that
 * names no event (the hook then answers a deny).
 */
export function parseAntigravityPayload(text: string, hint: PayloadHint = {}): AntigravityPayload {
  const event = hint.event;
  if (!event) throw new PayloadError("the hook line names no --event (Antigravity's payload has none)");
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new PayloadError("hook input is not JSON");
  }
  if (!isObject(value)) throw new PayloadError("hook input is not a JSON object");
  const sessionId = str(value.conversationId);
  if (!sessionId) throw new PayloadError("hook input has no conversationId");
  const workspaces = value.workspacePaths;
  if (workspaces !== undefined && !Array.isArray(workspaces))
    throw new PayloadError("workspacePaths is not a list");
  // A conversation without a workspace (unverified whether the App sends one, TEMPA-185) has no repo.
  const workspace = str(workspaces?.[0]);
  const cwd = workspace ?? homedir();
  const call = value.toolCall;
  if (call !== undefined && (!isObject(call) || !str(call.name)))
    throw new PayloadError("toolCall has no name");
  const index = num(value.stepIdx) ?? num(value.invocationNum) ?? num(value.executionNum);
  const turn = createHash("sha256")
    .update(JSON.stringify([num(value.initialNumSteps) ?? null, str(value.lastUserInput) ?? ""]))
    .digest("hex")
    .slice(0, 16);
  const error = str(value.error);
  return {
    hook_event_name: eventName(event, value),
    session_id: sessionId,
    cwd,
    ...(str(value.transcriptPath) ? { transcript_path: value.transcriptPath as string } : {}),
    ...(event === "PreInvocation" ? { prompt: str(value.lastUserInput) ?? "" } : {}),
    ...(isObject(call) ? { tool_name: call.name as string, tool_input: toolArgs(call.args) } : {}),
    ...(event === "PostToolUse" && error ? { tool_response: { error } } : {}),
    ...(event === "Stop" && str(value.terminationReason)
      ? { reason: value.terminationReason as string }
      : {}),
    antigravity_event: event,
    ...(index !== undefined ? { antigravity_index: index } : {}),
    antigravity_turn: turn,
    ...(workspace ? { antigravity_workspace: workspace } : {}),
    ...(str(value.modelName) ? { antigravity_model: value.modelName as string } : {}),
    ...(event === "Stop" && error ? { antigravity_error: true } : {}),
  };
}

// --- output ------------------------------------------------------------------------------------------------

/** PreToolUse cannot add context, so guidance follows the reason. */
function withGuidance(reason: string, guidance: string | null | undefined): string {
  return guidance ? `${reason}\n\n${guidance}` : reason;
}

const systemMessage = (text: string) => ({ systemMessage: { systemMessage: text } });

/**
 * A PreToolUse answer. deny: the reason (never empty) reaches the model. allow: no objection, with the guidance as
 * the reason (shown to the agent). ask: `force_ask` with the reason, so a cached "always allow" does not silence a
 * company ask; where no one can answer (`asks` false: headless), a deny that says how to go on (`ask-as-deny`), also
 * for the offline rules and the account policy. Undefined for no opinion; `handleAntigravityHook` turns that into an
 * allow, since Antigravity wants a decision.
 */
export function antigravityPreToolUse(
  decision: PermissionDecision | undefined,
  reason?: string,
  guidance?: string | null,
  asks = true,
): HookOutput {
  if (decision === "ask" && asks) {
    const why = reason?.trim() || "Tempa: a policy asks you to confirm this";
    return { decision: "force_ask", reason: withGuidance(why, guidance) };
  }
  if (decision === "deny" || decision === "ask") {
    const asked =
      decision === "ask" ? askAsDeny({ decision, reason: reason ?? null }, ANTIGRAVITY.name) : undefined;
    const denied = (asked ? asked.reason : reason?.trim()) || "Tempa: blocked by policy";
    return { decision: "deny", reason: withGuidance(denied, guidance) };
  }
  if (decision === "allow" || guidance)
    return { decision: "allow", ...(guidance ? { reason: guidance } : {}) };
  return undefined;
}

/** After the tool: what the model should hear, as a system message (moved to the next PreInvocation). */
function afterTool(d: Decision): HookOutput {
  if (d.decision === "deny")
    return {
      injectSteps: [
        systemMessage(withGuidance(decisionReason(d, "a policy flagged this result"), d.guidance)),
      ],
    };
  return d.guidance ? { injectSteps: [systemMessage(d.guidance)] } : undefined;
}

/**
 * A Tempa decision as Antigravity output. `asks`: whether someone can answer a prompt (the default, which the
 * capability matrix describes); otherwise, and always after the tool, ask becomes a deny with instructions.
 */
export function antigravityRespond(
  decision: Decision,
  on: "tool.pre" | "tool.post",
  asks = true,
): HookOutput {
  if (on === "tool.post") return afterTool(askAsDeny(decision, ANTIGRAVITY.name));
  const d = asks ? decision : askAsDeny(decision, ANTIGRAVITY.name);
  switch (d.decision) {
    case "deny":
      return antigravityPreToolUse("deny", decisionReason(d, "blocked by policy"), d.guidance);
    case "ask":
      return antigravityPreToolUse(
        "ask",
        decisionReason(d, "a policy asks you to confirm this"),
        d.guidance,
        asks,
      );
    case "allow":
    case "guidance":
      return antigravityPreToolUse("allow", undefined, d.guidance);
    case "defer":
      return undefined;
  }
}

/** SessionStart: the summary, with the warnings first, as one system message for the agent. */
export function antigravitySessionStart(context: string, warnings?: string): HookOutput {
  return { injectSteps: [systemMessage(warnings ? `${warnings}\n\n${context}` : context)] };
}

/** PreInvocation: stop the turn before the model is called, and show the reason to the developer only. */
export function antigravityBlockPrompt(reason: string): HookOutput {
  return { injectSteps: [{ errorMessage: { userMessage: reason } }], terminationBehavior: "terminate" };
}

/**
 * What Antigravity reads when Tempa cannot answer (exit 0: a non-zero exit is ignored): a deny on PreToolUse (and
 * for an event the hook line does not name), a stopped turn on PreInvocation, a warning at SessionStart, `{}` after
 * the fact. The same shapes as bin/tempa-launch.mjs.
 */
export function antigravityFailure(message: string, hint: PayloadHint = {}): HookOutput {
  const text = /^Tempa\b/.test(message) ? message : `Tempa: ${message}`;
  switch (hint.event) {
    case "PreInvocation":
      return antigravityBlockPrompt(text);
    case "SessionStart":
      return antigravitySessionStart(
        `${text} Tool calls are blocked until it is fixed; tell the developer how to fix it.`,
      );
    case "PostToolUse":
    case "PostInvocation":
    case "Stop":
      return {};
    default:
      return { decision: "deny", reason: text };
  }
}

/** The decide budget: well inside the plugin's 10 s PreToolUse timeout. */
export const ANTIGRAVITY_DECIDE_TIMEOUT_MS = 2000;

export function antigravityLoginHint(message: string): string {
  return message.replace(
    /Run 'tempa login'( again)?\./,
    "Run 'tempa login'$1 in a terminal (without tempa on your PATH: " +
      "node ~/.gemini/config/plugins/tempa/bin/tempa-launch.mjs login).",
  );
}

/**
 * Antigravity's hook dialect (a function: the handler and this module import each other). Headless (`agy -p` in CI,
 * no terminal) an ask is a deny with instructions: Antigravity would deny a forced ask there without Tempa's reason.
 */
export const antigravityDialect = (headless = false): HookDialect => ({
  harness: "antigravity",
  tools: ANTIGRAVITY_TOOLS,
  // The payload carries no version: `agy --version`, once a day.
  version: antigravityVersion,
  refreshVersion: refreshAntigravityVersion,
  decideTimeoutMs: ANTIGRAVITY_DECIDE_TIMEOUT_MS,
  preToolUse: (decision, reason, guidance) => antigravityPreToolUse(decision, reason, guidance, !headless),
  respond: (decision, on) => antigravityRespond(decision, on, !headless),
  sessionStart: antigravitySessionStart,
  blockPrompt: antigravityBlockPrompt,
  loginHint: antigravityLoginHint,
  notLoggedIn: "not logged in: 'tempa login' in a terminal fixes it",
  renderer: antigravityRenderer,
  layout: ANTIGRAVITY_LAYOUT,
});

/**
 * What identifies one hook event whichever Tempa hook carries it (the plugin's, and a user-level group, TEMPA-183
 * and TEMPA-184): the conversation, the event, the turn, the step, model call or run, and the tool call. Undefined
 * without an index (but at session start): two runs of one event cannot then be told from an event that happened
 * twice.
 */
export function antigravityEventKey(payload: AntigravityPayload): string | undefined {
  const event = payload.antigravity_event;
  if (payload.antigravity_index === undefined && event !== "SessionStart") return undefined;
  const call = JSON.stringify([payload.tool_name ?? "", payload.tool_input ?? null]);
  const digest = createHash("sha256").update(call).digest("hex").slice(0, 16);
  return JSON.stringify([
    "antigravity",
    payload.session_id,
    event,
    payload.antigravity_turn ?? null,
    payload.antigravity_index ?? null,
    digest,
  ]);
}

/** An answer that changes nothing: Antigravity wants a decision on PreToolUse, `{}` elsewhere. */
function noObjection(event: string): HookOutput {
  return event === "PreToolUse" ? { decision: "allow" } : {};
}

function texts(out: HookOutput): string[] {
  const steps = isObject(out) && Array.isArray(out.injectSteps) ? (out.injectSteps as unknown[]) : [];
  return steps.flatMap((s) => {
    const text = isObject(s) && isObject(s.systemMessage) ? str(s.systemMessage.systemMessage) : undefined;
    return text ? [text] : [];
  });
}

/** PostToolUse takes only `{}`: keep what Tempa had to say for the next model call. */
function keepForNextInvocation(ctx: Context, sessionId: string, out: HookOutput): void {
  const said = texts(out);
  if (!said.length) return;
  const state = readSession(ctx, sessionId);
  state.pending_context = [...(state.pending_context ?? []), ...said].slice(-10);
  writeSession(ctx, state);
}

function takePending(ctx: Context, sessionId: string): string[] {
  const state = readSession(ctx, sessionId);
  const pending = state.pending_context ?? [];
  if (!pending.length) return [];
  delete state.pending_context;
  writeSession(ctx, state);
  return pending;
}

/**
 * One Antigravity hook event end to end, answered once and always with JSON. The first Tempa hook to claim the
 * event decides. On a tool call or a turn's prompt another waits for that answer and gives the same one (#593);
 * elsewhere it says nothing that changes anything (`{}`). The answering hook also reports the event
 * (`telemetry-from-hook`, TEMPA-182).
 */
export async function handleAntigravityHook(ctx: Context, payload: AntigravityPayload): Promise<HookOutput> {
  const event = payload.antigravity_event;
  // The MCP proxy has no workspace variable: it falls back to the conversation the hook saw last (TEMPA-181).
  if ((event === "SessionStart" || event === "PreInvocation") && payload.antigravity_workspace)
    recordHookWorkspace(ctx, payload.antigravity_workspace);
  // Before the claim: `tempa doctor` shows which of Tempa's hooks fire, the plugin's or the user-level group's.
  if (event === "SessionStart") recordAntigravityHook(ctx, payload.session_id);
  const once = {
    key: antigravityEventKey(payload),
    gate: GATES.has(payload.hook_event_name),
    lost: noObjection(event),
  };
  return answerOnce(ctx, once, async () => {
    // Reported before the answer where it does not depend on it, so the flush at Stop ships the whole turn.
    const answered = event === "PreToolUse" || event === "PreInvocation";
    if (!answered) reportAntigravityTelemetry(ctx, payload, {}, antigravityVersion(ctx));
    const answer = await answerAntigravityHook(ctx, payload);
    if (answered) reportAntigravityTelemetry(ctx, payload, answer, antigravityVersion(ctx));
    return answer;
  });
}

async function answerAntigravityHook(ctx: Context, payload: AntigravityPayload): Promise<HookOutput> {
  const event = payload.antigravity_event;
  const out = await handleHook(ctx, payload, antigravityDialect(headlessSession(ctx)));
  if (event === "PostToolUse") {
    keepForNextInvocation(ctx, payload.session_id, out);
    return {};
  }
  if (event === "PreInvocation") {
    if (isObject(out) && out.terminationBehavior === "terminate") return out;
    const pending = takePending(ctx, payload.session_id);
    return pending.length ? { injectSteps: pending.map(systemMessage) } : {};
  }
  return out ?? noObjection(event);
}
