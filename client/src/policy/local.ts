// Local policy evaluation for the hook (TEMPA-123b): a shell call decided on the laptop from the signed profile's
// policy module, the same way POST /v1/decide decides it. Anything that keeps the laptop from giving the server's
// answer is a fallback with a reason, and the hook asks /v1/decide as before. The resident evaluator
// (TEMPA-123c) answers first when it runs; otherwise the hook decides in its own process and starts one.
import { existsSync } from "node:fs";

import type { Context } from "../context.js";
import type { Profile, TempaEvent } from "../generated/index.js";
import { commandLine } from "../harness/tools.js";
import type { DecisionRequest, LocalFallback, LocalResult } from "./engine.js";
import { decideWithModule } from "./engine.js";
import type { BashEvent } from "./evaluate.js";
import { modulePath } from "./modules.js";
import { SUPPORTED_ABI_MAJOR, abiMajor } from "./opa.js";
import { askResident, residentEnabled, startResident } from "./resident.js";

export type { LocalFallback, LocalResult };

/** Which process decided a local call (the `evaluator` attribute of its policy.decision event). */
export type Evaluator = "resident" | "in-process";

export type HookResult = (LocalResult & { ok: true; evaluator: Evaluator }) | (LocalResult & { ok: false });

/** Off with TEMPA_LOCAL_EVALUATION=0 or the profile setting `local_evaluation: false`. */
export function localEvaluationEnabled(ctx: Context, profile: Profile): boolean {
  const env = ctx.env.TEMPA_LOCAL_EVALUATION?.trim().toLowerCase();
  if (env === "0" || env === "false" || env === "off") return false;
  return profile.settings?.local_evaluation?.value !== false;
}

/** The engine's ToolUseEvent for a shell call, as `_tool_use_event` builds it on the server. */
export function bashEvent(event: TempaEvent, profile: Profile): BashEvent {
  const input = event.tool?.input ?? {};
  return {
    session_id: event.session_id,
    source_client: event.harness === "gemini-cli" ? "gemini" : "claude-code",
    tool_name: "Bash",
    command: commandLine(input.command) ?? commandLine(input.cmd) ?? null,
    parameters: {},
    enabled_bundles: profile.policies.bundles.map((b) => b.name),
    // The server takes the event's cwd as the workspace root, and knows no home directory
    workspace_root: event.cwd,
    cwd: event.cwd,
    home: null,
  };
}

/** The decision for a shell tool.pre from the cached profile's module, or why there is none. Never throws. */
export async function localShellDecision(
  ctx: Context,
  profile: Profile,
  event: TempaEvent,
): Promise<HookResult> {
  if (!localEvaluationEnabled(ctx, profile)) return { ok: false, fallback: "disabled" };
  const wasm = profile.policies.wasm;
  if (!wasm) return { ok: false, fallback: "no_module" };
  if (abiMajor(wasm.abi) !== SUPPORTED_ABI_MAJOR) return { ok: false, fallback: "abi", detail: wasm.abi };
  if (!existsSync(modulePath(ctx, wasm.sha256))) return { ok: false, fallback: "not_downloaded" };
  const request: DecisionRequest = {
    wasm,
    event: bashEvent(event, profile),
    default_decision: profile.policies.default_decision,
    bundle_version: profile.version,
  };
  const resident = residentEnabled(ctx);
  if (resident) {
    const answer = await askResident(ctx, request);
    if (answer?.ok) return { ...answer, evaluator: "resident" };
  }
  const result = await decideWithModule(ctx, request);
  // The next hook finds the module and the grammar warm
  if (resident && result.ok) startResident(ctx);
  return result.ok ? { ...result, evaluator: "in-process" } : result;
}
