// The lock-down pack for Claude Code (TEMPA-287): the managed settings an administrator deploys so that Claude Code
// always loads the Tempa plugin and its hooks, and cannot be switched to a mode that skips them. Pure: it only
// builds file contents; `tempa lockdown claude-code` writes them to a folder the administrator chose, never to a
// machine's managed settings.
// Formats and keys from Claude Code's docs (read 2026-11-15):
// - code.claude.com/docs/en/managed-settings: the file paths per OS, the macOS configuration profile (the
//   com.anthropic.claudecode domain, the same top-level keys, nested settings as dictionaries and lists as arrays),
//   the registry (the whole JSON as a REG_SZ value named Settings under HKLM\SOFTWARE\Policies\ClaudeCode), and
//   "first-wins": the highest-ranked source with a policy key applies, MDM above the file.
// - code.claude.com/docs/en/settings-reference: allowManagedHooksOnly ("hooks from plugins your managed settings
//   force-enable through enabledPlugins" still run); disableAllHooks outside managed settings leaves "hooks from
//   plugins force-enabled in managed enabledPlugins" running; enabledPlugins, extraKnownMarketplaces,
//   strictKnownMarketplaces (Managed), permissions.disableBypassPermissionsMode ("disable"), forceLoginOrgUUID (a
//   UUID or an array; "only managed settings enforce it"), env and otelHeadersHelper (Any file).
// - code.claude.com/docs/en/plugins/org: a user who disables a force-enabled plugin "doesn't stop it from loading".
// - code.claude.com/docs/en/monitoring-usage: managed OTEL env; a managed OTEL_EXPORTER_OTLP_ENDPOINT removes every
//   developer-set per-signal endpoint; otelHeadersHelper runs only with the HTTP protocols.
import { otlpEnv } from "../telemetry/claude-settings.js";
import { shellQuote } from "../shell.js";

/** Where the deployed file goes, for the administrator's instructions (never written by Tempa). */
export const CLAUDE_MANAGED_DIRS = {
  darwin: "/Library/Application Support/ClaudeCode",
  linux: "/etc/claude-code",
  win32: "C:\\Program Files\\ClaudeCode",
} as const;

export const CLAUDE_MDM_DOMAIN = "com.anthropic.claudecode";
export const CLAUDE_REGISTRY_KEY = "HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies\\ClaudeCode";
export const CLAUDE_REGISTRY_VALUE = "Settings";

export interface ClaudeLockdownOptions {
  /** The tempa CLI on every managed machine, for otelHeadersHelper; required with telemetry. */
  tempaPath?: string;
  /** The tempa CLI on Windows machines, for the Windows forms' otelHeadersHelper; none: the same forms everywhere. */
  tempaPathWindows?: string;
  /** The OTLP endpoint from the control plane's discovery document; none: no managed telemetry. */
  otelEndpoint?: string;
  /** The plugin's marketplace repository and names: `tempa@devleaps` from Devleaps/tempa-claude-code. */
  marketplaceRepo: string;
  marketplace: string;
  plugin: string;
  /** Run only managed hooks and the force-enabled plugin's (allowManagedHooksOnly); off: other hooks run too. */
  managedHooksOnly: boolean;
  /** Only Tempa's marketplace may be added (strictKnownMarketplaces). */
  strictMarketplaces: boolean;
  /** claude.ai logins only in these organisations (forceLoginOrgUUID), for the account policy. */
  orgUuids: string[];
}

export type ManagedSettings = Record<string, unknown>;

/** The headers helper line: POSIX-quoted, or double-quoted on Windows, where Claude Code runs it through a shell. */
export function helperLine(tempaPath: string, windows: boolean): string {
  return windows ? `"${tempaPath}" otel-headers` : `${shellQuote(tempaPath)} otel-headers`;
}

/** managed-settings.json: one object for the file, the configuration profile and the registry. */
export function claudeManagedSettings(o: ClaudeLockdownOptions, windows = false): ManagedSettings {
  const id = `${o.plugin}@${o.marketplace}`;
  const source = { source: "github", repo: o.marketplaceRepo };
  // Without a Windows path the Windows forms are the same as the others, as in the Copilot pack.
  const onWindows = windows && o.tempaPathWindows !== undefined;
  const tempaPath = onWindows ? o.tempaPathWindows : o.tempaPath;
  const endpoint = o.otelEndpoint;
  return {
    // Only hooks the organisation deploys run: the force-enabled plugin's are among them.
    ...(o.managedHooksOnly ? { allowManagedHooksOnly: true } : {}),
    // No mode that runs tools without asking past Tempa's guardrails.
    permissions: { disableBypassPermissionsMode: "disable" },
    // Force-enabled: installed at session start, and a developer's own `false` does not stop it loading.
    enabledPlugins: { [id]: true },
    extraKnownMarketplaces: { [o.marketplace]: { source, autoUpdate: true } },
    ...(o.strictMarketplaces ? { strictKnownMarketplaces: [source] } : {}),
    ...(o.orgUuids.length ? { forceLoginOrgUUID: o.orgUuids } : {}),
    // Telemetry to Tempa that a developer cannot point elsewhere; the headers helper needs tempa on the machine.
    ...(endpoint !== undefined && tempaPath !== undefined
      ? { env: otlpEnv(endpoint), otelHeadersHelper: helperLine(tempaPath, onWindows) }
      : {}),
  };
}

function xml(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function plistValue(value: unknown, indent: string): string[] {
  if (typeof value === "boolean") return [`${indent}<${value}/>`];
  if (typeof value === "string") return [`${indent}<string>${xml(value)}</string>`];
  if (Array.isArray(value))
    return [
      `${indent}<array>`,
      ...value.flatMap((item) => plistValue(item, `${indent}\t`)),
      `${indent}</array>`,
    ];
  if (value && typeof value === "object") {
    const entries = Object.entries(value).flatMap(([key, inner]) => [
      `${indent}\t<key>${xml(key)}</key>`,
      ...plistValue(inner, `${indent}\t`),
    ]);
    return [`${indent}<dict>`, ...entries, `${indent}</dict>`];
  }
  // The pack holds strings, booleans, arrays and objects only.
  throw new Error(`no plist form for ${String(value)}`);
}

/** A configuration profile payload for the com.anthropic.claudecode managed preferences domain: native types. */
export function claudePlist(settings: ManagedSettings): string {
  return [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
    '<plist version="1.0">',
    ...plistValue(settings, ""),
    "</plist>",
    "",
  ].join("\n");
}

/** A .reg file with the whole JSON as the REG_SZ value Settings under HKLM\SOFTWARE\Policies\ClaudeCode. */
export function claudeReg(settings: ManagedSettings): string {
  const quote = (value: string) => `"${value.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
  return [
    "Windows Registry Editor Version 5.00",
    "",
    `[${CLAUDE_REGISTRY_KEY}]`,
    `${quote(CLAUDE_REGISTRY_VALUE)}=${quote(JSON.stringify(settings))}`,
    "",
  ].join("\r\n");
}

export interface LockdownFile {
  /** Relative to the output folder. */
  path: string;
  content: string;
}

/** Every file of the pack: a Windows copy of the settings only where it differs (the helper's tempa path). */
export function claudeLockdownPack(o: ClaudeLockdownOptions): LockdownFile[] {
  const settings = claudeManagedSettings(o);
  const windows = claudeManagedSettings(o, true);
  const json = (value: unknown) => `${JSON.stringify(value, null, 2)}\n`;
  const differs = json(windows) !== json(settings);
  return [
    { path: "managed-settings.json", content: json(settings) },
    ...(differs ? [{ path: "windows/managed-settings.json", content: json(windows) }] : []),
    { path: `mdm/${CLAUDE_MDM_DOMAIN}.plist`, content: claudePlist(settings) },
    { path: "mdm/ClaudeCode.reg", content: claudeReg(windows) },
  ];
}
