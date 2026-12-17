// Gemini CLI lock-down (TEMPA-155 for MCP, TEMPA-157 for the pack). Pure: it only builds file contents; `tempa
// lockdown gemini` writes them to a folder the administrator chose, never to a machine's managed location. From the
// Gemini CLI source (read 2026-11-04): `packages/cli/src/config/settings.ts`, `settingsSchema.ts`,
// `extension-manager.ts`, `packages/core/src/config/storage.ts`, `policy/config.ts`, `policy/toml-loader.ts` and
// `code_assist/admin/mcpUtils.ts`.
//
// - System settings are merged last, over the system defaults, user and workspace settings. `admin.*` in any
//   settings file is ignored (admin settings come only from Gemini Code Assist's remote controls), so the pack
//   sets none.
// - `hooks.<Event>` arrays are concatenated across scopes, so the system hooks run next to the extension's; the hook
//   claims each event once (TEMPA-152), so Tempa answers it once.
// - `admin.mcp.config` (the admin allowlist) deletes an allowed server's `command`, `args`, `env` and `cwd`, and
//   `admin.mcp.requiredConfig` takes servers by `url` only: neither can carry Tempa's local stdio proxy. `mcp.allowed`
//   is a list of names, intersected across the settings files, and leaves the connection alone.
// - Admin policies (tier 5) live in `<system config dir>/policies`, which no environment variable moves, and count
//   only when root owns the folder and nobody else may write it.
import { shellQuote } from "../shell.js";
import type { LockdownFile } from "./codex.js";

/** The name of Tempa's MCP server in the extension (and so in tool names, `mcp_tempa_<endpoint>__<tool>`). */
export const GEMINI_MCP_SERVER = "tempa";

/** The system hooks' name, for `hooksConfig.disabled` and Gemini's hook list. */
export const GEMINI_LOCKDOWN_HOOK = "tempa-lockdown";

/** Where Gemini reads system settings and admin policies, for the administrator's instructions (never written). */
export const GEMINI_SYSTEM_DIRS = {
  darwin: "/Library/Application Support/GeminiCli",
  linux: "/etc/gemini-cli",
  win32: "C:\\ProgramData\\gemini-cli",
} as const;

/** Every event the extension hooks (`plugins/overlays/gemini-cli/hooks/hooks.json`): timeout in ms, matcher. */
const GEMINI_HOOK_EVENTS: [event: string, timeout: number, matcher?: string][] = [
  ["SessionStart", 15000],
  ["BeforeAgent", 5000],
  ["BeforeTool", 10000, "*"],
  ["AfterTool", 5000, "*"],
  ["AfterAgent", 5000],
  ["SessionEnd", 5000],
];

export interface GeminiLockdownOptions {
  /** The tempa CLI on every managed machine, as an absolute path (the same everywhere). */
  tempaPath: string;
  /** The tempa CLI on Windows machines, for `windows/settings.json`; none: POSIX only. */
  tempaPathWindows?: string | undefined;
  /** The git URL the extension is installed from (TEMPA-151). */
  extensionSource: string;
  /** Only Tempa's MCP server may be used (TEMPA-155). */
  onlyTempaMcp: boolean;
  /** Only Tempa's extension may be installed or loaded. */
  strictExtensions: boolean;
}

/** The system settings that allow Tempa's MCP server and no other. */
export function geminiMcpLockdown(): { mcp: { allowed: string[] } } {
  return { mcp: { allowed: [GEMINI_MCP_SERVER] } };
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** `security.allowedExtensions` is matched against an extension's install source, at install and at load. */
function extensionPattern(source: string): string {
  return `^${escapeRegExp(source.replace(/(\.git)?\/?$/, ""))}(\\.git)?/?$`;
}

/** Gemini runs a hook's command through bash, or PowerShell on Windows (which would report exit 2 as 1). */
function hookCommand(o: GeminiLockdownOptions, windows: boolean): string {
  if (windows && o.tempaPathWindows)
    return `& '${o.tempaPathWindows.replace(/'/g, "''")}' hook --harness gemini-cli; exit $LASTEXITCODE`;
  return `${shellQuote(o.tempaPath)} hook --harness gemini-cli`;
}

/** settings.json for Gemini's system folder: Tempa's hooks, yolo and prompt logging off, the chosen allowlists. */
export function geminiSystemSettings(o: GeminiLockdownOptions, windows = false): string {
  const command = hookCommand(o, windows);
  const hooks = Object.fromEntries(
    GEMINI_HOOK_EVENTS.map(([event, timeout, matcher]) => [
      event,
      [
        {
          ...(matcher ? { matcher } : {}),
          hooks: [{ name: GEMINI_LOCKDOWN_HOOK, type: "command", command, timeout }],
        },
      ],
    ]),
  );
  const settings = {
    hooksConfig: { enabled: true },
    hooks,
    security: {
      disableYoloMode: true,
      ...(o.strictExtensions ? { allowedExtensions: [extensionPattern(o.extensionSource)] } : {}),
    },
    ...(o.onlyTempaMcp ? geminiMcpLockdown() : {}),
    // Telemetry itself stays with the `gemini` wrapper: the token expires (TEMPA-156).
    telemetry: { logPrompts: false },
  };
  return `${JSON.stringify(settings, null, 2)}\n`;
}

const DENY = [
  'decision = "deny"',
  // The top of the admin tier: above every user, workspace and default rule, yolo mode's included.
  "priority = 999",
];

/** Admin-tier rules that keep the agent from switching Tempa off. The profile's own rules stay per user (TEMPA-153). */
export function geminiAdminPolicies(): string {
  return `${[
    [
      "# Tempa's admin policies for the Gemini CLI, generated by `tempa lockdown gemini`",
      "# (docs/install.md#locking-gemini-cli-down). They keep the agent from switching Tempa off; the profile's own",
      "# rules stay per user, in ~/.gemini/policies/tempa-permissions.toml.",
    ].join("\n"),
    [
      "[[rule]]",
      'toolName = "run_shell_command"',
      'commandPrefix = ["gemini extensions uninstall tempa", "gemini extensions disable tempa"]',
      ...DENY,
      'denyMessage = "Your organisation requires Tempa in the Gemini CLI: it cannot be uninstalled or disabled."',
    ].join("\n"),
    [
      "[[rule]]",
      'toolName = "run_shell_command"',
      "commandRegex = '.*GEMINI_CLI_SYSTEM_SETTINGS_PATH'",
      ...DENY,
      'denyMessage = "Starting Gemini with other system settings is not allowed here: it would skip Tempa."',
    ].join("\n"),
    [
      "[[rule]]",
      'toolName = ["write_file", "replace"]',
      // The arguments as JSON: a Windows path's backslashes are escaped there.
      "argsPattern = '\\.gemini(/|\\\\\\\\)settings\\.json\"'",
      ...DENY,
      'denyMessage = "Gemini settings files are managed by your organisation; ask a person to change them."',
    ].join("\n"),
  ].join("\n\n")}\n`;
}

/** What an MDM runs as root on macOS and Linux: the files into Gemini's system folder, as Gemini requires them. */
export function geminiInstallScript(): string {
  return [
    "#!/bin/sh",
    "# Tempa's lock-down for the Gemini CLI, generated by `tempa lockdown gemini`",
    "# (docs/install.md#locking-gemini-cli-down). Run it as root, from your MDM, on macOS and Linux. It installs",
    "# settings.json and the admin policies into Gemini's system folder, owned by root and not writable by group or",
    "# others (Gemini ignores the policies otherwise). It replaces a system settings.json that is there: merge your",
    "# own settings into this one first.",
    "set -eu",
    'here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)',
    'case "$(uname -s)" in',
    `  Darwin) dir='${GEMINI_SYSTEM_DIRS.darwin}' ;;`,
    `  *) dir=${GEMINI_SYSTEM_DIRS.linux} ;;`,
    "esac",
    'if [ -n "${TEMPA_GEMINI_SYSTEM_DIR:-}" ]; then',
    "  # A trial run into another folder.",
    "  dir=$TEMPA_GEMINI_SYSTEM_DIR",
    'elif [ "$(id -u)" != 0 ]; then',
    '  echo "install.sh: run this as root, or Gemini ignores the admin policies" >&2',
    "  exit 1",
    "fi",
    "umask 022",
    'mkdir -p "$dir/policies"',
    'cp "$here/settings.json" "$dir/settings.json"',
    'cp "$here/policies/tempa-lockdown.toml" "$dir/policies/tempa-lockdown.toml"',
    'chmod 755 "$dir" "$dir/policies"',
    'chmod 644 "$dir/settings.json" "$dir/policies/tempa-lockdown.toml"',
    'if [ "$(id -u)" = 0 ]; then',
    '  chown 0:0 "$dir" "$dir/policies" "$dir/settings.json" "$dir/policies/tempa-lockdown.toml"',
    "fi",
    "",
  ].join("\n");
}

/** Every file of the pack. */
export function geminiLockdownPack(o: GeminiLockdownOptions): LockdownFile[] {
  return [
    { path: "settings.json", content: geminiSystemSettings(o) },
    ...(o.tempaPathWindows
      ? [{ path: "windows/settings.json", content: geminiSystemSettings(o, true) }]
      : []),
    { path: "policies/tempa-lockdown.toml", content: geminiAdminPolicies() },
    { path: "install.sh", content: geminiInstallScript() },
  ];
}
