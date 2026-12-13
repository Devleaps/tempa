// The lock-down pack for GitHub Copilot (TEMPA-166): the files an administrator deploys so that Copilot always
// runs Tempa and cannot be switched to a mode that skips it. Pure: it only builds file contents; `tempa lockdown
// copilot` writes them to a folder the administrator chose, never to a machine's managed settings.
// Formats from GitHub's docs (read 2026-11-02): the enterprise managed settings reference, "Deploy managed
// settings" (file paths, native MDM as string values with dotted keys, objects and arrays as JSON text) and the
// hooks configuration reference ("Policy hooks": policy.d, the hook file format).
import { shellQuote } from "../shell.js";

/** Where the deployed files go, for the administrator's instructions (never written by Tempa). */
export const MANAGED_SETTINGS_PATHS = {
  darwin: "/Library/Application Support/GitHubCopilot/managed-settings.json",
  win32: "%ProgramFiles%\\GitHubCopilot\\managed-settings.json",
  linux: "/etc/github-copilot/managed-settings.json",
  server: "copilot/managed-settings.json in the enterprise's .github-private repository",
} as const;

export const POLICY_HOOK_DIRS = {
  posix: "/etc/github-copilot/policy.d",
  win32: "C:\\ProgramData\\GitHub\\Copilot\\policy.d",
} as const;

export const MDM_DOMAIN = "com.github.copilot";
export const MDM_REGISTRY_KEY = "HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies\\GitHubCopilot";

export interface LockdownOptions {
  /** The tempa CLI on every managed machine, as an absolute path (the same everywhere). */
  tempaPath: string;
  /** The tempa CLI on Windows machines, for the policy hooks' `powershell` line; none: POSIX only. */
  tempaPathWindows?: string;
  /** The OTLP endpoint from the control plane's discovery document; none: no managed telemetry. */
  otelEndpoint?: string;
  /** The marketplace repository and names of the Copilot plugin. */
  marketplaceRepo: string;
  marketplace: string;
  plugin: string;
  /** Only Tempa's marketplace may be used (strictKnownMarketplaces). */
  strictMarketplaces: boolean;
  /** Only Tempa's MCP server may be used (allowedMcpServers), for tenants that block other MCP servers. */
  onlyTempaMcp: boolean;
}

export type ManagedSettings = Record<string, unknown>;

/** managed-settings.json: one object for the file-based, server-managed and MDM forms. */
export function managedSettings(o: LockdownOptions): ManagedSettings {
  const id = `${o.plugin}@${o.marketplace}`;
  const source = { source: "github", repo: o.marketplaceRepo };
  return {
    // No mode that runs tools without asking past Tempa's guardrails.
    permissions: { disableBypassPermissionsMode: "disable" },
    // The plugin is installed and on for everyone, from Tempa's marketplace.
    enabledPlugins: { [id]: true },
    extraKnownMarketplaces: { [o.marketplace]: { source, autoUpdate: true } },
    ...(o.strictMarketplaces ? { strictKnownMarketplaces: [source] } : {}),
    // GitHub calls serverName a convenience rather than a control (a developer can rename a server).
    ...(o.onlyTempaMcp ? { allowedMcpServers: [{ serverName: "tempa" }] } : {}),
    ...(o.otelEndpoint
      ? {
          telemetry: {
            enabled: true,
            endpoint: o.otelEndpoint,
            protocol: "http/protobuf",
            // Content only where a node opts in, which a machine-wide file cannot know: off, and locked.
            captureContent: false,
            lockCaptureContent: true,
            headersProvider: { path: o.tempaPath, args: ["otel-headers", "--harness", "copilot"] },
          },
        }
      : {}),
  };
}

/** The camelCase events the Copilot plugin hooks, with the plugin's timeouts (TEMPA-159). */
const HOOK_EVENTS: [string, number][] = [
  ["sessionStart", 15],
  ["userPromptSubmitted", 10],
  ["preToolUse", 10],
  ["postToolUse", 10],
  ["agentStop", 10],
  ["sessionEnd", 10],
];

/**
 * policy.d/50-tempa.json: Tempa's hooks as policy hooks, which load before every other hook and which
 * `disableAllHooks` cannot switch off. They run next to the plugin's hooks; Tempa answers each event once (TEMPA-161).
 */
export function policyHooks(o: LockdownOptions): Record<string, unknown> {
  const hooks: Record<string, unknown[]> = {};
  for (const [event, timeoutSec] of HOOK_EVENTS) {
    const args = `hook --harness copilot --event ${event}`;
    hooks[event] = [
      {
        type: "command",
        bash: `${shellQuote(o.tempaPath)} ${args}`,
        ...(o.tempaPathWindows
          ? // `; exit $LASTEXITCODE`: PowerShell would report a blocking exit 2 as 1 (TEMPA-115).
            { powershell: `& '${o.tempaPathWindows.replace(/'/g, "''")}' ${args}; exit $LASTEXITCODE` }
          : {}),
        timeoutSec,
      },
    ];
  }
  return { version: 1, hooks };
}

/** Groups of settings that native MDM spreads over dotted keys (`permissions.disableBypassPermissionsMode`). */
const DOTTED_GROUPS = new Set(["permissions", "telemetry", "sandbox"]);

/**
 * The settings as native MDM values: every value a string, scalars of the setting groups under dotted keys,
 * booleans, objects and arrays as JSON text.
 */
export function mdmValues(settings: ManagedSettings): [string, string][] {
  const text = (value: unknown) => (typeof value === "string" ? value : JSON.stringify(value));
  const out: [string, string][] = [];
  for (const [key, value] of Object.entries(settings)) {
    if (DOTTED_GROUPS.has(key) && value && typeof value === "object" && !Array.isArray(value)) {
      for (const [sub, inner] of Object.entries(value)) out.push([`${key}.${sub}`, text(inner)]);
    } else {
      out.push([key, text(value)]);
    }
  }
  return out;
}

function xml(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

/** A configuration profile payload for macOS managed preferences (the com.github.copilot domain). */
export function macosPlist(settings: ManagedSettings): string {
  const entries = mdmValues(settings)
    .map(([key, value]) => `\t<key>${xml(key)}</key>\n\t<string>${xml(value)}</string>`)
    .join("\n");
  return [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
    '<plist version="1.0">',
    "<dict>",
    entries,
    "</dict>",
    "</plist>",
    "",
  ].join("\n");
}

/** A .reg file with the REG_SZ values under HKLM\SOFTWARE\Policies\GitHubCopilot. */
export function windowsReg(settings: ManagedSettings): string {
  const quote = (value: string) => `"${value.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
  const lines = mdmValues(settings).map(([key, value]) => `${quote(key)}=${quote(value)}`);
  return ["Windows Registry Editor Version 5.00", "", `[${MDM_REGISTRY_KEY}]`, ...lines, ""].join("\r\n");
}

export interface LockdownFile {
  /** Relative to the output folder. */
  path: string;
  content: string;
}

/** Every file of the pack. */
export function lockdownPack(o: LockdownOptions): LockdownFile[] {
  const settings = managedSettings(o);
  const json = (value: unknown) => `${JSON.stringify(value, null, 2)}\n`;
  return [
    { path: "managed-settings.json", content: json(settings) },
    { path: "policy.d/50-tempa.json", content: json(policyHooks(o)) },
    { path: `mdm/${MDM_DOMAIN}.plist`, content: macosPlist(settings) },
    { path: "mdm/GitHubCopilot.reg", content: windowsReg(settings) },
  ];
}
