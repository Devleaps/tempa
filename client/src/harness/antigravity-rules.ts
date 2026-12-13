// Antigravity permission rules from the profile's permission rules (TEMPA-179). The CLI reads `permissions.allow`,
// `.ask` and `.deny` lists of `action(target)` strings from `~/.gemini/antigravity-cli/settings.json` (permissions
// and settings docs, read 2026-11-05; the TEMPA-176 spike): `command(<words>)` matches a shell command word by word
// from its start, and deny beats ask beats allow. They are a second line next to the hook: a deny still holds when
// the hook fails open. Claude Code's `ask` shell rules become `command(...)` in `ask`, its `deny` prefix rules
// `command(...)` in `deny`, from the same prefix parsing as Codex's execpolicy rules. Pure.
import type { Profile } from "../generated/index.js";
import type { JsonSettingsMerge } from "../render/plan.js";
import type { PrefixRule } from "./codex-rules.js";
import { prefixRules } from "./codex-rules.js";

/** The Antigravity CLI's user settings, relative to the home directory (the App's rule storage is not documented). */
export const ANTIGRAVITY_CLI_SETTINGS = ".gemini/antigravity-cli/settings.json";

/**
 * Every tool of Tempa's MCP server, as Antigravity names the plugin's `tempa` server (`<plugin>_<server>`). MCP
 * tools ask by default; the profile already decides which endpoints and tools the proxy offers, and the hook still
 * checks each call against the profile's MCP allowlist, so Tempa's server does not ask again (TEMPA-181). Only
 * this exact server: a name mapping never reaches another server's tools.
 */
export const TEMPA_MCP_ALLOW = "mcp(tempa_tempa/*)";

/** A prefix rule as an Antigravity permission entry. */
export const commandEntry = (rule: PrefixRule): string => `command(${rule.pattern.join(" ")})`;

export interface AntigravitySettings {
  /** Tempa's entries in the CLI settings, a JSON list merge: the developer's own entries stay. */
  settings: JsonSettingsMerge;
  /** What the settings cannot express, as a render plan's skipped assets. */
  skipped: { asset: string; reason: string }[];
}

/**
 * The profile's shell ask and deny rules as `permissions.ask` and `permissions.deny` in the CLI settings, and Tempa's
 * MCP server in `permissions.allow`. The profile's allow rules are not rendered: the settings are user level, so an
 * allow would skip Antigravity's own confirmation in every repo on the machine; the hook applies them. The file
 * holds the rules of the repo that rendered last.
 */
export function antigravitySettings(profile: Pick<Profile, "permissions">): AntigravitySettings {
  const { rules, skipped: left } = prefixRules(profile.permissions);
  const skipped = left.map((s) => ({ asset: "permissions", reason: `${s.rule}: ${s.reason}` }));
  if (profile.permissions?.allow.length)
    skipped.push({
      asset: "permissions",
      reason: "allow rules are left to Antigravity's own permissions; Tempa's hook applies the policies",
    });
  const entries = (decision: PrefixRule["decision"]) =>
    rules.filter((r) => r.decision === decision).map(commandEntry);
  return {
    settings: {
      format: "json",
      path: ANTIGRAVITY_CLI_SETTINGS,
      target: "user",
      what: "permission rules",
      lists: [
        { key: ["permissions", "allow"], entries: [TEMPA_MCP_ALLOW] },
        { key: ["permissions", "ask"], entries: entries("prompt") },
        { key: ["permissions", "deny"], entries: entries("forbidden") },
      ],
    },
    skipped,
  };
}
