// Degrade rules: how Tempa gets close to a capability a harness lacks. Pure, so every adapter shares them.
// The capability matrices (matrices.ts) name the rule per gap; docs/harnesses.md describes each one.
import type { Context } from "../context.js";
import type { Decision } from "../generated/index.js";
import type { Capability, HarnessDescriptor } from "./adapter.js";

export interface DegradeRule {
  capability: Capability;
  summary: string;
}

export const DEGRADE_RULES = {
  "ask-as-deny": {
    capability: "ask",
    summary:
      "The hook cannot ask for confirmation, so an ask becomes a deny whose reason tells the developer how to go on.",
  },
  "standards-within-size-cap": {
    capability: "standards",
    summary:
      "The instructions file has a size cap: locked standards go first, the rest as a summary plus a pointer to the full text.",
  },
  "commands-as-skills": {
    capability: "commands",
    summary: "The harness has no (or deprecated) custom commands, so commands are rendered as skills.",
  },
  "telemetry-without-cost": {
    capability: "telemetry",
    summary:
      "Tokens and tool decisions are mapped, but the harness reports no cost, so cost KPIs stay empty.",
  },
  "decisions-from-hook": {
    capability: "telemetry",
    summary:
      "The harness emits no permission-decision events, so decisions come only from what Tempa's hook reports.",
  },
  "telemetry-from-hook": {
    capability: "telemetry",
    summary:
      "The harness exports no telemetry, so sessions, turns, tool decisions and the model come only from Tempa's hook; no tokens or cost.",
  },
  "lock-down-advisory": {
    capability: "lock_down",
    summary:
      "Managed settings exist but a developer can bypass them, so Tempa shows locked items as advisory for this harness.",
  },
} as const satisfies Record<string, DegradeRule>;

export type DegradeRuleId = keyof typeof DEGRADE_RULES;

interface Verdict {
  decision: string;
  reason?: string | null;
}

/**
 * `ask` for a harness without ask: a deny whose reason says why and how to go on (tech spec 4.5). Everything
 * else on the verdict (policy ids, guidance, bundle version) stays. Other decisions come back unchanged.
 */
export function askAsDeny<V extends Verdict>(verdict: V, harnessName: string): V {
  if (verdict.decision !== "ask") return verdict;
  const why = (verdict.reason ?? "").trim().replace(/[.\s]+$/, "") || "A policy asks for confirmation";
  return {
    ...verdict,
    decision: "deny",
    reason:
      `${why}. ${harnessName} cannot ask you to confirm this from a hook, so Tempa blocked it instead. ` +
      "To go on: the agent explains what it wants to run and why; if the developer agrees, they run it " +
      "themselves, or a policy owner allows it in Tempa.",
  };
}

/**
 * Whether the session runs without anyone to answer a question, from what reaches a hook (TEMPA-153, TEMPA-179):
 * `CI` or `GITHUB_ACTIONS` set to `true`, or no controlling terminal (none in CI, cron or a pipeline). A harness's
 * print mode (`gemini -p`, `agy -p`) started from a terminal looks interactive to this check; on Windows only the CI
 * variables count.
 */
export function headlessSession(ctx: Pick<Context, "env" | "hasTerminal">): boolean {
  if (ctx.env.CI === "true" || ctx.env.GITHUB_ACTIONS === "true") return true;
  return ctx.hasTerminal?.() === false;
}

/** Apply the decision-level degrade rules of a harness's capability matrix. */
export function degradeDecision(decision: Decision, harness: HarnessDescriptor): Decision {
  if (harness.capabilities.ask.level !== "native") return askAsDeny(decision, harness.name);
  return decision;
}
