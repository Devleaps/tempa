// Degrade rule `telemetry-from-hook` (TEMPA-182): a harness that exports no telemetry Tempa can read (Antigravity:
// no OTLP, antigravity-cli#366) gets its sessions, turns, model calls and tool calls from Tempa's own hook, as
// Tempa events in the spool. The views map them onto the same model as the harnesses' own events
// (deploy/clickhouse/views.sql: `hook.prompt` is a prompt, `hook.model_call` an API request, `hook.tool_result` a
// tool result). Counts, names and flags only: never the prompt, a tool's arguments or output, an error text or a
// path. Tokens and cost stay empty: the hooks carry none.
import { resolve } from "node:path";

import type { Context } from "../context.js";
import type { AntigravityPayload } from "../harness/antigravity.js";
import { ANTIGRAVITY_TOOLS, normaliseTool } from "../harness/tools.js";
import { rememberSessionRepo, sessionRepos } from "../hook/state.js";
import { repoContext } from "../sync.js";
import type { AttributeValue } from "./events.js";
import { emit } from "./events.js";

export interface HookTelemetryEvent {
  event: string;
  attributes: Record<string, AttributeValue>;
}

/** A value Antigravity names a state with (`model_stop`); anything else is reported as `other`. */
const code = (value: string | undefined) =>
  value && /^[A-Za-z0-9_.-]{1,64}$/.test(value) ? value : value ? "other" : undefined;

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function toolAttributes(payload: AntigravityPayload): Record<string, AttributeValue> {
  const name = payload.tool_name ?? "";
  // The input only decides the kind (`call_mcp_tool` is an MCP call); it is never reported.
  return {
    tool_name: name,
    tool_kind: normaliseTool(ANTIGRAVITY_TOOLS, name, payload.tool_input ?? {}).kind,
  };
}

/**
 * The Tempa events one Antigravity hook event stands for, with what Tempa answered (`answer`, the hook output).
 * Pure: the caller spools them.
 */
export function antigravityTelemetry(
  payload: AntigravityPayload,
  answer: unknown,
  harnessVersion: string,
): HookTelemetryEvent[] {
  const harness = "antigravity";
  const model: Record<string, AttributeValue> = payload.antigravity_model
    ? { model: payload.antigravity_model }
    : {};
  const out = isObject(answer) ? answer : {};
  switch (payload.antigravity_event) {
    case "SessionStart":
      return [
        { event: "hook.session_start", attributes: { harness, harness_version: harnessVersion, ...model } },
      ];
    case "PreInvocation": {
      const call: HookTelemetryEvent = {
        event: "hook.model_call",
        attributes: { harness, invocation: payload.antigravity_index ?? 0, ...model },
      };
      if ((payload.antigravity_index ?? 0) > 0) return [call];
      // The first model call of a turn is the developer's prompt; a prompt Tempa stopped never reaches the model.
      const blocked = out.terminationBehavior === "terminate";
      const prompt = { event: "hook.prompt", attributes: { harness, blocked, ...model } };
      return blocked ? [prompt] : [prompt, call];
    }
    case "PreToolUse":
      return [
        {
          event: "hook.tool_call",
          attributes: {
            harness,
            ...toolAttributes(payload),
            answer: typeof out.decision === "string" ? out.decision : "none",
          },
        },
      ];
    case "PostToolUse":
      return [
        {
          event: "hook.tool_result",
          attributes: { harness, ...toolAttributes(payload), error: payload.tool_response !== undefined },
        },
      ];
    case "Stop": {
      const reason = code(payload.reason);
      return [
        {
          event: "hook.turn_end",
          attributes: {
            harness,
            error: payload.antigravity_error === true,
            ...(reason ? { termination_reason: reason } : {}),
            ...model,
          },
        },
      ];
    }
    default:
      return [];
  }
}

/** The repo of the payload's directory from the session's cache; git only on a miss. */
function repoOf(ctx: Context, payload: AntigravityPayload): string | null {
  const known = sessionRepos(ctx, payload.session_id)[resolve(payload.cwd)];
  if (known) return known.repo;
  const repo = repoContext(payload.cwd);
  rememberSessionRepo(ctx, payload.session_id, repo);
  return repo.repo;
}

/** Spool what one Antigravity hook event stands for. Never throws: telemetry must not break a hook. */
export function reportAntigravityTelemetry(
  ctx: Context,
  payload: AntigravityPayload,
  answer: unknown,
  harnessVersion: string,
): void {
  try {
    const events = antigravityTelemetry(payload, answer, harnessVersion);
    if (!events.length) return;
    const repo = repoOf(ctx, payload);
    for (const e of events) emit(ctx, e.event, e.attributes, { sessionId: payload.session_id, repo });
  } catch {
    // best effort
  }
}
