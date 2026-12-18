// `tempa lockdown claude-code|copilot|codex|gemini|antigravity`: writes the lock-down pack for Claude Code
// (TEMPA-287), GitHub Copilot (TEMPA-166), Codex (TEMPA-148), the Gemini CLI (TEMPA-157) or Antigravity (TEMPA-183)
// into a folder, for an administrator to review and deploy through MDM, a managed repository or a file. It never
// writes a machine's managed settings, policy hooks or requirements, or a developer's Antigravity files, itself, and
// refuses a folder that is one of their homes.
import { mkdirSync } from "node:fs";
import { dirname, isAbsolute, join, resolve, win32 } from "node:path";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import { docsLink, resolveEndpoint } from "../config.js";
import type { Context } from "../context.js";
import { cachedDiscovery } from "../discovery.js";
import { writeFileAtomic } from "../fsutil.js";
import type { AllowedMcpServer } from "../lockdown/antigravity.js";
import {
  ANTIGRAVITY_LOCKDOWN_GROUP,
  ANTIGRAVITY_MCP_ID,
  ANTIGRAVITY_USER_FILES,
  antigravityLockdownPack,
  plainHookPath,
} from "../lockdown/antigravity.js";
import {
  CLAUDE_MANAGED_DIRS,
  CLAUDE_MDM_DOMAIN,
  CLAUDE_REGISTRY_KEY,
  CLAUDE_REGISTRY_VALUE,
  claudeLockdownPack,
} from "../lockdown/claude-code.js";
import {
  CODEX_MDM_DOMAIN,
  CODEX_MDM_KEY,
  CODEX_REQUIREMENTS_PATHS,
  codexLockdownPack,
} from "../lockdown/codex.js";
import {
  MANAGED_SETTINGS_PATHS,
  MDM_DOMAIN,
  MDM_REGISTRY_KEY,
  POLICY_HOOK_DIRS,
  lockdownPack,
} from "../lockdown/copilot.js";
import { GEMINI_SYSTEM_DIRS, geminiLockdownPack } from "../lockdown/gemini.js";
import {
  CLAUDE_CODE_PLUGIN_REPO,
  CODEX_PLUGIN_REPO,
  COPILOT_PLUGIN_REPO,
  GEMINI_PLUGIN_REPO,
} from "../setup.js";

/**
 * Folders where Claude Code, Copilot, Codex and the Gemini CLI read managed settings, policy hooks, requirements
 * and admin policies: Tempa writes nothing there.
 */
const SYSTEM_DIRS = [
  CLAUDE_MANAGED_DIRS.darwin,
  CLAUDE_MANAGED_DIRS.linux,
  CLAUDE_MANAGED_DIRS.win32,
  "/etc/github-copilot",
  "/Library/Application Support/GitHubCopilot",
  "/Library/Managed Preferences",
  "C:\\Program Files\\GitHubCopilot",
  "C:\\ProgramData\\GitHub\\Copilot",
  "/etc/codex",
  "C:\\ProgramData\\OpenAI\\Codex",
  GEMINI_SYSTEM_DIRS.darwin,
  GEMINI_SYSTEM_DIRS.linux,
  GEMINI_SYSTEM_DIRS.win32,
];

const NAMES = {
  "claude-code": "Claude Code",
  copilot: "Copilot",
  codex: "Codex",
  gemini: "Gemini CLI",
  antigravity: "Antigravity",
} as const;
type LockdownHarness = keyof typeof NAMES;
const isHarness = (name: string | undefined): name is LockdownHarness =>
  name !== undefined && Object.hasOwn(NAMES, name);

function isSystemDir(path: string, extra: string[]): boolean {
  const p = path.replace(/[\\/]+$/, "").toLowerCase();
  return [...SYSTEM_DIRS, ...extra].some((dir) => {
    const d = dir.toLowerCase();
    return p === d || p.startsWith(`${d}/`) || p.startsWith(`${d}\\`);
  });
}

export async function lockdown(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, [
    "tempa-path",
    "tempa-path-windows",
    "otel-endpoint",
    "no-telemetry",
    "out",
    "strict-marketplaces",
    "only-tempa-mcp",
    "strict-extensions",
    "allow-mcp",
    "org-uuid",
    "allow-other-hooks",
  ]);
  const [harness] = args.positionals;
  if (!isHarness(harness))
    throw new UsageError("tempa lockdown supports claude-code, copilot, codex, gemini and antigravity");
  if (harness !== "gemini" && args.options["strict-extensions"] !== undefined)
    throw new UsageError("--strict-extensions is for tempa lockdown gemini; use --strict-marketplaces");
  if (harness !== "antigravity" && args.options["allow-mcp"] !== undefined)
    throw new UsageError("--allow-mcp is for tempa lockdown antigravity; use --only-tempa-mcp");
  for (const option of ["org-uuid", "allow-other-hooks"])
    if (harness !== "claude-code" && args.options[option] !== undefined)
      throw new UsageError(`--${option} is for tempa lockdown claude-code`);
  const tempaPath = stringOption(args, "tempa-path");
  // Claude Code's hooks come from the plugin; only its telemetry helper calls tempa at a fixed path.
  const optional =
    harness === "claude-code" && args.options["no-telemetry"] === true && tempaPath === undefined;
  if (!optional && (!tempaPath || !isAbsolute(tempaPath)))
    throw new UsageError(
      `tempa lockdown ${harness} needs --tempa-path: the absolute path of tempa on every managed machine` +
        (harness === "claude-code" ? " (for the telemetry headers helper; none with --no-telemetry)" : ""),
    );
  const asked = stringOption(args, "out") ?? `tempa-${harness}-lockdown`;
  const out = resolve(ctx.cwd, asked);
  // The folder GEMINI_CLI_SYSTEM_SETTINGS_PATH points Gemini at on this machine counts as Gemini's own.
  const override = ctx.env.GEMINI_CLI_SYSTEM_SETTINGS_PATH;
  const extra = override ? [dirname(resolve(ctx.cwd, override))] : [];
  // The folder as given too: on Windows, /etc/codex resolves to D:\etc\codex (TEMPA-115).
  if (isSystemDir(out, extra) || isSystemDir(asked, extra))
    throw new UsageError(
      `${out} is where ${NAMES[harness]} reads managed settings; write the pack elsewhere and deploy it`,
    );
  if (harness === "claude-code") return lockdownClaudeCode(ctx, args, tempaPath, out);
  if (tempaPath === undefined) throw new UsageError(`tempa lockdown ${harness} needs --tempa-path`);
  if (harness === "codex") return lockdownCodex(ctx, args, tempaPath, out);
  if (harness === "gemini") return lockdownGemini(ctx, args, tempaPath, out);
  if (harness === "antigravity") return lockdownAntigravity(ctx, args, tempaPath, asked, out);
  const endpoint = args.options["no-telemetry"]
    ? undefined
    : (stringOption(args, "otel-endpoint") ??
      cachedDiscovery(ctx, resolveEndpoint(ctx).endpoint)?.document.otel_endpoint);
  const windows = stringOption(args, "tempa-path-windows");
  const files = lockdownPack({
    tempaPath,
    ...(windows ? { tempaPathWindows: windows } : {}),
    ...(endpoint ? { otelEndpoint: endpoint } : {}),
    marketplaceRepo: COPILOT_PLUGIN_REPO,
    marketplace: "devleaps",
    plugin: "tempa",
    strictMarketplaces: args.options["strict-marketplaces"] === true,
    onlyTempaMcp: args.options["only-tempa-mcp"] === true,
  });
  writePack(out, files);
  ctx.io.stdout(`Wrote the GitHub Copilot lock-down pack to ${out}:`);
  for (const file of files) ctx.io.stdout(`  ${file.path}`);
  if (!endpoint)
    ctx.io.stdout("  (no telemetry block: log in first, or pass --otel-endpoint, unless --no-telemetry)");
  ctx.io.stdout("Deploy one form of managed-settings.json (the first found wins, in this order):");
  ctx.io.stdout(
    `  MDM: mdm/${MDM_DOMAIN}.plist (macOS managed preferences) or mdm/GitHubCopilot.reg (${MDM_REGISTRY_KEY})`,
  );
  ctx.io.stdout(`  Server-managed: ${MANAGED_SETTINGS_PATHS.server}`);
  ctx.io.stdout(
    `  File: ${MANAGED_SETTINGS_PATHS.darwin}, ${MANAGED_SETTINGS_PATHS.linux} or ${MANAGED_SETTINGS_PATHS.win32} (owned by root, not group- or world-writable)`,
  );
  ctx.io.stdout(
    `And the policy hooks: policy.d/50-tempa.json into ${POLICY_HOOK_DIRS.posix} (owned by root) or ${POLICY_HOOK_DIRS.win32}.`,
  );
  ctx.io.stdout(
    `Tempa wrote nothing outside this folder. See ${docsLink("install", "locking-copilot-down")}.`,
  );
  return 0;
}

function writePack(out: string, files: { path: string; content: string }[]): void {
  for (const file of files) {
    const path = join(out, file.path);
    mkdirSync(dirname(path), { recursive: true });
    // A pack is copied to every machine by an MDM: readable files, unless an earlier write's mode was changed.
    writeFileAtomic(path, file.content, { newMode: 0o644 });
  }
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** `--org-uuid a,b`: the claude.ai organisations logins are pinned to. */
function orgUuids(value: string | undefined): string[] {
  if (value === undefined) return [];
  return value.split(",").map((item) => {
    const uuid = item.trim();
    if (!UUID.test(uuid))
      throw new UsageError(`--org-uuid takes organisation UUIDs from claude.ai's admin settings: ${item}`);
    return uuid;
  });
}

/** `tempa lockdown claude-code` (TEMPA-287): managed-settings.json and its macOS and Windows MDM forms. */
function lockdownClaudeCode(
  ctx: Context,
  args: ParsedArgs,
  tempaPath: string | undefined,
  out: string,
): number {
  if (args.options["only-tempa-mcp"] !== undefined)
    throw new UsageError(
      "--only-tempa-mcp is not in Claude Code's pack: how allowedMcpServers matches a plugin's server is not " +
        "documented; add allowManagedMcpServersOnly and allowedMcpServers yourself",
    );
  const windows = stringOption(args, "tempa-path-windows");
  // Claude Code runs otelHeadersHelper through a shell on Windows: the path goes in double quotes.
  if (windows !== undefined && (!win32.isAbsolute(windows) || /["$`%]/.test(windows)))
    throw new UsageError(
      "--tempa-path-windows needs the absolute Windows path of tempa, without quotes, $, ` or %, " +
        "for example C:\\Tools\\tempa.exe",
    );
  const endpoint = args.options["no-telemetry"]
    ? undefined
    : (stringOption(args, "otel-endpoint") ??
      cachedDiscovery(ctx, resolveEndpoint(ctx).endpoint)?.document.otel_endpoint);
  const files = claudeLockdownPack({
    ...(tempaPath ? { tempaPath } : {}),
    ...(windows ? { tempaPathWindows: windows } : {}),
    ...(endpoint ? { otelEndpoint: endpoint } : {}),
    marketplaceRepo: CLAUDE_CODE_PLUGIN_REPO,
    marketplace: "devleaps",
    plugin: "tempa",
    managedHooksOnly: args.options["allow-other-hooks"] !== true,
    strictMarketplaces: args.options["strict-marketplaces"] === true,
    orgUuids: orgUuids(stringOption(args, "org-uuid")),
  });
  writePack(out, files);
  const { darwin, linux, win32: windowsDir } = CLAUDE_MANAGED_DIRS;
  ctx.io.stdout(`Wrote the Claude Code lock-down pack to ${out}:`);
  for (const file of files) ctx.io.stdout(`  ${file.path}`);
  if (!endpoint && !args.options["no-telemetry"])
    ctx.io.stdout("  (no telemetry: log in first, or pass --otel-endpoint, unless --no-telemetry)");
  ctx.io.stdout("Deploy one form; with more than one, Claude Code uses the MDM form and ignores the file:");
  ctx.io.stdout(
    `  MDM: mdm/${CLAUDE_MDM_DOMAIN}.plist (a configuration profile for the ${CLAUDE_MDM_DOMAIN} domain) or ` +
      `mdm/ClaudeCode.reg (the ${CLAUDE_REGISTRY_VALUE} value under ${CLAUDE_REGISTRY_KEY})`,
  );
  ctx.io.stdout(
    `  File: ${darwin}/managed-settings.json, ${linux}/managed-settings.json or ` +
      `${windowsDir}\\managed-settings.json${files.some((f) => f.path.startsWith("windows/")) ? " (from windows/managed-settings.json)" : ""}`,
  );
  if (tempaPath && endpoint)
    ctx.io.stdout(
      `And install tempa at ${tempaPath} on every machine; the telemetry headers helper calls it there.`,
    );
  ctx.io.stdout(
    `Tempa wrote nothing outside this folder. See ${docsLink("install", "locking-claude-code-down")}.`,
  );
  return 0;
}

/** `tempa lockdown codex` (TEMPA-148): requirements.toml and its macOS MDM payload. */
function lockdownCodex(ctx: Context, args: ParsedArgs, tempaPath: string, out: string): number {
  if (args.options["otel-endpoint"] !== undefined || args.options["no-telemetry"] !== undefined)
    throw new UsageError(
      "Codex's lock-down pack has no telemetry: Codex takes only static OTLP headers, so its telemetry stays with " +
        "the codex wrapper (docs/telemetry.md#codex-tempa-147)",
    );
  const windows = stringOption(args, "tempa-path-windows");
  const files = codexLockdownPack({
    tempaPath,
    ...(windows ? { tempaPathWindows: windows } : {}),
    marketplaceUrl: `https://github.com/${CODEX_PLUGIN_REPO}.git`,
    marketplace: "devleaps",
    strictMarketplaces: args.options["strict-marketplaces"] === true,
    onlyTempaMcp: args.options["only-tempa-mcp"] === true,
  });
  writePack(out, files);
  ctx.io.stdout(`Wrote the Codex lock-down pack to ${out}:`);
  for (const file of files) ctx.io.stdout(`  ${file.path}`);
  ctx.io.stdout("Deploy requirements.toml in one of these forms:");
  ctx.io.stdout(
    `  File: ${CODEX_REQUIREMENTS_PATHS.posix} (macOS and Linux) or ${CODEX_REQUIREMENTS_PATHS.win32} (Windows)`,
  );
  ctx.io.stdout(
    `  macOS MDM: mdm/${CODEX_MDM_DOMAIN}.plist (the ${CODEX_MDM_DOMAIN} domain, key ${CODEX_MDM_KEY})`,
  );
  ctx.io.stdout(`And install tempa at ${tempaPath} on every machine; the hooks call it there.`);
  ctx.io.stdout("Tempa wrote nothing outside this folder. See docs/install.md#locking-codex-down.");
  return 0;
}

/** `--allow-mcp id=url,id=url`: the tenant's remote MCP servers for the Gemini Enterprise allowlist. */
function allowedMcp(value: string | undefined): AllowedMcpServer[] {
  if (value === undefined) return [];
  return value.split(",").map((item) => {
    const eq = item.indexOf("=");
    const id = item.slice(0, eq).trim();
    const url = item.slice(eq + 1).trim();
    let parsed: URL | undefined;
    try {
      parsed = new URL(url);
    } catch {
      parsed = undefined;
    }
    if (eq < 1 || !/^[A-Za-z0-9_-]+$/.test(id) || !parsed || !/^https?:$/.test(parsed.protocol))
      throw new UsageError(`--allow-mcp takes id=url pairs (an http or https URL), comma-separated: ${item}`);
    if (id === ANTIGRAVITY_MCP_ID)
      throw new UsageError(`--allow-mcp: ${id} is Tempa's own server, always listed`);
    return { id, url };
  });
}

/** `tempa lockdown antigravity` (TEMPA-183): a hook group, a settings fragment and the per-user merge an MDM runs. */
function lockdownAntigravity(
  ctx: Context,
  args: ParsedArgs,
  tempaPath: string,
  asked: string,
  out: string,
): number {
  if (args.options["otel-endpoint"] !== undefined || args.options["no-telemetry"] !== undefined)
    throw new UsageError(
      "Antigravity's lock-down pack has no telemetry: Antigravity exports none, and Tempa's hook reports it " +
        "(docs/telemetry.md#antigravity-tempa-182)",
    );
  for (const option of ["strict-marketplaces", "strict-extensions", "only-tempa-mcp"])
    if (args.options[option] !== undefined)
      throw new UsageError(
        `--${option} is not for Antigravity: its plugins and MCP servers are allowed in the Gemini Enterprise ` +
          "console (gemini-enterprise-mcp.json lists Tempa's server; --allow-mcp adds the tenant's)",
      );
  // The developer's own Antigravity folders: the pack is merged there per user by the MDM, never written by Tempa.
  const profile = ctx.env.USERPROFILE;
  const homes = [join(ctx.home, ".gemini"), ctx.env.GEMINI_HOME, profile && join(profile, ".gemini")].filter(
    (dir): dir is string => Boolean(dir),
  );
  if (isSystemDir(out, homes) || isSystemDir(asked, homes))
    throw new UsageError(
      `${out} is a developer's own Antigravity folder; write the pack elsewhere and let your MDM run install.sh`,
    );
  const windows = stringOption(args, "tempa-path-windows");
  if (windows !== undefined && !win32.isAbsolute(windows))
    throw new UsageError(
      "--tempa-path-windows needs the absolute Windows path of tempa, for example C:\\Tools\\tempa.exe",
    );
  for (const path of [tempaPath, windows])
    if (path !== undefined && !plainHookPath(path))
      throw new UsageError(
        `${path}: Antigravity runs the hook line with and without a shell, so the tempa path cannot hold spaces, ` +
          "quotes or shell characters; install tempa where it needs none (/usr/local/bin/tempa, C:\\Tools\\tempa.exe)",
      );
  const files = antigravityLockdownPack({
    tempaPath,
    tempaPathWindows: windows,
    allowMcp: allowedMcp(stringOption(args, "allow-mcp")),
  });
  writePack(out, files);
  ctx.io.stdout(`Wrote the Antigravity lock-down pack to ${out}:`);
  for (const file of files) ctx.io.stdout(`  ${file.path}`);
  ctx.io.stdout(
    "Antigravity has no managed settings file, so your MDM merges the pack into every user's files:",
  );
  ctx.io.stdout(
    `  macOS and Linux: sh install.sh, as the user or as root with the user's home (sh install.sh /Users/alice)`,
  );
  if (windows) ctx.io.stdout("  Windows: install.ps1, as the user or with the user's profile folder");
  ctx.io.stdout(
    `  It adds the ${ANTIGRAVITY_LOCKDOWN_GROUP} group to ~/${ANTIGRAVITY_USER_FILES.hooks} and deny entries to ` +
      `~/${ANTIGRAVITY_USER_FILES.settings}, keeping the user's own; Node 20+ runs merge.mjs. Safe to run again.`,
  );
  ctx.io.stdout(
    "Gemini Enterprise: paste gemini-enterprise-mcp.json into the Google Cloud console (Gemini Enterprise > " +
      `Settings > AI developer tools > Allowed server configuration). ${ANTIGRAVITY_MCP_ID} is a local stdio ` +
      "server with no URL: whether the allowlist admits it is not documented, so check Tempa's tools after.",
  );
  ctx.io.stdout(`And install tempa at ${tempaPath} on every machine; the hooks call it there.`);
  ctx.io.stdout(
    "Advisory: a developer owns these files, can switch hooks off in each surface and can start Antigravity " +
      "with another GEMINI_HOME (USERPROFILE on Windows).",
  );
  ctx.io.stdout("Tempa wrote nothing outside this folder. See docs/install.md#locking-antigravity-down.");
  return 0;
}

/** `tempa lockdown gemini` (TEMPA-157): system settings, admin policies and the script an MDM runs. */
function lockdownGemini(ctx: Context, args: ParsedArgs, tempaPath: string, out: string): number {
  if (args.options["otel-endpoint"] !== undefined || args.options["no-telemetry"] !== undefined)
    throw new UsageError(
      "Gemini's lock-down pack has no telemetry: Tempa's token expires, so Gemini's telemetry stays with the " +
        "gemini wrapper (docs/telemetry.md#gemini-cli-tempa-156); the pack only turns prompt logging off",
    );
  if (args.options["strict-marketplaces"] !== undefined)
    throw new UsageError(
      "Gemini has no marketplaces: use --strict-extensions to allow only Tempa's extension",
    );
  const files = geminiLockdownPack({
    tempaPath,
    tempaPathWindows: stringOption(args, "tempa-path-windows"),
    extensionSource: `https://github.com/${GEMINI_PLUGIN_REPO}`,
    onlyTempaMcp: args.options["only-tempa-mcp"] === true,
    strictExtensions: args.options["strict-extensions"] === true,
  });
  writePack(out, files);
  const { darwin, linux, win32 } = GEMINI_SYSTEM_DIRS;
  ctx.io.stdout(`Wrote the Gemini CLI lock-down pack to ${out}:`);
  for (const file of files) ctx.io.stdout(`  ${file.path}`);
  ctx.io.stdout("Deploy settings.json and policies/tempa-lockdown.toml into Gemini's system folder:");
  ctx.io.stdout(`  macOS: ${darwin}/settings.json and ${darwin}/policies/`);
  ctx.io.stdout(`  Linux: ${linux}/settings.json and ${linux}/policies/`);
  ctx.io.stdout(
    `  Windows: ${win32}\\settings.json (from windows/settings.json) and ${win32}\\policies, with no write access for standard users`,
  );
  ctx.io.stdout(
    "  install.sh does it on macOS and Linux; run it as root (sh install.sh): Gemini reads the policies only when root owns them and nobody else may write them.",
  );
  ctx.io.stdout(`And install tempa at ${tempaPath} on every machine; the hooks call it there.`);
  ctx.io.stdout(
    "Advisory: GEMINI_CLI_SYSTEM_SETTINGS_PATH starts Gemini with other system settings (the admin policies stay).",
  );
  ctx.io.stdout("Tempa wrote nothing outside this folder. See docs/install.md#locking-gemini-cli-down.");
  return 0;
}
