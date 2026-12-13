// The lock-down pack for Google Antigravity (TEMPA-183). Pure: it only builds file contents; `tempa lockdown
// antigravity` writes them to a folder the administrator chose, never into a developer's `~/.gemini`. From the
// TEMPA-176 spike (Antigravity's hooks, permissions, settings and enterprise docs, read 2026-11-05):
//
// - Antigravity documents no system or managed settings file. Hooks in `~/.gemini/config/hooks.json` run in the CLI,
//   the App and the IDE; permissions live in `~/.gemini/antigravity-cli/settings.json`. Both are the developer's
//   files, so the pack is a merge an MDM runs per user (`install.sh`, `install.ps1`, both through `merge.mjs`), and
//   the lock-down stays advisory (`lock-down-advisory`).
// - Each top-level key of `hooks.json` is a named group with an optional `enabled`. The pack's group,
//   `tempa-lockdown`, calls the deployed tempa for every event the plugin hooks; the adapter claims each event once
//   (TEMPA-178), so Tempa answers once next to the plugin's group, and still answers with the plugin disabled.
// - The hook line has no shell syntax and no quotes: Antigravity runs it through `sh -c`, PowerShell, `cmd.exe` or a
//   plain `exec` (the ACP server splits it on whitespace), depending on the surface.
// - Gemini Enterprise admins allowlist MCP servers in the Google Cloud console as `{id, url}` entries; whether an
//   entry can admit a local stdio server such as Tempa's is not documented (TEMPA-185).
import type { LockdownFile } from "./codex.js";

/** The pack's hook group in `~/.gemini/config/hooks.json`, next to the plugin's `tempa` group. */
export const ANTIGRAVITY_LOCKDOWN_GROUP = "tempa-lockdown";

/** Tempa's MCP server as Antigravity names a plugin's servers (`<plugin>_<server>`, TEMPA-181). */
export const ANTIGRAVITY_MCP_ID = "tempa_tempa";

/** Where the merge writes, relative to the user's home (for the administrator's instructions and the refusal). */
export const ANTIGRAVITY_USER_FILES = {
  hooks: ".gemini/config/hooks.json",
  settings: ".gemini/antigravity-cli/settings.json",
} as const;

/** Every event the plugin hooks (`plugins/overlays/antigravity/hooks.json`): timeout in seconds, matcher. */
export const ANTIGRAVITY_HOOK_EVENTS: [event: string, timeout: number, matcher?: string][] = [
  ["SessionStart", 15],
  ["PreInvocation", 5],
  ["PreToolUse", 10, "*"],
  ["PostToolUse", 5, "*"],
  ["PostInvocation", 5],
  ["Stop", 5],
];

/**
 * `permissions.deny` entries that keep the agent from switching Tempa off: uninstalling or disabling the plugin,
 * editing the hooks or the CLI settings, and starting Antigravity with another config folder or without
 * permissions. Deny beats ask and allow. No parentheses inside an entry: how the target is cut out of
 * `action(target)` is not documented. `command(<prefix>)` matches word by word (recorded, TEMPA-185). A
 * `write_file` target matched only as the exact absolute path on agy 1.5.2 (a `**` glob and `~` did not), so the
 * merge also adds each `write_file` entry below with the user's home in place of the glob; the glob form stays for
 * surfaces that read it.
 */
export const ANTIGRAVITY_LOCKDOWN_DENY = [
  "command(agy plugin uninstall tempa)",
  "command(agy plugin disable tempa)",
  "command(regex:.*GEMINI_HOME\\s*=.*)",
  "command(regex:.*USERPROFILE\\s*=.*)",
  "command(regex:.*--dangerously-skip-permissions.*)",
  "command(regex:.*\\.gemini[\\\\/]config[\\\\/]hooks\\.json.*)",
  "command(regex:.*\\.gemini[\\\\/]antigravity-cli[\\\\/]settings\\.json.*)",
  "write_file(**/.gemini/config/hooks.json)",
  "write_file(**/.gemini/config/plugins/**)",
  "write_file(**/.gemini/antigravity-cli/settings.json)",
];

/** What `toolPermission: always-proceed` (skip every confirmation) is set back to; other values stay. */
export const ANTIGRAVITY_TOOL_PERMISSION = "request-review";

export interface AllowedMcpServer {
  id: string;
  url: string;
}

export interface AntigravityLockdownOptions {
  /** The tempa CLI on every managed macOS and Linux machine, as an absolute path (the same everywhere). */
  tempaPath: string;
  /** The tempa CLI on Windows machines (`tempa.exe`), for `windows/hooks.json` and `install.ps1`; none: POSIX only. */
  tempaPathWindows?: string | undefined;
  /** Remote MCP servers the tenant allows next to Tempa's, for the Gemini Enterprise allowlist. */
  allowMcp: AllowedMcpServer[];
}

/** A path the hook line can carry as it is: no whitespace, quotes or shell syntax, which some surfaces never parse. */
export function plainHookPath(path: string): boolean {
  return !/[\s"'`$&|;<>()*?!%^]/.test(path);
}

/** The pack's group for `hooks.json`: Tempa's hook for every event, with the plugin's matchers and timeouts. */
export function antigravityLockdownHooks(tempaPath: string): Record<string, unknown> {
  const group: Record<string, unknown> = { enabled: true };
  for (const [event, timeout, matcher] of ANTIGRAVITY_HOOK_EVENTS) {
    const handler = {
      type: "command",
      command: `${tempaPath} hook --harness antigravity --event ${event}`,
      timeout,
    };
    group[event] = matcher === undefined ? [handler] : [{ matcher, hooks: [handler] }];
  }
  return { [ANTIGRAVITY_LOCKDOWN_GROUP]: group };
}

/** The CLI settings fragment: entries the merge adds to `permissions.deny`, and the `toolPermission` it restores. */
export function antigravityLockdownSettings(): Record<string, unknown> {
  return {
    permissions: { deny: ANTIGRAVITY_LOCKDOWN_DENY },
    toolPermission: ANTIGRAVITY_TOOL_PERMISSION,
  };
}

/** The entries for Gemini Enterprise's "Allowed server configuration": Tempa's server, then the tenant's. */
export function antigravityEnterpriseMcp(allowed: AllowedMcpServer[]): Record<string, string>[] {
  return [{ id: ANTIGRAVITY_MCP_ID }, ...allowed.map(({ id, url }) => ({ id, url }))];
}

const json = (value: unknown) => `${JSON.stringify(value, null, 2)}\n`;

/**
 * The merge `install.sh` and `install.ps1` run with Node, per user. It reads both files first and changes nothing
 * when either is not a JSON object; it replaces the `tempa-lockdown` group (so a developer's `enabled: false` is
 * undone), adds the missing deny entries, sets `toolPermission: always-proceed` back, and leaves every other key
 * and entry as the developer had it. It writes only what changed, atomically, and as root gives new files and
 * folders to the home's owner.
 */
export const ANTIGRAVITY_MERGE_SCRIPT = `// Tempa's lock-down for Antigravity, generated by \`tempa lockdown antigravity\`
// (docs/install.md#locking-antigravity-down). install.sh and install.ps1 run it for one user:
//   node merge.mjs --pack <this folder> --hooks hooks.json|windows/hooks.json --home <the user's home>
// It merges Tempa's hook group into <home>/.gemini/config/hooks.json and Tempa's deny entries into
// <home>/.gemini/antigravity-cli/settings.json, keeping everything else in both files.
import { chownSync, existsSync, mkdirSync, readFileSync, renameSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

function fail(message) {
  process.stderr.write("tempa lock-down: " + message + "\\n");
  process.exit(1);
}

const options = {};
const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i += 2) {
  if (!argv[i].startsWith("--") || argv[i + 1] === undefined) fail("usage: merge.mjs --pack DIR --hooks FILE --home DIR");
  options[argv[i].slice(2)] = argv[i + 1];
}
if (!options.pack || !options.hooks || !options.home) fail("usage: merge.mjs --pack DIR --hooks FILE --home DIR");
const home = resolve(options.home);
if (!existsSync(home) || !statSync(home).isDirectory()) fail(home + " is not a folder");

const isObject = (v) => typeof v === "object" && v !== null && !Array.isArray(v);

function read(path, missing) {
  if (!existsSync(path)) return missing;
  const text = readFileSync(path, "utf8");
  if (!text.trim()) return missing;
  let value;
  try {
    value = JSON.parse(text);
  } catch {
    fail(path + " is not valid JSON; nothing was changed. Fix it and run this again.");
  }
  if (!isObject(value)) fail(path + " is not a JSON object; nothing was changed.");
  return value;
}

const pack = resolve(options.pack);
const group = read(join(pack, options.hooks), undefined);
const fragment = read(join(pack, "settings.json"), undefined);
if (!group || !fragment) fail("the pack is incomplete: " + options.hooks + " and settings.json are needed");

const hooksPath = join(home, ".gemini", "config", "hooks.json");
const settingsPath = join(home, ".gemini", "antigravity-cli", "settings.json");
const hooks = read(hooksPath, {});
const settings = read(settingsPath, {});
const before = { hooks: JSON.stringify(hooks), settings: JSON.stringify(settings) };

for (const [name, value] of Object.entries(group)) hooks[name] = value;

if (settings.permissions === undefined) settings.permissions = {};
if (!isObject(settings.permissions)) fail(settingsPath + ": permissions is not an object; nothing was changed.");
const deny = settings.permissions.deny ?? [];
if (!Array.isArray(deny)) fail(settingsPath + ": permissions.deny is not a list; nothing was changed.");
for (const entry of fragment.permissions.deny) if (!deny.includes(entry)) deny.push(entry);
// agy 1.5.2 matched a write_file target only as the exact absolute path: "**/" and "~" did not match (TEMPA-185).
// So every write_file(**/<path>) entry is also added for this user's home.
for (const entry of fragment.permissions.deny) {
  const glob = /^write_file\\(\\*\\*\\/(.+)\\)$/.exec(entry);
  if (!glob) continue;
  const mine = "write_file(" + join(home, ...glob[1].split("/")) + ")";
  if (!deny.includes(mine)) deny.push(mine);
}
settings.permissions.deny = deny;
if (settings.toolPermission === "always-proceed") settings.toolPermission = fragment.toolPermission;

// As root (an MDM), new files and folders belong to the user whose home this is.
const owner = process.getuid && process.getuid() === 0 ? statSync(home) : undefined;
const own = (path) => {
  if (owner) chownSync(path, owner.uid, owner.gid);
};
function ensureDir(dir) {
  if (existsSync(dir)) return;
  ensureDir(dirname(dir));
  mkdirSync(dir);
  own(dir);
}

function write(path, value, was) {
  const text = JSON.stringify(value, null, 2) + "\\n";
  if (JSON.stringify(value) === was) {
    process.stdout.write(path + ": already in place\\n");
    return;
  }
  const existed = existsSync(path);
  ensureDir(dirname(path));
  const temp = path + ".tempa-" + process.pid;
  writeFileSync(temp, text, existed ? { mode: statSync(path).mode & 0o777 } : { mode: 0o644 });
  renameSync(temp, path);
  if (!existed) own(path);
  process.stdout.write(path + ": updated\\n");
}

write(hooksPath, hooks, before.hooks);
write(settingsPath, settings, before.settings);
`;

/** What an MDM runs on macOS and Linux, as the user or as root with the user's home as the argument. */
export function antigravityInstallScript(): string {
  return [
    "#!/bin/sh",
    "# Tempa's lock-down for Antigravity, generated by `tempa lockdown antigravity`",
    "# (docs/install.md#locking-antigravity-down). Run it from your MDM for every user on macOS and Linux: as the",
    "# user (sh install.sh), or as root with the user's home (sh install.sh /Users/alice). It merges Tempa's hooks",
    "# and deny entries into the user's ~/.gemini files and keeps their own. Safe to run again. Needs Node 20+",
    "# (TEMPA_NODE names another node).",
    "set -eu",
    'here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)',
    'exec "${TEMPA_NODE:-node}" "$here/merge.mjs" --pack "$here" --hooks hooks.json --home "${1:-$HOME}"',
    "",
  ].join("\n");
}

/** What an MDM runs on Windows, as the user or with the user's profile folder as the argument. */
export function antigravityInstallPowerShell(): string {
  return [
    "# Tempa's lock-down for Antigravity, generated by `tempa lockdown antigravity`",
    "# (docs/install.md#locking-antigravity-down). Run it from your MDM for every user on Windows: as the user",
    "# (powershell -ExecutionPolicy Bypass -File install.ps1), or with the user's profile folder as the argument",
    "# (install.ps1 C:\\Users\\alice). It merges Tempa's hooks and deny entries into the user's .gemini files and",
    "# keeps their own. Safe to run again. Needs Node 20+ (TEMPA_NODE names another node).",
    "param([string]$UserHome = $env:USERPROFILE)",
    "$ErrorActionPreference = 'Stop'",
    "$node = if ($env:TEMPA_NODE) { $env:TEMPA_NODE } else { 'node' }",
    "& $node (Join-Path $PSScriptRoot 'merge.mjs') --pack $PSScriptRoot --hooks 'windows/hooks.json' --home $UserHome",
    "exit $LASTEXITCODE",
    "",
    // LF, like the plugin's tempa-launch.ps1: PowerShell runs it so, and the golden pack is the same everywhere.
  ].join("\n");
}

/** The pack's README: where each file goes, the stdio note, and what a developer can still bypass. */
export function antigravityLockdownReadme(o: AntigravityLockdownOptions): string {
  return [
    "# Tempa's lock-down pack for Antigravity",
    "",
    "Generated by `tempa lockdown antigravity`; see docs/install.md#locking-antigravity-down.",
    "",
    "| File | Where it goes |",
    "|------|---------------|",
    `| \`hooks.json\` | The \`${ANTIGRAVITY_LOCKDOWN_GROUP}\` group, merged into each user's \`~/${ANTIGRAVITY_USER_FILES.hooks}\` (macOS, Linux) |`,
    ...(o.tempaPathWindows
      ? [
          `| \`windows/hooks.json\` | The same group with the Windows path, merged into \`%USERPROFILE%\\.gemini\\config\\hooks.json\` |`,
        ]
      : []),
    `| \`settings.json\` | \`permissions.deny\` entries and \`toolPermission\`, merged into \`~/${ANTIGRAVITY_USER_FILES.settings}\` |`,
    "| `gemini-enterprise-mcp.json` | Google Cloud console: Gemini Enterprise > Settings > AI developer tools > Allowed server configuration |",
    "| `install.sh`, `merge.mjs` | Your MDM runs `sh install.sh` per user on macOS and Linux (Node 20+) |",
    ...(o.tempaPathWindows ? ["| `install.ps1` | Your MDM runs it per user on Windows (Node 20+) |"] : []),
    "",
    `Install tempa at \`${o.tempaPath}\`${o.tempaPathWindows ? ` (Windows: \`${o.tempaPathWindows}\`)` : ""} on every machine; the hooks call it there.`,
    "",
    `**MCP:** Tempa's server is a local stdio process (\`${ANTIGRAVITY_MCP_ID}\`) with no URL. Whether the Gemini`,
    "Enterprise allowlist can admit a stdio server is not documented: check that Tempa's tools still load after you",
    "turn the allowlist on. The hooks keep working either way.",
    "",
    "**Advisory:** every file here is the developer's own. A developer can edit them, switch hooks off in each",
    "Antigravity surface, start Antigravity with another `GEMINI_HOME` (on Windows `USERPROFILE`), or run",
    "`--dangerously-skip-permissions` (hooks still run then). The deny entries stop the agent doing this, not the",
    "developer; Tempa's control plane sees the result (no decisions from that machine).",
    "",
  ].join("\n");
}

/** Every file of the pack. */
export function antigravityLockdownPack(o: AntigravityLockdownOptions): LockdownFile[] {
  return [
    { path: "hooks.json", content: json(antigravityLockdownHooks(o.tempaPath)) },
    ...(o.tempaPathWindows
      ? [{ path: "windows/hooks.json", content: json(antigravityLockdownHooks(o.tempaPathWindows)) }]
      : []),
    { path: "settings.json", content: json(antigravityLockdownSettings()) },
    { path: "gemini-enterprise-mcp.json", content: json(antigravityEnterpriseMcp(o.allowMcp)) },
    { path: "merge.mjs", content: ANTIGRAVITY_MERGE_SCRIPT },
    { path: "install.sh", content: antigravityInstallScript() },
    ...(o.tempaPathWindows ? [{ path: "install.ps1", content: antigravityInstallPowerShell() }] : []),
    { path: "README.md", content: antigravityLockdownReadme(o) },
  ];
}
