// Gemini CLI hook payloads in, Gemini's hook output back (TEMPA-152). Shapes from the hooks reference
// (geminicli.com/docs/hooks/reference) and the source (github.com/google-gemini/gemini-cli: packages/core/src/hooks
// types.ts, hookRunner.ts, hookAggregator.ts and scheduler/hook-utils.ts; read 2026-11-04). See the TEMPA-150 spike.
//
// Gemini sends Claude Code's payload shape (`hook_event_name`, `session_id`, `cwd`, `tool_name`, `tool_input`,
// `tool_response`, plus `timestamp` and, for MCP tools, `mcp_context`) under its own event names, which the adapter
// renames for the shared handler. The output differs:
// - `decision` (`allow`, `deny`) and `reason` at the top level. A BeforeTool deny is the tool error the model sees;
//   an allow is no objection (Gemini's own policy still decides whether to ask). BeforeTool reads no
//   `additionalContext`, so guidance with a deny goes after the reason.
// - `ask` forces Gemini's confirmation dialog since v0.36.0 (scheduler.ts: a hook ask overrides the policy). For an
//   older or unknown version Tempa turns ask into a deny with instructions (`ask-as-deny`). What headless Gemini
//   (`gemini -p`) does with a forced ask is for TEMPA-158 to check.
// - Failure (hookRunner.ts): exit 2, or any non-zero exit, with text on stdout or stderr is a deny with that text,
//   so Tempa's own errors block. A timeout, a hook that cannot start, exit 1 and an empty answer let the tool run.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../context.js";
import type { Decision } from "../generated/index.js";
import { GATES } from "../hook/deadline.js";
import type { HookDialect, NativeAskCall } from "../hook/handler.js";
import { geminiVersion, handleHook, refreshGeminiVersion } from "../hook/handler.js";
import { answerOnce } from "../hook/state.js";
import { GEMINI_LAYOUT } from "../hook/summary.js";
import { geminiRenderer } from "../render/gemini.js";
import type { HookOutput } from "./adapter.js";
import type { HookEventName, HookPayload, PermissionDecision } from "./claude-code.js";
import { PayloadError, decisionReason, sessionStart } from "./claude-code.js";
import { askAsDeny, headlessSession } from "./degrade.js";
import { GEMINI_USER_POLICY, geminiPolicyAsks } from "./gemini-rules.js";
import { GEMINI_CLI } from "./matrices.js";
import { GEMINI_CLI_TOOLS } from "./tools.js";

type Raw = Record<string, unknown>;

const str = (value: unknown): string | undefined => (typeof value === "string" ? value : undefined);

/** Gemini's events and what Tempa handles them as; the others (BeforeModel, Notification, ...) are ignored. */
export const GEMINI_EVENTS: Record<string, HookEventName> = {
  SessionStart: "SessionStart",
  BeforeAgent: "UserPromptSubmit",
  BeforeTool: "PreToolUse",
  AfterTool: "PostToolUse",
  AfterAgent: "Stop",
  SessionEnd: "SessionEnd",
};

/** Gemini's payload in Claude Code's shape. Throws on input that is not a hook payload (the hook fails closed). */
export function parseGeminiPayload(text: string): HookPayload {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new PayloadError("hook input is not JSON");
  }
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new PayloadError("hook input is not a JSON object");
  const raw = value as Raw;
  const event = str(raw.hook_event_name);
  if (!event) throw new PayloadError("hook input has no hook_event_name");
  const sessionId = str(raw.session_id);
  if (!sessionId) throw new PayloadError("hook input has no session_id");
  const cwd = str(raw.cwd);
  if (cwd === undefined) throw new PayloadError("hook input has no cwd");
  const input = raw.tool_input;
  if (input !== undefined && (!input || typeof input !== "object" || Array.isArray(input)))
    throw new PayloadError("tool_input is not a JSON object");
  const { transcript_path: transcript, ...rest } = raw;
  return {
    ...(rest as Omit<HookPayload, "transcript_path">),
    // An event Tempa does not handle keeps a name no harness uses, so it is never taken for one it does.
    hook_event_name: Object.hasOwn(GEMINI_EVENTS, event)
      ? (GEMINI_EVENTS[event] as string)
      : `Gemini:${event}`,
    session_id: sessionId,
    cwd,
    ...(typeof transcript === "string" ? { transcript_path: transcript } : {}),
  };
}

// --- output ------------------------------------------------------------------------------------------------

/** Guidance cannot go next to a BeforeTool deny (Gemini reads no context there), so it follows the reason. */
function withGuidance(reason: string, guidance: string | null | undefined): string {
  return guidance ? `${reason}\n\n${guidance}` : reason;
}

/** The first Gemini CLI whose BeforeTool hooks can answer `ask` (PR #21146, `scheduler/hook-utils.ts` at v0.36.0). */
export const GEMINI_HOOK_ASK_SINCE = "0.36.0";

/**
 * Whether this Gemini CLI asks the developer when a hook answers `ask`: from v0.36.0 on. An unknown version (no
 * `gemini --version` yet) or one that cannot be read counts as older, so the ask stays a deny with instructions.
 */
export function geminiHookCanAsk(version: string): boolean {
  const parse = (v: string) => /^(\d+)\.(\d+)\.(\d+)/.exec(v)?.slice(1).map(Number);
  const have = parse(version);
  const need = parse(GEMINI_HOOK_ASK_SINCE) as number[];
  if (!have) return false;
  for (let i = 0; i < 3; i++) {
    const d = (have[i] as number) - (need[i] as number);
    if (d) return d > 0;
  }
  return true;
}

/**
 * A BeforeTool answer. deny: the reason (never empty) is the tool error the model sees. allow: no objection, with
 * the guidance as `additionalContext`, which Gemini's BeforeTool does not read today (it may; the model gets
 * guidance after the call through AfterTool). ask: Gemini's own confirmation, which shows the `systemMessage` and
 * also holds where its policy would allow (or yolo); where the Gemini CLI cannot ask (`asks` false), a deny that
 * says how to go on (`ask-as-deny`), also for the offline rules and the account policy.
 */
export function geminiPreToolUse(
  decision: PermissionDecision | undefined,
  reason?: string,
  additionalContext?: string | null,
  asks = true,
): HookOutput {
  if (decision === "ask" && asks) {
    const why = withGuidance(reason?.trim() || "Tempa: a policy asks you to confirm this", additionalContext);
    return { decision: "ask", reason: why, systemMessage: why };
  }
  if (decision === "deny" || decision === "ask") {
    const asked =
      decision === "ask" ? askAsDeny({ decision, reason: reason ?? null }, GEMINI_CLI.name) : undefined;
    const denied = (asked ? asked.reason : reason?.trim()) || "Tempa: blocked by policy";
    return { decision: "deny", reason: withGuidance(denied, additionalContext) };
  }
  const context = additionalContext
    ? { hookSpecificOutput: { hookEventName: "BeforeTool", additionalContext } }
    : {};
  if (decision === "allow") return { decision: "allow", ...context };
  return additionalContext ? context : undefined;
}

/** AfterTool: a deny replaces the tool's output with the reason; guidance is added to it as context. */
function afterTool(d: Decision): HookOutput {
  const context = d.guidance
    ? { hookSpecificOutput: { hookEventName: "AfterTool", additionalContext: d.guidance } }
    : {};
  if (d.decision === "deny")
    return { decision: "deny", reason: decisionReason(d, "a policy flagged this result"), ...context };
  return d.guidance ? context : undefined;
}

/**
 * A Tempa decision as Gemini output. `asks`: whether this Gemini CLI asks on a hook `ask` (v0.36.0 and newer, the
 * default, which the capability matrix describes); otherwise ask becomes a deny with instructions (`ask-as-deny`).
 */
export function geminiRespond(decision: Decision, on: "tool.pre" | "tool.post", asks = true): HookOutput {
  const d = asks ? decision : askAsDeny(decision, GEMINI_CLI.name);
  if (on === "tool.post") return afterTool(d);
  switch (d.decision) {
    case "deny":
      return geminiPreToolUse("deny", decisionReason(d, "blocked by policy"), d.guidance);
    case "ask":
      return geminiPreToolUse("ask", decisionReason(d, "a policy asks you to confirm this"), d.guidance);
    case "allow":
    case "guidance":
      return geminiPreToolUse("allow", undefined, d.guidance);
    case "defer":
      // Gemini's own policy decides.
      return undefined;
  }
}

/**
 * Gemini's Policy Engine asks the developer itself when a rendered `ask_user` rule covers the whole shell command and
 * the user policy file was rendered from this profile (TEMPA-153). Gemini checks the hook before its policies, so
 * the hook gives no decision and the policy asks. Gemini reads policies when it starts: a file rendered by this
 * session's own start only counts from the next session (unverified, TEMPA-158), which this cannot tell apart.
 */
export function geminiAsksItself({ ctx, tool, profile }: NativeAskCall): boolean {
  const command = tool.input?.command;
  if (tool.kind !== "shell" || typeof command !== "string" || !profile) return false;
  let text: string | undefined;
  try {
    text = readFileSync(join(ctx.home, GEMINI_USER_POLICY), "utf8");
  } catch {
    return false;
  }
  return geminiPolicyAsks(profile, command, text);
}

/** The decide budget: a hook that times out lets the tool run, so answer well inside the extension's timeout. */
export const GEMINI_DECIDE_TIMEOUT_MS = 2000;

export function geminiLoginHint(message: string): string {
  return message.replace(
    /Run 'tempa login'( again)?\./,
    "Run 'tempa login'$1 in a terminal (without tempa on your PATH: " +
      "node ~/.gemini/extensions/tempa/bin/tempa-launch.mjs login).",
  );
}

/**
 * Whether this Gemini session runs without anyone to answer a question, as Gemini itself decides it
 * (`utils/headless.ts`: `CI` or `GITHUB_ACTIONS` set to `true`, no TTY, or `-p`). The hook payload says nothing about
 * it, so Tempa reads what reaches the hook: the CI variables, which Gemini passes through its environment
 * sanitisation, and whether the process has a controlling terminal (none in CI and other headless runs). A
 * `gemini -p` started from a terminal looks interactive to this check (TEMPA-158).
 */
export function geminiHeadless(ctx: Pick<Context, "env" | "hasTerminal">): boolean {
  return headlessSession(ctx);
}

/**
 * Gemini's hook dialect for the Gemini CLI version Tempa knows (`gemini --version`, once a day): it asks from
 * v0.36.0 on, and denies with instructions before that, while the version is unknown, and in a headless session
 * (where a forced ask may wait for an answer no one gives).
 */
export function geminiDialect(version: string, headless = false): HookDialect {
  const asks = geminiHookCanAsk(version) && !headless;
  return {
    // A Gemini CLI that cannot ask from its hooks may still ask through a rendered Policy Engine rule (TEMPA-153);
    // headless, its policy turns ask_user into a deny without Tempa's instructions, so Tempa denies itself.
    ...(asks || headless ? {} : { asksItself: geminiAsksItself }),
    harness: "gemini-cli",
    tools: GEMINI_CLI_TOOLS,
    // The payload carries no version: `gemini --version`, once a day.
    version: geminiVersion,
    refreshVersion: refreshGeminiVersion,
    decideTimeoutMs: GEMINI_DECIDE_TIMEOUT_MS,
    preToolUse: (decision, reason, additionalContext) =>
      geminiPreToolUse(decision, reason, additionalContext, asks),
    respond: (decision, on) => geminiRespond(decision, on, asks),
    // SessionStart takes Claude Code's format: hookSpecificOutput.additionalContext and a systemMessage.
    sessionStart,
    // A BeforeAgent deny blocks the turn and discards the prompt.
    blockPrompt: (reason) => ({ decision: "deny", reason }),
    loginHint: geminiLoginHint,
    notLoggedIn: "not logged in: 'tempa login' in a terminal fixes it",
    renderer: geminiRenderer,
    layout: GEMINI_LAYOUT,
  };
}

/**
 * What identifies one hook event whichever Tempa hook carries it: Gemini builds one input per event and hands it to
 * every hook (extension, user, system), so its `timestamp` with the session, event and tool is the key. Undefined
 * without a timestamp: two runs of one event cannot then be told from a call made twice.
 */
export function geminiEventKey(payload: HookPayload): string | undefined {
  const at = str((payload as unknown as Raw).timestamp);
  if (!at) return undefined;
  const call = JSON.stringify([payload.tool_name ?? "", payload.tool_input ?? null, payload.prompt ?? null]);
  const digest = createHash("sha256").update(call).digest("hex").slice(0, 16);
  return JSON.stringify(["gemini-cli", payload.session_id, payload.hook_event_name, at, digest]);
}

/**
 * One Gemini hook event end to end, answered once: Gemini runs every source's hooks for an event (the extension's,
 * and the system settings' of a lock-down pack, TEMPA-157), in parallel. The first to claim the event decides. On a
 * tool call or a prompt the others wait for its answer and give the same one (#593); elsewhere they give no output.
 */
export function handleGeminiHook(ctx: Context, payload: HookPayload): Promise<HookOutput> {
  const once = { key: geminiEventKey(payload), gate: GATES.has(payload.hook_event_name), lost: undefined };
  return answerOnce(ctx, once, () =>
    handleHook(ctx, payload, geminiDialect(geminiVersion(ctx), geminiHeadless(ctx))),
  );
}
