// The seam every coding harness plugs into (TEMPA-124). An adapter translates the harness's hook payloads to
// Tempa's event model and Tempa's decisions back to the harness's hook response, points at the renderer that
// writes the profile into the harness's files, and publishes what the harness can enforce. See docs/harnesses.md.
import type { Context } from "../context.js";
import type { Decision, Harness, TempaEvent } from "../generated/index.js";
import type { Renderer } from "../render/plan.js";
import type { DegradeRuleId } from "./degrade.js";

export type HarnessId = Harness;

/** What a harness can carry from the profile, in the order the docs and the UI show it. */
export const CAPABILITIES = [
  "standards",
  "skills",
  "commands",
  "subagents",
  "deny",
  "ask",
  "mcp_proxy",
  "telemetry",
  "lock_down",
] as const;

export type Capability = (typeof CAPABILITIES)[number];

/**
 * How a harness supports one capability. `native`: the harness does it itself. `degraded`: Tempa gets close
 * with the named degrade rule (docs/harnesses.md). `none`: not possible, the profile shows it as advisory.
 * `how` names the harness mechanism, for the docs and the coverage view (TEMPA-139).
 */
export type Support =
  | { level: "native"; how: string }
  | { level: "degraded"; rule: DegradeRuleId; how: string }
  | { level: "none"; how: string };

export type CapabilityMatrix = Record<Capability, Support>;

/**
 * What happens to a tool call when the hook errors or times out. `closed`: it is blocked. `open`: it runs.
 * `open-on-timeout`: errors block, a timeout lets it run (so the hook must answer well inside it).
 */
export type FailMode = "closed" | "open" | "open-on-timeout";

/** The static facts about a harness: known for every harness, whether Tempa implements it yet or not. */
export interface HarnessDescriptor {
  id: HarnessId;
  /** Display name, used in messages to the developer. */
  name: string;
  /** `supported`: an adapter is registered. `planned`: known, researched, not implemented yet. */
  support: "supported" | "planned";
  /** The epic that builds (or built) the harness's plugin. */
  epic: string;
  failMode: FailMode;
  capabilities: CapabilityMatrix;
}

/** What Tempa reads from the session to build an event, besides the payload. */
export interface EventContext {
  harnessVersion: string;
  /** Normalised remote of the session's repo. */
  repo: string | null;
  now: number;
  /** Send the prompt text (profile telemetry.log_prompts). */
  capturePrompt?: boolean;
  /** Send the tool response on tool.post (profile telemetry.log_tool_details). */
  captureToolResponse?: boolean;
}

/** One JSON object for the harness on stdout, or undefined for no output (no opinion). */
export type HookOutput = object | undefined;

/** What the hook command line says about the payload, for a harness whose payload does not name its event. */
export interface PayloadHint {
  /** `tempa hook --event <name>`: the harness's own event name (Copilot's camelCase hooks). */
  event?: string;
}

/**
 * The contract an implemented harness fulfils. `P` is the harness's own hook payload. Method syntax on
 * purpose: it lets the registry hold adapters with different payload types as `HarnessAdapter<unknown>`, and
 * the payload only ever goes from an adapter's own `parsePayload` into its own methods.
 */
export interface HarnessAdapter<P = unknown> {
  descriptor: HarnessDescriptor;
  /** Parse stdin. Throws on input that is not a hook payload (the hook then fails closed). */
  parsePayload(text: string, hint?: PayloadHint): P;
  /** The payload's event in Tempa's (Claude Code's) names, for the hook's deadline (#592). */
  hookEvent(payload: P): string;
  /** The payload in Tempa's event model; undefined for harness events Tempa does not handle. */
  toEvent(payload: P, ctx: EventContext): TempaEvent | undefined;
  /**
   * A Tempa decision as the harness's hook response, after the harness's degrade rules (for example ask
   * becomes a deny with instructions where the harness has no ask).
   */
  respond(decision: Decision, on: "tool.pre" | "tool.post"): HookOutput;
  /** Answer one hook event end to end: sync, decide, track work, telemetry. */
  handle(ctx: Context, payload: P): Promise<HookOutput>;
  /** Renders the profile into the harness's files and settings (docs/harnesses.md#rendering). */
  renderer?: Renderer;
  /**
   * The answer when the hook fails, for a harness that ignores a failing hook's exit code (Antigravity, TEMPA-178):
   * printed with exit 0 instead of exit 2 with nothing on stdout.
   */
  fail?(message: string, hint?: PayloadHint): HookOutput;
}
