// Gemini Policy Engine rules from the profile's permission rules (TEMPA-153). Gemini reads `[[rule]]` tables from
// `*.toml` files (policy-engine reference, read 2026-11-04): `commandPrefix` matches `run_shell_command` calls whose
// command starts with the prefix, `decision` is `allow`, `deny` or `ask_user`, and `priority` (0-999) orders rules
// within a tier. Claude Code's `ask` shell rules become `ask_user`, its `deny` prefix rules `deny`, from the same
// prefix parsing as Codex's execpolicy rules. Pure.
import type { Profile } from "../generated/index.js";
import { tomlString } from "../render/codex.js";
import type { PrefixRule } from "./codex-rules.js";
import { coveringRule, prefixRules } from "./codex-rules.js";

/** Where the rules go, relative to the home directory: Gemini's user policies (tier 4). */
export const GEMINI_USER_POLICY = ".gemini/policies/tempa-permissions.toml";

/** Above what a developer's "allow always" saves, below nothing an administrator sets (tier 5). */
export const ASK_PRIORITY = 900;
export const DENY_PRIORITY = 950;

export interface GeminiRules {
  rules: PrefixRule[];
  skipped: { rule: string; reason: string }[];
}

export function geminiRules(permissions: Profile["permissions"] | undefined): GeminiRules {
  return prefixRules(permissions);
}

/** The line that ties a rendered policy file to the profile it came from, so the hook knows whose rules it holds. */
export function policyOrigin(profile: Pick<Profile, "node" | "version">): string {
  return `# Tempa profile: ${profile.node.path} ${profile.version}`;
}

/** The rules as a Gemini policy TOML file; `head` is the file's first lines (the Tempa header and origin). */
export function policyFile(rules: PrefixRule[], head: string): string {
  const entries = rules.map((r) =>
    [
      `# ${r.source}`,
      "[[rule]]",
      `toolName = "run_shell_command"`,
      `commandPrefix = ${tomlString(r.pattern.join(" "))}`,
      `decision = "${r.decision === "prompt" ? "ask_user" : "deny"}"`,
      `priority = ${r.decision === "prompt" ? ASK_PRIORITY : DENY_PRIORITY}`,
    ].join("\n"),
  );
  return `${[head, ...entries].join("\n\n")}\n`;
}

/**
 * Whether a rendered `ask_user` rule covers this whole shell command (compound commands never count), in the
 * policy file rendered from this profile. Then Gemini's Policy Engine asks, and the hook can leave it to it.
 */
export function geminiPolicyAsks(
  profile: Pick<Profile, "node" | "version" | "permissions">,
  command: string,
  policyText: string | undefined,
): boolean {
  if (!policyText?.includes(policyOrigin(profile))) return false;
  return coveringRule(geminiRules(profile.permissions).rules, command, "prompt") !== undefined;
}
