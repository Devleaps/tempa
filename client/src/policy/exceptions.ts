// Policy exceptions (the profile's `policies.exceptions`): a deny or ask on one plain shell command becomes allow
// when every policy that decided it is one the exception waives. The same rule as the server
// (api/tempa_api/policy_exceptions.py); both run the table in schema/examples/policy-exceptions.json. Pure.
import type { Decision, PolicyException } from "../generated/index.js";
import { commandLine } from "../harness/tools.js";

/** The command line of a shell call: `command` as the adapter normalised it, else Codex's `cmd`. */
export const shellCommandOf = (input: Record<string, unknown>): string | undefined =>
  commandLine(input.command) ?? commandLine(input.cmd);

export const EXCEPTION_POLICY_ID = "tempa/exception";

/** Characters that make a command more than one plain command: never waived (tempa_config.model). */
const SHELL_METACHARACTERS = new Set(";&|<>$`()\\\n\r'\"{}*?[]!#~");

/** Whitespace as Python's `str.split()` sees it. */
const words = (text: string): string[] => text.split(/\s+/).filter(Boolean);

/** Whether `command` is the exception's command: the same words, or for `<prefix>:*` the prefix and anything after. */
export function commandMatches(rule: string, command: string): boolean {
  for (const c of command) if (SHELL_METACHARACTERS.has(c)) return false;
  const have = words(command);
  if (!have.length) return false;
  if (rule.endsWith(":*")) {
    const prefix = words(rule.slice(0, -2));
    return prefix.length > 0 && prefix.every((w, i) => have[i] === w);
  }
  const want = words(rule);
  return want.length === have.length && want.every((w, i) => have[i] === w);
}

/** The decision after the profile's exceptions: allow with `tempa/exception` and the waived ids, or as it was. */
export function waive(
  decision: Decision,
  exceptions: PolicyException[] | null | undefined,
  command: string | undefined,
): Decision {
  if (command === undefined || (decision.decision !== "deny" && decision.decision !== "ask")) return decision;
  const decided = new Set(decision.policy_ids);
  if (!decided.size || (decided.size === 1 && decided.has(EXCEPTION_POLICY_ID))) return decision;
  const exception = (exceptions ?? []).find(
    (e) =>
      e.tool === "Bash" &&
      [...decided].every((id) => e.waives.includes(id)) &&
      commandMatches(e.command, command),
  );
  if (!exception) return decision;
  return {
    decision: "allow",
    reason: `Tempa: an exception allows this command (${exception.command}), waiving ${decision.policy_ids.join(", ")}.`,
    guidance: decision.guidance ?? null,
    policy_ids: [EXCEPTION_POLICY_ID, ...decision.policy_ids],
    bundle_version: decision.bundle_version,
  };
}
