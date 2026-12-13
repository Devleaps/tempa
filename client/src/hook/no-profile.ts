// A session without a profile (TEMPA-224): the control plane cannot be reached and nothing is cached for the repo.
// Guardrails do not fail open then: every tool call that is not a read asks, shell is denied on a login that never
// had a profile, and a tenant whose offline default is deny (the config setting `fail_mode: closed`, TEMPA-294) keeps
// denying. That default is remembered per login, apart from the profile cache, so it holds when the profile is
// missing or has expired.
import { join } from "node:path";

import type { Context } from "../context.js";
import { readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import type { Profile, ToolKind } from "../generated/index.js";

export interface RememberedFailMode {
  /** The profile's `offline.default_decision` when it was last synced. */
  default_decision: Profile["offline"]["default_decision"];
  recorded_at: string;
}

type FailModes = Record<string, RememberedFailMode>;

function failModesPath(ctx: Context): string {
  return join(ctx.tempaHome, "fail-modes.json");
}

/** Remember the login's offline default after a verified sync; best effort. */
export function rememberFailMode(ctx: Context, login: string, profile: Profile): void {
  const all = readJsonLenient<FailModes>(failModesPath(ctx)) ?? {};
  const default_decision = profile.offline?.default_decision ?? "ask";
  if (all[login]?.default_decision === default_decision) return;
  all[login] = { default_decision, recorded_at: new Date(ctx.now()).toISOString() };
  try {
    writeJsonAtomic(failModesPath(ctx), all, { mode: 0o600, dirMode: 0o700 });
  } catch {
    // the next sync tries again
  }
}

export function rememberedFailMode(ctx: Context, login: string): RememberedFailMode | undefined {
  return readJsonLenient<FailModes>(failModesPath(ctx))?.[login];
}

export interface NoProfileCall {
  kind: ToolKind;
  /** The repo has a login (tenant and endpoint). */
  loggedIn: boolean;
  /** The login's remembered offline default; undefined when it never had a profile. */
  failMode?: RememberedFailMode;
}

/**
 * The decision for a tool call that is not a read, without a profile. Never allow: a deny where the tenant's
 * offline default is deny, or for shell on a login that never had a profile; else ask, on every call.
 */
export function noProfileDecision(call: NoProfileCall): "ask" | "deny" {
  if (call.failMode?.default_decision === "deny") return "deny";
  if (call.kind === "shell" && call.loggedIn && !call.failMode) return "deny";
  return "ask";
}

export const NO_PROFILE_FIX =
  "Run 'tempa sync' when the control plane is reachable again ('tempa doctor' says what is wrong).";

/** What the developer reads with a no-profile decision: why, and how to fix it. */
export function noProfileMessage(reason: string, decision: "ask" | "deny", call: NoProfileCall): string {
  if (decision === "ask")
    return `${reason}: Tempa asks before every such call until a profile is synced. ${NO_PROFILE_FIX}`;
  const why = call.failMode
    ? "your organisation blocks tool calls while Tempa cannot check them (fail mode closed)"
    : "this login never had a profile, so shell commands are blocked";
  return `${reason}: ${why}. ${NO_PROFILE_FIX}`;
}
