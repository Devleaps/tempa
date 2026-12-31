// GitHub Copilot hook payloads in (Copilot CLI and VS Code), Copilot's hook output back (TEMPA-160).
// Shapes from the hooks configuration reference (docs.github.com/en/copilot/reference/hooks-configuration, read
// 2026-11-01). Copilot sends one of two payloads:
// - camelCase (`sessionId`, `timestamp`, `cwd`, `toolName`, `toolArgs`, `traceparent`, ...) for camelCase event
//   names, which the plugin's hooks use; it carries no event name, so the hook passes `--event <name>` (recorded
//   from the Copilot CLI 1.0.105, TEMPA-167);
// - the VS Code-compatible one (`hook_event_name`, `session_id`, `tool_name`, `tool_input`, ...) for PascalCase
//   event names and in VS Code, whose `tool_name` is Claude Code's name (`Bash`); not recorded yet.
// Both are brought into Claude Code's payload shape for the shared handler (hook/handler.ts).
import { createHash } from "node:crypto";

import type { Context } from "../context.js";
import type { Decision } from "../generated/index.js";
import type { HookDialect } from "../hook/handler.js";
import { copilotVersion, handleHook, refreshCopilotVersion } from "../hook/handler.js";
import { readLastEvent, writeLastEvent } from "../hook/state.js";
import { COPILOT_LAYOUT } from "../hook/summary.js";
import { copilotRenderer } from "../render/copilot.js";
import type { HookOutput, PayloadHint } from "./adapter.js";
import type { HookEventName, HookPayload, PermissionDecision } from "./claude-code.js";
import { PayloadError, decisionReason, isKnownEvent } from "./claude-code.js";
import { degradeDecision } from "./degrade.js";
import { COPILOT } from "./matrices.js";
import type { ToolTable } from "./tools.js";
import { CLAUDE_CODE_TOOLS, COPILOT_TOOLS, normaliseTool } from "./tools.js";

/** The camelCase event names the plugin's hooks.json uses, and what Tempa handles them as. */
export const COPILOT_EVENTS: Record<string, HookEventName> = {
  sessionStart: "SessionStart",
  userPromptSubmitted: "UserPromptSubmit",
  preToolUse: "PreToolUse",
  postToolUse: "PostToolUse",
  agentStop: "Stop",
  sessionEnd: "SessionEnd",
};

/** `camel`: Copilot's own payload. `vscode`: the VS Code-compatible one, with Claude Code's tool names. */
export type CopilotShape = "camel" | "vscode";

export interface CopilotPayload {
  shape: CopilotShape;
  /** The payload in Claude Code's shape. */
  hook: HookPayload;
  /** The event's `timestamp` in epoch milliseconds (a number in camelCase payloads, ISO in the other shape). */
  at?: number;
}

function epochMs(value: unknown): number | undefined {
  const ms = typeof value === "number" ? value : typeof value === "string" ? Date.parse(value) : Number.NaN;
  return Number.isFinite(ms) ? ms : undefined;
}

function withTime(payload: CopilotPayload, raw: Raw): CopilotPayload {
  const at = epochMs(raw.timestamp);
  return at === undefined ? payload : { ...payload, at };
}

/**
 * The VS Code-compatible payload names tools as Claude Code does; Copilot's own names are accepted too, in case
 * VS Code sends them. MCP tools as `mcp__<server>__<tool>`, as in Claude Code: unverified for Copilot.
 */
export const COPILOT_VSCODE_TOOLS: ToolTable = {
  ...CLAUDE_CODE_TOOLS,
  harness: "copilot",
  tools: { ...COPILOT_TOOLS.tools, ...CLAUDE_CODE_TOOLS.tools },
  unverified: ["mcp__<server>__<tool>"],
  claudeCodeNames: COPILOT_TOOLS.claudeCodeNames ?? {},
  source: "GitHub Docs, hooks configuration: PascalCase payloads report Claude Code's tool names, 2026-11-01",
};

export function copilotTools(shape: CopilotShape): ToolTable {
  return shape === "camel" ? COPILOT_TOOLS : COPILOT_VSCODE_TOOLS;
}

type Raw = Record<string, unknown>;

const str = (value: unknown): string | undefined => (typeof value === "string" ? value : undefined);

export function parseCopilotPayload(text: string, hint: PayloadHint = {}): CopilotPayload {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new PayloadError("hook input is not JSON");
  }
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new PayloadError("hook input is not a JSON object");
  const raw = value as Raw;
  return withTime(
    typeof raw.hook_event_name === "string" ? fromVsCode(raw) : fromCamel(raw, hint.event),
    raw,
  );
}

function fromVsCode(raw: Raw): CopilotPayload {
  const cwd = requireCwd(raw);
  const result = raw.tool_result ?? raw.tool_response;
  const hook: HookPayload = {
    hook_event_name: raw.hook_event_name as string,
    session_id: str(raw.session_id) || fallbackSessionId(cwd),
    cwd,
    ...optional("source", str(raw.source)),
    ...optional("prompt", str(raw.prompt)),
    ...optional("tool_name", str(raw.tool_name)),
    ...optional("tool_input", toolInput(raw.tool_input, str(raw.tool_name))),
    ...optional("tool_response", result),
    ...optional("reason", str(raw.reason)),
    ...optional("transcript_path", str(raw.transcript_path)),
    ...optional("parent_session_id", str(raw.parent_agent_id)),
  };
  return { shape: "vscode", hook };
}

function fromCamel(raw: Raw, event: string | undefined): CopilotPayload {
  const name = event ?? inferEvent(raw);
  const mapped = Object.hasOwn(COPILOT_EVENTS, name) ? COPILOT_EVENTS[name] : undefined;
  if (!mapped) throw new PayloadError(`unsupported Copilot hook event ${name}`);
  const cwd = requireCwd(raw);
  const hook: HookPayload = {
    hook_event_name: mapped,
    session_id: str(raw.sessionId) || fallbackSessionId(cwd),
    cwd,
    ...optional("source", str(raw.source)),
    ...optional("prompt", str(raw.prompt)),
    ...optional("tool_name", str(raw.toolName)),
    ...optional("tool_input", toolInput(raw.toolArgs, str(raw.toolName))),
    ...optional("tool_response", raw.toolResult),
    ...optional("reason", mapped === "SessionEnd" ? str(raw.reason) : undefined),
    ...optional("transcript_path", str(raw.transcriptPath)),
    ...optional("parent_session_id", str(raw.parentAgentId)),
  };
  return { shape: "camel", hook };
}

/** Without `--event`: the fields only one event carries. A payload none of them match fails closed. */
function inferEvent(raw: Raw): string {
  if ("toolResult" in raw) return "postToolUse";
  if ("toolName" in raw) return "preToolUse";
  if ("prompt" in raw) return "userPromptSubmitted";
  if ("stopReason" in raw || "transcriptPath" in raw) return "agentStop";
  if ("reason" in raw) return "sessionEnd";
  if ("source" in raw || "initialPrompt" in raw) return "sessionStart";
  throw new PayloadError("hook input has no event name and no field that names one; pass --event");
}

function requireCwd(raw: Raw): string {
  const cwd = str(raw.cwd);
  if (cwd === undefined) throw new PayloadError("hook input has no cwd");
  return cwd;
}

/**
 * `toolArgs` is an object in what the Copilot CLI sends (1.0.105, TEMPA-167) and a JSON string in the docs'
 * examples; both are taken, anything else fails closed. Except `apply_patch` (the edit tool of GPT models),
 * whose arguments are the patch as plain text (recorded from 1.0.114): it goes in `command`, as Codex sends it.
 */
function toolInput(value: unknown, tool: string | undefined): Record<string, unknown> | undefined {
  if (value === undefined || value === null) return undefined;
  if (tool === "apply_patch" && typeof value === "string" && /^\s*\*\*\* Begin Patch/.test(value))
    return { command: value };
  let parsed = value;
  if (typeof value === "string") {
    try {
      parsed = JSON.parse(value);
    } catch {
      throw new PayloadError("toolArgs is not JSON");
    }
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
    throw new PayloadError("tool arguments are not a JSON object");
  return parsed as Record<string, unknown>;
}

/** A payload without a session id (older Copilot versions): one session per working directory. */
function fallbackSessionId(cwd: string): string {
  return `copilot-${createHash("sha256").update(cwd).digest("hex").slice(0, 32)}`;
}

function optional<K extends string, V>(key: K, value: V | undefined): Partial<Record<K, V>> {
  return value === undefined ? {} : ({ [key]: value } as Record<K, V>);
}

// --- output ------------------------------------------------------------------------------------------------

/** Guidance cannot go next to a preToolUse decision in Copilot, so it follows the reason. */
function withGuidance(reason: string | undefined, guidance: string | null | undefined): string | undefined {
  if (!guidance) return reason;
  return reason ? `${reason}\n\n${guidance}` : guidance;
}

export function copilotPreToolUse(
  shape: CopilotShape,
  decision: PermissionDecision | undefined,
  reason?: string,
  guidance?: string | null,
): HookOutput {
  if (!decision) return undefined;
  const permissionDecisionReason = withGuidance(reason, guidance);
  const out = {
    permissionDecision: decision,
    ...optional("permissionDecisionReason", permissionDecisionReason),
  };
  if (shape === "camel") return out;
  return {
    ...out,
    hookSpecificOutput: {
      hookEventName: "PreToolUse",
      ...out,
      ...optional("additionalContext", guidance ?? undefined),
    },
  };
}

function postToolUse(shape: CopilotShape, additionalContext: string | undefined): HookOutput {
  if (!additionalContext) return undefined;
  if (shape === "camel") return { additionalContext };
  return { additionalContext, hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext } };
}

/** A Tempa decision as Copilot output. Copilot has a real ask (autopilot and the cloud agent turn it into deny). */
export function copilotRespond(
  shape: CopilotShape,
  decision: Decision,
  on: "tool.pre" | "tool.post",
): HookOutput {
  const d = degradeDecision(decision, COPILOT);
  if (on === "tool.post") {
    const flagged = d.decision === "deny" ? decisionReason(d, "a policy flagged this result") : undefined;
    return postToolUse(shape, [flagged, d.guidance].filter(Boolean).join("\n\n") || undefined);
  }
  switch (d.decision) {
    case "deny":
      return copilotPreToolUse(shape, "deny", decisionReason(d, "blocked by policy"), d.guidance);
    case "ask":
      return copilotPreToolUse(
        shape,
        "ask",
        decisionReason(d, "a policy asks you to confirm this"),
        d.guidance,
      );
    case "guidance":
      return copilotPreToolUse(shape, "allow", decisionReason(d, "allowed with guidance"), d.guidance);
    case "allow":
      return copilotPreToolUse(shape, "allow", decisionReason(d, "allowed by policy"), d.guidance);
    case "defer":
      // No decision leaves the call to Copilot's own permissions; guidance has nowhere to go before the call.
      return undefined;
  }
}

/** Copilot only reads `additionalContext` at session start, so warnings go in front of the summary. */
export function copilotSessionStart(
  shape: CopilotShape,
  context: string,
  systemMessage?: string,
): HookOutput {
  const additionalContext = systemMessage ? `${systemMessage}\n\n${context}` : context;
  if (shape === "camel") return { additionalContext };
  return {
    additionalContext,
    hookSpecificOutput: { hookEventName: "SessionStart", additionalContext },
    ...optional("systemMessage", systemMessage),
  };
}

/** The decide budget: Copilot allows a tool call whose hook times out (`timeoutSec` 10 in the plugin). */
export const COPILOT_DECIDE_TIMEOUT_MS = 2000;

export function copilotLoginHint(message: string): string {
  return message.replace(
    /Run 'tempa login'( again)?\./,
    "Run 'tempa login'$1 in a terminal (without tempa on your PATH: " +
      "~/.copilot/installed-plugins/devleaps/tempa/bin/tempa-launch login).",
  );
}

/** Copilot's hook dialect for one payload shape. */
export function copilotDialect(shape: CopilotShape): HookDialect {
  return {
    harness: "copilot",
    tools: copilotTools(shape),
    // Copilot does not tell its hooks its version: `copilot --version`, once a day (TEMPA-165). VS Code's
    // Copilot reports the CLI's version when one is installed, else `unknown`.
    version: copilotVersion,
    refreshVersion: refreshCopilotVersion,
    decideTimeoutMs: COPILOT_DECIDE_TIMEOUT_MS,
    preToolUse: (decision, reason) => copilotPreToolUse(shape, decision, reason),
    respond: (decision, on) => copilotRespond(shape, decision, on),
    sessionStart: (context, systemMessage) => copilotSessionStart(shape, context, systemMessage),
    // A command hook cannot block a prompt in Copilot (its output is dropped): the secret check only keeps the
    // prompt out of work tracking. The VS Code-compatible shape gets Claude Code's block, in case it is read.
    blockPrompt: (reason) =>
      shape === "vscode" ? { decision: "block", reason, suppressOriginalPrompt: true } : undefined,
    loginHint: copilotLoginHint,
    notLoggedIn: "not logged in: 'tempa login' in a terminal fixes it",
    renderer: copilotRenderer,
    layout: COPILOT_LAYOUT,
  };
}

export function isHandledCopilotEvent(payload: CopilotPayload): boolean {
  return isKnownEvent(payload.hook.hook_event_name);
}

// --- one answer per event (TEMPA-161) -----------------------------------------------------------------------

/**
 * Copilot runs every hook it finds: its plugin's and those in the repo's `.claude/settings*.json`, one after the
 * other. A second run of the same event within this window repeats the first answer instead of deciding (and
 * rendering, and reporting) again. A tool call repeated this fast gets the same answer, which is the same anyway.
 */
export const DUPLICATE_WINDOW_MS = 10_000;

/** JSON with sorted keys, so the same input gives the same text whichever payload carried it. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object")
    return `{${Object.keys(value)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonical((value as Record<string, unknown>)[k])}`)
      .join(",")}}`;
  return JSON.stringify(value ?? null);
}

/**
 * The event whichever shape carried it: its time, Claude Code's tool name (or the MCP tool), the input, the prompt.
 * Undefined without a timestamp: two runs of one event cannot then be told from a tool call made twice.
 */
export function eventKey(payload: CopilotPayload): string | undefined {
  const hook = payload.hook;
  if (payload.at === undefined) return undefined;
  const tools = copilotTools(payload.shape);
  const tool = normaliseTool(tools, hook.tool_name ?? "", hook.tool_input ?? {});
  const name = tool.mcp
    ? `mcp:${tool.mcp.server}/${tool.mcp.endpoint ?? ""}/${tool.mcp.tool}`
    : (tools.claudeCodeNames?.[tool.name] ?? tool.name);
  const text = canonical([
    payload.at,
    hook.hook_event_name,
    name,
    hook.tool_input ?? null,
    hook.prompt ?? null,
  ]);
  return createHash("sha256").update(text).digest("hex");
}

/** An answer given in one shape, for a run that reads the other. */
export function reshape(output: HookOutput, from: CopilotShape, to: CopilotShape, event: string): HookOutput {
  if (from === to || !output) return output;
  const top: Record<string, unknown> = { ...output };
  delete top.hookSpecificOutput;
  delete top.systemMessage;
  if (to === "camel") return Object.keys(top).length ? top : undefined;
  if (!["PreToolUse", "PostToolUse", "SessionStart"].includes(event)) return top;
  return { ...top, hookSpecificOutput: { hookEventName: event, ...top } };
}

/** One Copilot hook event end to end, answered once however many times Copilot runs Tempa for it. */
export async function handleCopilotHook(ctx: Context, payload: CopilotPayload): Promise<HookOutput> {
  const sessionId = payload.hook.session_id;
  const key = eventKey(payload);
  if (!key) return handleHook(ctx, payload.hook, copilotDialect(payload.shape));
  const last = readLastEvent(ctx, sessionId);
  if (last?.key === key && ctx.now() - Date.parse(last.at) < DUPLICATE_WINDOW_MS)
    return reshape(
      (last.output ?? undefined) as HookOutput,
      last.shape as CopilotShape,
      payload.shape,
      payload.hook.hook_event_name,
    );
  const output = await handleHook(ctx, payload.hook, copilotDialect(payload.shape));
  writeLastEvent(ctx, sessionId, {
    key,
    at: new Date(ctx.now()).toISOString(),
    shape: payload.shape,
    output: output ?? null,
  });
  return output;
}

/** Claude Code keeps transcripts as `<config dir>/projects/<project>/<session>.jsonl`. */
const CLAUDE_TRANSCRIPT = /[\\/]projects[\\/][^\\/]+[\\/][^\\/]+\.jsonl$/;

/**
 * Claude Code's payload as Copilot sends it to a `.claude/settings*.json` hook: with a `timestamp`, which Claude
 * Code does not send, and without Claude Code's transcript (Copilot sends none, or one in its own session state;
 * hooks configuration reference, read 2026-11-01). Should Claude Code ever add a timestamp, its transcript path
 * still tells it apart. `tempa hook --harness claude-code` then answers as Copilot (TEMPA-161).
 */
export function isCopilotPayload(raw: object): boolean {
  const fields = raw as Record<string, unknown>;
  if (typeof fields.timestamp !== "string") return false;
  const transcript = fields.transcript_path;
  return typeof transcript !== "string" || !CLAUDE_TRANSCRIPT.test(transcript);
}
