// Codex's execpolicy rules from the profile's permission rules (TEMPA-143). Codex reads `prefix_rule(...)` entries
// from `*.rules` files in `.codex/rules/` (rules docs, learn.chatgpt.com/docs/agent-configuration/rules, read
// 2026-11-02): `prompt` asks the developer before a matching command, `forbidden` blocks it, and the most
// restrictive matching rule wins. Claude Code's `ask` shell rules become `prompt`, its `deny` prefix rules
// `forbidden`. Pure.
import type { Profile } from "../generated/index.js";

export type RuleDecision = "prompt" | "forbidden";

export interface PrefixRule {
  /** The command's leading words. */
  pattern: string[];
  decision: RuleDecision;
  /** The permission rule it comes from, in Claude Code's syntax. */
  source: string;
}

export interface PrefixRules {
  rules: PrefixRule[];
  /** Permission rules Codex's prefix rules cannot express, with the reason. */
  skipped: { rule: string; reason: string }[];
}

/** Words a rules file can hold without quoting questions: no spaces, quotes, globs or shell operators. */
const WORD = /^[\w@%+=:,./-]+$/;

/**
 * `Bash(<prefix>:*)` and `Bash(<prefix> *)` are prefixes; `Bash(<command>)` is an exact command, which a prefix
 * rule can only widen. Undefined with the reason for anything else.
 */
function parse(rule: string): { words: string[]; prefix: boolean } | { reason: string } {
  const m = /^Bash\((.*)\)$/.exec(rule.trim());
  if (!m) return { reason: "not a shell rule" };
  let body = (m[1] as string).trim();
  let prefix = false;
  if (body.endsWith(":*")) {
    body = body.slice(0, -2).trim();
    prefix = true;
  } else if (body.endsWith(" *")) {
    body = body.slice(0, -2).trim();
    prefix = true;
  }
  const words = body.split(/\s+/).filter(Boolean);
  if (!words.length) return { reason: "matches every command" };
  if (!words.every((w) => WORD.test(w))) return { reason: "has wildcards, quoting or shell operators" };
  return { words, prefix };
}

/** The profile's permission rules as Codex prefix rules: ask as `prompt`, deny prefixes as `forbidden`. */
export function prefixRules(permissions: Profile["permissions"] | undefined): PrefixRules {
  const out: PrefixRules = { rules: [], skipped: [] };
  const add = (rule: string, decision: RuleDecision) => {
    const parsed = parse(rule);
    if ("reason" in parsed) {
      out.skipped.push({ rule, reason: parsed.reason });
      return;
    }
    // A prefix rule on an exact command matches longer commands too: fine for an ask, too much for a deny.
    if (decision === "forbidden" && !parsed.prefix) {
      out.skipped.push({ rule, reason: "an exact command; a prefix rule would forbid more than it denies" });
      return;
    }
    out.rules.push({ pattern: parsed.words, decision, source: rule });
  };
  for (const rule of permissions?.ask ?? []) add(rule, "prompt");
  for (const rule of permissions?.deny ?? []) add(rule, "forbidden");
  return out;
}

const JUSTIFICATION: Record<RuleDecision, string> = {
  prompt: "Your company's Tempa profile asks before this command",
  forbidden: "Your company's Tempa profile does not allow this command",
};

/** The rules as a Codex `.rules` file (Starlark); `head` is the file's first lines (the Tempa header). */
export function rulesFile(rules: PrefixRule[], head: string): string {
  const entries = rules.map((r) =>
    [
      "prefix_rule(",
      `    pattern = [${r.pattern.map((w) => JSON.stringify(w)).join(", ")}],`,
      `    decision = "${r.decision}",`,
      `    justification = ${JSON.stringify(`${JUSTIFICATION[r.decision]} (${r.source}).`)},`,
      ")",
    ].join("\n"),
  );
  return `${[head, ...entries].join("\n\n")}\n`;
}

/** Shell syntax that makes a command line more than one simple command; Tempa does not guess how Codex splits it. */
const COMPOUND = /[;&|<>`$()\n]/;

/** The rule with the given decision that covers a whole shell command line, if any. */
export function coveringRule(
  rules: PrefixRule[],
  command: string,
  decision: RuleDecision,
): PrefixRule | undefined {
  if (COMPOUND.test(command)) return undefined;
  const words = command.trim().split(/\s+/);
  return rules.find(
    (r) =>
      r.decision === decision &&
      r.pattern.length <= words.length &&
      r.pattern.every((w, i) => words[i] === w),
  );
}
