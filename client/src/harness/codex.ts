// OpenAI Codex hook payloads in, Codex's hook output back (TEMPA-142). Shapes from Codex's hooks docs
// (learn.chatgpt.com/docs/hooks) and its source (github.com/openai/codex, codex-rs/hooks: the generated
// `*.command.input.schema.json` and `*.command.output.schema.json`, and engine/output_parser.rs; read 2026-11-02).
//
// Codex sends Claude Code's payload shape (`hook_event_name`, `session_id`, `cwd`, `tool_name`, `tool_input`,
// `tool_response`, plus `turn_id`, `model`, `permission_mode`), so the shared handler takes it as is, with Codex's
// tool table. The output differs:
// - PreToolUse knows only deny (`permissionDecision: "deny"` with a non-empty reason). `allow` is accepted only
//   with `updatedInput`, and `ask` not at all: either marks the hook run failed and the tool runs. So Tempa's allow
//   is no decision (guidance goes in `additionalContext`), and ask becomes a deny that says how to go on.
// - Every output object is `additionalProperties: false`: one unknown key makes the whole answer invalid, and an
//   invalid answer lets the tool run.
// - Exit 2 with a reason on stderr blocks; any other exit code, a crash or a timeout lets the tool run.
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";

import type { Context } from "../context.js";
import type { Decision } from "../generated/index.js";
import { GATES } from "../hook/deadline.js";
import type { HookDialect, NativeAskCall } from "../hook/handler.js";
import { codexVersion, handleHook, refreshCodexVersion } from "../hook/handler.js";
import { answerOnce } from "../hook/state.js";
import { CODEX_LAYOUT } from "../hook/summary.js";
import { CODEX_RULES_FILE, codexRenderer } from "../render/codex.js";
import { coveringRule, prefixRules } from "./codex-rules.js";
import type { HookOutput } from "./adapter.js";
import type { HookPayload, PermissionDecision } from "./claude-code.js";
import { PayloadError, decisionReason, postToolUse, sessionStart } from "./claude-code.js";
import { askAsDeny, degradeDecision } from "./degrade.js";
import { CODEX } from "./matrices.js";
import { CODEX_TOOLS } from "./tools.js";

type Raw = Record<string, unknown>;

const str = (value: unknown): string | undefined => (typeof value === "string" ? value : undefined);

/** Codex's payload in Claude Code's shape. Throws on input that is not a hook payload (the hook fails closed). */
export function parseCodexPayload(text: string): HookPayload {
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
  // `transcript_path` is null when Codex keeps no transcript; Tempa only reads a string.
  const { transcript_path: transcript, ...rest } = raw;
  return {
    ...(rest as Omit<HookPayload, "transcript_path">),
    hook_event_name: event,
    session_id: sessionId,
    cwd,
    ...(typeof transcript === "string" ? { transcript_path: transcript } : {}),
  };
}

// --- output ------------------------------------------------------------------------------------------------

/**
 * A PreToolUse answer Codex accepts. deny: the decision with its reason (required, non-empty). Everything else is
 * no decision: Codex's own approval policy decides, and only guidance reaches the model. ask arrives here already
 * turned into a deny, except from the offline rules and the account policy, which this turns too.
 */
export function codexPreToolUse(
  decision: PermissionDecision | undefined,
  reason?: string,
  additionalContext?: string | null,
): HookOutput {
  const context = additionalContext ? { additionalContext } : {};
  if (decision === "deny" || decision === "ask") {
    const denied =
      decision === "ask"
        ? askAsDeny({ decision, reason: reason ?? null }, CODEX.name).reason
        : reason?.trim() || "Tempa: blocked by policy";
    return {
      hookSpecificOutput: {
        hookEventName: "PreToolUse",
        permissionDecision: "deny",
        permissionDecisionReason: denied,
        ...context,
      },
    };
  }
  if (!additionalContext) return undefined;
  return { hookSpecificOutput: { hookEventName: "PreToolUse", ...context } };
}

/** A Tempa decision as Codex output, after Codex's degrade rules (ask becomes a deny with instructions). */
export function codexRespond(decision: Decision, on: "tool.pre" | "tool.post"): HookOutput {
  const d = degradeDecision(decision, CODEX);
  // PostToolUse takes Claude Code's format: `decision: "block"` with a reason, guidance as additionalContext.
  if (on === "tool.post") return postToolUse(d);
  if (d.decision === "deny")
    return codexPreToolUse("deny", decisionReason(d, "blocked by policy"), d.guidance);
  return codexPreToolUse(undefined, undefined, d.guidance);
}

/** The decide budget: a hook that times out lets the tool run, so answer well inside the plugin's timeout. */
export const CODEX_DECIDE_TIMEOUT_MS = 2000;

export function codexLoginHint(message: string): string {
  return message.replace(/Run 'tempa login'( again)?\./, "Run 'tempa login'$1 in a terminal.");
}

/** Codex's home: `CODEX_HOME`, else `~/.codex`. */
export const codexHome = (ctx: Context) => ctx.env.CODEX_HOME || join(ctx.home, ".codex");

/**
 * Whether Codex trusts the project, so it loads the repo's `.codex/rules`: a `[projects."<path>"]` table with
 * `trust_level = "trusted"` in `~/.codex/config.toml` (the form Codex writes when the developer trusts a folder),
 * for the repo's root or the nearest folder above it that has one. Codex CLI 0.157.1 loads the rules of a repo
 * inside a trusted folder, and writes the repo's own entry on its first session there (TEMPA-149). Anything else
 * counts as not trusted.
 */
export function codexTrustsProject(ctx: Context, root: string): boolean {
  let text: string;
  try {
    text = readFileSync(join(codexHome(ctx), "config.toml"), "utf8");
  } catch {
    return false;
  }
  const lines = text.split("\n").map((l) => l.trim());
  for (let path = root; ; path = dirname(path)) {
    const trusted = projectTrust(lines, path);
    if (trusted !== undefined) return trusted;
    if (dirname(path) === path) return false;
  }
}

/** Whether `[projects."<path>"]` says trusted; undefined when config.toml has no such table. */
function projectTrust(lines: string[], path: string): boolean | undefined {
  const start = lines.findIndex((l) => l === `[projects.${JSON.stringify(path)}]`);
  if (start === -1) return undefined;
  for (const line of lines.slice(start + 1)) {
    if (line.startsWith("[")) return false;
    if (/^trust_level\s*=\s*["']trusted["']/.test(line)) return true;
  }
  return false;
}

/**
 * Codex asks the developer itself when a rendered `prompt` rule covers the whole shell command, Codex is in its
 * default permission mode (other modes may not prompt), the rules file is in the repo and Codex trusts the
 * project (it loads `.codex/rules` only then). Otherwise Tempa's deny with instructions stays.
 */
export function codexAsksItself({ ctx, payload, tool, profile, repo }: NativeAskCall): boolean {
  const command = tool.input?.command;
  if (tool.kind !== "shell" || typeof command !== "string" || !profile || !repo.git) return false;
  if (payload.permission_mode !== "default") return false;
  if (!coveringRule(prefixRules(profile.permissions).rules, command, "prompt")) return false;
  if (!existsSync(join(repo.git.root, CODEX_RULES_FILE))) return false;
  return codexTrustsProject(ctx, repo.git.root);
}

export const CODEX_HOOK: HookDialect = {
  harness: "codex",
  tools: CODEX_TOOLS,
  // Codex does not tell its hooks its version (the payload has the model, not the CLI): `codex --version`.
  version: codexVersion,
  refreshVersion: refreshCodexVersion,
  decideTimeoutMs: CODEX_DECIDE_TIMEOUT_MS,
  preToolUse: codexPreToolUse,
  respond: codexRespond,
  // SessionStart takes Claude Code's format: hookSpecificOutput.additionalContext and a systemMessage.
  sessionStart,
  // No `suppressOriginalPrompt`: Codex rejects keys it does not know, and the prompt would then go through.
  blockPrompt: (reason) => ({ decision: "block", reason }),
  loginHint: codexLoginHint,
  notLoggedIn: "not logged in: 'tempa login' in a terminal fixes it",
  renderer: codexRenderer,
  layout: CODEX_LAYOUT,
  asksItself: codexAsksItself,
};

/** The events that are one call or one prompt: two of them may share a turn but never an id of their own. */
const PER_CALL: Record<string, "tool_use_id" | "turn_id"> = {
  PreToolUse: "tool_use_id",
  PostToolUse: "tool_use_id",
  UserPromptSubmit: "turn_id",
};

/**
 * What identifies one hook event whichever of Codex's hooks carries it (TEMPA-145): the tool call id for tool events,
 * the turn id for prompts, the turn, source or reason for stops, session start and end; with a digest of the tool
 * call or prompt (#593). Undefined for a tool call without its id or a prompt without its turn: two calls of one turn
 * could not then be told apart, so each run answers on its own.
 */
export function codexEventKey(payload: HookPayload): string | undefined {
  const raw = payload as unknown as Raw;
  const own = PER_CALL[payload.hook_event_name];
  const id = own ? str(raw[own]) : (str(raw.turn_id) ?? payload.source ?? payload.reason ?? "");
  if (id === undefined) return undefined;
  const call = JSON.stringify([payload.tool_name ?? "", payload.tool_input ?? null, payload.prompt ?? null]);
  const digest = createHash("sha256").update(call).digest("hex").slice(0, 16);
  return JSON.stringify(["codex", payload.session_id, payload.hook_event_name, id, digest]);
}

/**
 * One Codex hook event end to end, answered once: in the CLI the plugin's hooks and the user-level hooks
 * (~/.codex/hooks.json) both run, in parallel. The first to claim the event decides. On a tool call or a prompt the
 * others wait for its answer and give the same one (#593); elsewhere they give no output, which changes nothing.
 */
export function handleCodexHook(ctx: Context, payload: HookPayload): Promise<HookOutput> {
  const once = { key: codexEventKey(payload), gate: GATES.has(payload.hook_event_name), lost: undefined };
  return answerOnce(ctx, once, () => handleHook(ctx, payload, CODEX_HOOK));
}
