// What the conformance suite (conformance.test.ts, TEMPA-137) needs to know about one harness: how to write a
// harness-neutral event as the harness's own hook payload, and how to read its hook output back. Everything the
// suite checks is the adapter's own code (parsePayload, toEvent, respond, handle); a kit only speaks the format.
// A new adapter adds a kit here; the suite fails while a supported harness has none.
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../src/context.js";
import type { HarnessId, HookOutput } from "../src/harness/adapter.js";
import type { ToolKind } from "../src/generated/index.js";
import type { ToolTable } from "../src/harness/tools.js";
import {
  ANTIGRAVITY_TOOLS,
  CLAUDE_CODE_TOOLS,
  CODEX_TOOLS,
  COPILOT_TOOLS,
  GEMINI_CLI_TOOLS,
} from "../src/harness/tools.js";

export type NeutralEvent =
  | { type: "session.start" }
  | { type: "prompt.submit"; prompt: string }
  | { type: "tool.pre"; tool: string; input: Record<string, unknown> }
  | { type: "tool.post"; tool: string; input: Record<string, unknown>; response: unknown }
  | { type: "turn.stop" }
  | { type: "session.end" };

export interface Verdict {
  decision: string;
  reason?: string;
}

export interface ConformanceKit {
  /** Shown in the test names; a harness with two payload forms has two kits. */
  label: string;
  harness: HarnessId;
  /** The tool names this payload form uses, for one tool of every kind. */
  tools: ToolTable;
  /** Kinds this form cannot express yet, with the reason (listed as skipped). */
  unsupportedKinds: Partial<Record<ToolKind, string>>;
  /** Lifecycle events the harness has no hook for, with the reason (listed as skipped). */
  unsupportedEvents?: Partial<Record<NeutralEvent["type"], string>>;
  /**
   * Set, with the reason, when the harness has no allow in its hook output: an allow is then no decision (the
   * harness's own approval decides), and the suite expects no verdict where others expect `allow`.
   */
  allowIsNoDecision?: string;
  /**
   * What the harness's install has told Tempa before a session, for a harness whose answers depend on it (the
   * Gemini CLI version that `gemini --version` reported, TEMPA-152). The suite runs it on every test machine.
   */
  prepare?(ctx: Context): void;
  /** stdin for the hook, and the `--event` the plugin passes (for payloads that do not name their event). */
  payload(event: NeutralEvent, session: string, cwd: string): { stdin: string; event?: string };
  /** The permission decision of a tool.pre answer; undefined when the hook has no opinion. */
  verdict(out: HookOutput): Verdict | undefined;
  /** The text a session start gives the model (warnings included). */
  context(out: HookOutput): string;
}

type Out = Record<string, unknown> & { hookSpecificOutput?: Record<string, unknown> };
const asOut = (out: HookOutput): Out => (out ?? {}) as Out;
const text = (value: unknown): string => (typeof value === "string" ? value : "");

const CLAUDE_EVENTS: Record<NeutralEvent["type"], string> = {
  "session.start": "SessionStart",
  "prompt.submit": "UserPromptSubmit",
  "tool.pre": "PreToolUse",
  "tool.post": "PostToolUse",
  "turn.stop": "Stop",
  "session.end": "SessionEnd",
};

/** Claude Code's payload, also what Copilot sends in VS Code (with Claude Code's tool names). */
function claudeShape(e: NeutralEvent, session: string, cwd: string, responseKey: string): string {
  const base = { hook_event_name: CLAUDE_EVENTS[e.type], session_id: session, cwd };
  switch (e.type) {
    case "session.start":
      return JSON.stringify({ ...base, source: "startup" });
    case "prompt.submit":
      return JSON.stringify({ ...base, prompt: e.prompt });
    case "tool.pre":
      return JSON.stringify({ ...base, tool_name: e.tool, tool_input: e.input });
    case "tool.post":
      return JSON.stringify({ ...base, tool_name: e.tool, tool_input: e.input, [responseKey]: e.response });
    case "turn.stop":
      return JSON.stringify(base);
    case "session.end":
      return JSON.stringify({ ...base, reason: "other" });
  }
}

const claudeVerdict = (out: HookOutput): Verdict | undefined => {
  const specific = asOut(out).hookSpecificOutput ?? {};
  const decision = text(specific.permissionDecision);
  return decision ? { decision, reason: text(specific.permissionDecisionReason) } : undefined;
};

const topLevelVerdict = (out: HookOutput): Verdict | undefined => {
  const decision = text(asOut(out).permissionDecision);
  return decision ? { decision, reason: text(asOut(out).permissionDecisionReason) } : undefined;
};

export const CLAUDE_CODE_KIT: ConformanceKit = {
  label: "claude-code",
  harness: "claude-code",
  tools: CLAUDE_CODE_TOOLS,
  unsupportedKinds: {},
  allowIsNoDecision:
    "Tempa never allows for Claude Code, so its own permission prompt and settings decide (TEMPA-213)",
  payload: (e, session, cwd) => ({ stdin: claudeShape(e, session, cwd, "tool_response") }),
  verdict: claudeVerdict,
  context: (out) =>
    [text(asOut(out).systemMessage), text(asOut(out).hookSpecificOutput?.additionalContext)].join("\n"),
};

const COPILOT_EVENTS: Record<NeutralEvent["type"], string> = {
  "session.start": "sessionStart",
  "prompt.submit": "userPromptSubmitted",
  "tool.pre": "preToolUse",
  "tool.post": "postToolUse",
  "turn.stop": "agentStop",
  "session.end": "sessionEnd",
};

/** Every Copilot event has its own time; two runs of one event share it (TEMPA-161). */
let clock = 1793534400000;

/** Copilot's own camelCase payload; the plugin's hooks pass the event with `--event`. */
function copilotCamel(e: NeutralEvent, session: string, cwd: string): string {
  const base = { sessionId: session, timestamp: clock++, cwd };
  switch (e.type) {
    case "session.start":
      return JSON.stringify({ ...base, source: "new" });
    case "prompt.submit":
      return JSON.stringify({ ...base, prompt: e.prompt });
    case "tool.pre":
      return JSON.stringify({ ...base, toolName: e.tool, toolArgs: JSON.stringify(e.input) });
    case "tool.post":
      return JSON.stringify({
        ...base,
        toolName: e.tool,
        toolArgs: JSON.stringify(e.input),
        toolResult: e.response,
      });
    case "turn.stop":
      return JSON.stringify({ ...base, stopReason: "end_turn" });
    case "session.end":
      return JSON.stringify({ ...base, reason: "complete" });
  }
}

export const COPILOT_KIT: ConformanceKit = {
  label: "copilot (camelCase)",
  harness: "copilot",
  tools: COPILOT_TOOLS,
  // MCP names as `<server>-<tool>`: assumed, not documented yet (TEMPA-164, verified in TEMPA-167).
  unsupportedKinds: {},
  payload: (e, session, cwd) => ({ stdin: copilotCamel(e, session, cwd), event: COPILOT_EVENTS[e.type] }),
  verdict: topLevelVerdict,
  context: (out) => text(asOut(out).additionalContext),
};

export const COPILOT_VSCODE_KIT: ConformanceKit = {
  label: "copilot (VS Code)",
  harness: "copilot",
  tools: CLAUDE_CODE_TOOLS,
  unsupportedKinds: {},
  // The hook passes --event too; the payload's own event name wins.
  payload: (e, session, cwd) => ({
    stdin: claudeShape(e, session, cwd, "tool_result"),
    event: COPILOT_EVENTS[e.type],
  }),
  verdict: topLevelVerdict,
  context: (out) => text(asOut(out).additionalContext),
};

/** Every Codex tool call and turn has its own id; one event's hooks share it (TEMPA-145). */
let codexCall = 0;

/** Codex's payload: Claude Code's shape plus the fields Codex adds (its input schemas, codex-rs/hooks). */
function codexShape(e: NeutralEvent, session: string, cwd: string): string {
  const base = JSON.parse(claudeShape(e, session, cwd, "tool_response")) as Record<string, unknown>;
  codexCall += 1;
  const turn = e.type === "session.start" || e.type === "session.end" ? {} : { turn_id: `turn-${codexCall}` };
  const permission = e.type === "session.end" ? {} : { permission_mode: "default" };
  const tool = e.type === "tool.pre" || e.type === "tool.post" ? { tool_use_id: `call-${codexCall}` } : {};
  return JSON.stringify({
    ...base,
    transcript_path: null,
    model: "gpt-5-codex",
    ...turn,
    ...permission,
    ...tool,
  });
}

export const CODEX_KIT: ConformanceKit = {
  label: "codex",
  harness: "codex",
  tools: CODEX_TOOLS,
  unsupportedKinds: {
    write: "Codex writes files with apply_patch, kind edit (TEMPA-142)",
    search: "Codex has no search tool of its own; it searches through the shell (TEMPA-142)",
  },
  allowIsNoDecision:
    "Codex rejects permissionDecision allow without updatedInput (codex-rs/hooks output_parser.rs) (TEMPA-142)",
  payload: (e, session, cwd) => ({ stdin: codexShape(e, session, cwd) }),
  verdict: claudeVerdict,
  context: (out) =>
    [text(asOut(out).systemMessage), text(asOut(out).hookSpecificOutput?.additionalContext)].join("\n"),
};

const GEMINI_EVENTS: Record<NeutralEvent["type"], string> = {
  "session.start": "SessionStart",
  "prompt.submit": "BeforeAgent",
  "tool.pre": "BeforeTool",
  "tool.post": "AfterTool",
  "turn.stop": "AfterAgent",
  "session.end": "SessionEnd",
};

/** Every Gemini event has its own time; the hooks of one event share it (TEMPA-152). */
let geminiClock = Date.parse("2026-11-04T09:00:00.000Z");

/** Gemini's payload: Claude Code's fields under Gemini's event names, with a timestamp (hooks/types.ts). */
function geminiShape(e: NeutralEvent, session: string, cwd: string): string {
  const base = {
    session_id: session,
    transcript_path: `/home/dev/.gemini/tmp/project/chats/session-${session}.json`,
    cwd,
    hook_event_name: GEMINI_EVENTS[e.type],
    timestamp: new Date(geminiClock++).toISOString(),
  };
  switch (e.type) {
    case "session.start":
      return JSON.stringify({ ...base, source: "startup" });
    case "prompt.submit":
      return JSON.stringify({ ...base, prompt: e.prompt });
    case "tool.pre":
      return JSON.stringify({ ...base, tool_name: e.tool, tool_input: e.input });
    case "tool.post":
      return JSON.stringify({ ...base, tool_name: e.tool, tool_input: e.input, tool_response: e.response });
    case "turn.stop":
      return JSON.stringify({
        ...base,
        prompt: "run the tests",
        prompt_response: "done",
        stop_hook_active: false,
      });
    case "session.end":
      return JSON.stringify({ ...base, reason: "exit" });
  }
}

export const GEMINI_KIT: ConformanceKit = {
  label: "gemini-cli",
  harness: "gemini-cli",
  tools: GEMINI_CLI_TOOLS,
  unsupportedKinds: {},
  // A Gemini CLI that asks from its hooks (v0.36.0 and newer), as the capability matrix describes; older ones are
  // tested in gemini.test.ts.
  prepare: (ctx) => {
    mkdirSync(ctx.tempaHome, { recursive: true });
    writeFileSync(join(ctx.tempaHome, "state.json"), JSON.stringify({ gemini_version: "0.66.0" }));
  },
  payload: (e, session, cwd) => ({ stdin: geminiShape(e, session, cwd) }),
  // Gemini's top-level `decision` and `reason` (hooks/types.ts HookOutput).
  verdict: (out) => {
    const decision = text(asOut(out).decision);
    return decision ? { decision, reason: text(asOut(out).reason) } : undefined;
  },
  context: (out) =>
    [text(asOut(out).systemMessage), text(asOut(out).hookSpecificOutput?.additionalContext)].join("\n"),
};

const ANTIGRAVITY_EVENTS: Record<NeutralEvent["type"], string> = {
  "session.start": "SessionStart",
  "prompt.submit": "PreInvocation",
  "tool.pre": "PreToolUse",
  "tool.post": "PostToolUse",
  "turn.stop": "Stop",
  "session.end": "Stop",
};

/** Every Antigravity tool call is a new step of the conversation; one event's hooks share it (TEMPA-178). */
let antigravityStep = 0;

/** run_command takes its command line in `CommandLine`; the suite writes shell input as `command`. */
function antigravityArgs(tool: string, input: Record<string, unknown>): Record<string, unknown> {
  if (tool !== "run_command" || typeof input.command !== "string") return input;
  const { command, ...rest } = input;
  return { CommandLine: command, Cwd: "/work/project", WaitMsBeforeAsync: 0, ...rest };
}

/** Antigravity's camelCase payload, written from its hooks reference (TEMPA-176); no event name, no cwd. */
function antigravityShape(e: NeutralEvent, session: string, cwd: string): string {
  const base = {
    conversationId: session,
    workspacePaths: [cwd],
    transcriptPath: `/home/dev/.gemini/antigravity/brain/${session}/transcript.jsonl`,
    artifactDirectoryPath: `/home/dev/.gemini/antigravity/brain/${session}`,
    modelName: "gemini-3-pro",
    lastUserInput: "run the tests",
  };
  switch (e.type) {
    case "session.start":
      return JSON.stringify(base);
    case "prompt.submit":
      return JSON.stringify({ ...base, lastUserInput: e.prompt, invocationNum: 0, initialNumSteps: 1 });
    case "tool.pre":
      return JSON.stringify({
        ...base,
        toolCall: { name: e.tool, args: antigravityArgs(e.tool, e.input) },
        stepIdx: ++antigravityStep,
      });
    case "tool.post":
      return JSON.stringify({
        ...base,
        toolCall: { name: e.tool, args: antigravityArgs(e.tool, e.input) },
        stepIdx: ++antigravityStep,
      });
    case "turn.stop":
    case "session.end":
      return JSON.stringify({
        ...base,
        executionNum: ++antigravityStep,
        terminationReason: "model_stop",
        fullyIdle: true,
      });
  }
}

export const ANTIGRAVITY_KIT: ConformanceKit = {
  label: "antigravity",
  harness: "antigravity",
  tools: ANTIGRAVITY_TOOLS,
  unsupportedKinds: {},
  unsupportedEvents: {
    "session.end": "Antigravity has no session end hook; Stop ends a turn (TEMPA-178)",
  },
  payload: (e, session, cwd) => ({
    stdin: antigravityShape(e, session, cwd),
    event: ANTIGRAVITY_EVENTS[e.type],
  }),
  // PreToolUse's top-level `decision` and `reason`; Tempa asks with `force_ask` (TEMPA-179).
  verdict: (out) => {
    const decision = text(asOut(out).decision);
    if (!decision) return undefined;
    return { decision: decision === "force_ask" ? "ask" : decision, reason: text(asOut(out).reason) };
  },
  // SessionStart's injected system messages.
  context: (out) => {
    const steps = Array.isArray(asOut(out).injectSteps) ? (asOut(out).injectSteps as Out[]) : [];
    return steps.map((s) => text((s.systemMessage as Out | undefined)?.systemMessage)).join("\n");
  },
};

export const KITS: readonly ConformanceKit[] = [
  CLAUDE_CODE_KIT,
  COPILOT_KIT,
  COPILOT_VSCODE_KIT,
  CODEX_KIT,
  GEMINI_KIT,
  ANTIGRAVITY_KIT,
];

/** A tool of `kind` as this form names it; MCP as the tempa proxy's company-docs search. */
export function toolOfKind(kit: ConformanceKit, kind: ToolKind): string {
  if (kind === "other") return "tempa_conformance_unknown_tool";
  if (kind === "mcp") {
    if (kit.tools.mcpNaming === "mcp_server_tool") return "mcp_tempa_company-docs__search";
    if (kit.tools.mcpNaming === "server-tool") return "tempa-company-docs__search";
    // The plugin's server as Antigravity renames it, in the Gemini CLI's form (unverified, TEMPA-185).
    if (kit.tools.mcpNaming === "antigravity") return "mcp_tempa_tempa_company-docs__search";
    return "mcp__tempa__company-docs__search";
  }
  const sessionTools = new Set(kit.tools.sessionTools);
  const name = Object.entries(kit.tools.tools).find(([n, k]) => k === kind && !sessionTools.has(n))?.[0];
  if (!name) throw new Error(`${kit.label} has no ${kind} tool`);
  return name;
}
