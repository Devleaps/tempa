// The Tempa-owned part of Claude Code's user settings (settings.json in CLAUDE_CONFIG_DIR, else ~/.claude): the OTEL
// env block and otelHeadersHelper. Everything else in the file stays as the developer left it;
// ~/.tempa/claude-settings*.json remember exactly which keys Tempa wrote to which file, so logout removes those and
// nothing else.
import { createHash } from "node:crypto";
import { copyFileSync, existsSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { join } from "node:path";

import { claudeSettingsFile, defaultClaudeConfigDir } from "../claude-config.js";
import type { Context } from "../context.js";
import { readJsonLenient, writeFileAtomic, writeJsonAtomic } from "../fsutil.js";
import type { Telemetry } from "../generated/index.js";
import { shellQuote } from "../shell.js";

export interface TelemetryInputs {
  otelEndpoint: string;
  deviceId: string;
  telemetry: Telemetry;
  /** The command Claude Code runs for OTLP auth headers. */
  helper: string;
}

export interface OwnedSettings {
  env_keys: string[];
  otel_headers_helper: string | null;
  /** The settings file, in the record of a file other than `~/.claude/settings.json`. */
  settings_path?: string;
}

export type Settings = Record<string, unknown> & {
  env?: Record<string, unknown>;
  otelHeadersHelper?: unknown;
};

/** The exporter variables that send Claude Code's telemetry to Tempa, the same on every machine. Pure. */
export function otlpEnv(otelEndpoint: string): Record<string, string> {
  return {
    CLAUDE_CODE_ENABLE_TELEMETRY: "1",
    OTEL_METRICS_EXPORTER: "otlp",
    OTEL_LOGS_EXPORTER: "otlp",
    // http/protobuf: otelHeadersHelper applies only to the HTTP protocols, not grpc.
    OTEL_EXPORTER_OTLP_PROTOCOL: "http/protobuf",
    OTEL_EXPORTER_OTLP_ENDPOINT: otelEndpoint,
    OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE: "delta",
  };
}

/**
 * Claude Code's content capture variables, by the profile switch that covers them. Tempa never sets them in the user
 * settings (#590): a value there applies to every repo on the machine, so one profile's opt-in would export prompts
 * from all of them. A repo's own settings can only switch them off (Claude Code ignores an on value there,
 * settings-reference "Variables Claude Code ignores in env"), which the Claude Code render does where the repo's
 * profile does not opt in; ingest drops what the repo's profile did not opt in to either way.
 */
export const CONTENT_VARIABLES = {
  OTEL_LOG_USER_PROMPTS: "log_prompts",
  OTEL_LOG_TOOL_DETAILS: "log_tool_details",
  OTEL_LOG_TOOL_CONTENT: "log_tool_details",
} as const satisfies Record<string, keyof Telemetry>;

export type ContentVariable = keyof typeof CONTENT_VARIABLES;

const OFF_VALUES = new Set(["", "0", "false", "no", "off"]);

/** The content capture variables a settings object's env block switches on. Pure. */
export function contentVariablesOn(settings: Settings): ContentVariable[] {
  const env = settings.env && typeof settings.env === "object" ? settings.env : {};
  return (Object.keys(CONTENT_VARIABLES) as ContentVariable[]).filter((name) => {
    const value = env[name];
    return value !== undefined && value !== null && !OFF_VALUES.has(String(value).trim().toLowerCase());
  });
}

/** The env block Claude Code needs in the user settings: the exporter only, never content capture. Pure. */
export function desiredEnv(inputs: Omit<TelemetryInputs, "helper">): Record<string, string> {
  if (!inputs.telemetry.enabled) return {};
  return {
    ...otlpEnv(inputs.otelEndpoint),
    OTEL_RESOURCE_ATTRIBUTES: `tempa.device=${inputs.deviceId}`,
  };
}

export interface Merge {
  settings: Settings;
  owned: OwnedSettings;
  changed: boolean;
}

/** Apply the wanted keys over the current settings, dropping keys Tempa owned before but no longer wants. Pure. */
export function mergeSettings(
  current: Settings,
  previous: OwnedSettings,
  env: Record<string, string>,
  helper: string | null,
): Merge {
  const before = JSON.stringify(current);
  const settings: Settings = { ...current };
  const nextEnv: Record<string, unknown> = {
    ...(current.env && typeof current.env === "object" ? current.env : {}),
  };
  for (const key of previous.env_keys) if (!(key in env)) delete nextEnv[key];
  Object.assign(nextEnv, env);
  if (Object.keys(nextEnv).length) settings.env = nextEnv;
  else delete settings.env;
  if (helper) settings.otelHeadersHelper = helper;
  else if (previous.otel_headers_helper && current.otelHeadersHelper === previous.otel_headers_helper) {
    delete settings.otelHeadersHelper;
  }
  return {
    settings,
    owned: { env_keys: Object.keys(env), otel_headers_helper: helper },
    changed: JSON.stringify(settings) !== before,
  };
}

/** Claude Code's user settings: `settings.json` in CLAUDE_CONFIG_DIR, else in `~/.claude`. */
export function claudeSettingsPath(ctx: Context): string {
  return claudeSettingsFile(ctx);
}

const defaultSettingsPath = (ctx: Context) =>
  claudeSettingsFile(ctx, { dir: defaultClaudeConfigDir(ctx), source: "default" });

const OWNED_RECORD = /^claude-settings-[0-9a-f]{12}\.json$/;

/**
 * Where Tempa remembers the keys it wrote to one settings file: `claude-settings.json` for `~/.claude/settings.json`
 * (the record from before CLAUDE_CONFIG_DIR was followed), one record per other file, which names it.
 */
function ownedPath(ctx: Context, settingsPath: string): string {
  if (settingsPath === defaultSettingsPath(ctx)) return join(ctx.tempaHome, "claude-settings.json");
  const id = createHash("sha256").update(settingsPath).digest("hex").slice(0, 12);
  return join(ctx.tempaHome, `claude-settings-${id}.json`);
}

export function readOwned(ctx: Context, settingsPath = claudeSettingsPath(ctx)): OwnedSettings {
  return (
    readJsonLenient<OwnedSettings>(ownedPath(ctx, settingsPath)) ?? {
      env_keys: [],
      otel_headers_helper: null,
    }
  );
}

export const ownsKeys = (owned: OwnedSettings): boolean =>
  owned.env_keys.length > 0 || Boolean(owned.otel_headers_helper);

/** The settings files Tempa wrote keys to: this process's, `~/.claude`'s, and each other one it remembers. */
export function ownedClaudeSettingsFiles(ctx: Context): string[] {
  const files = new Set([claudeSettingsPath(ctx), defaultSettingsPath(ctx)]);
  let names: string[];
  try {
    names = readdirSync(ctx.tempaHome);
  } catch {
    names = [];
  }
  for (const name of names.filter((n) => OWNED_RECORD.test(n)).sort()) {
    const path = readJsonLenient<OwnedSettings>(join(ctx.tempaHome, name))?.settings_path;
    if (path) files.add(path);
  }
  return [...files];
}

export class SettingsError extends Error {}

function readSettings(path: string): Settings {
  let text: string;
  try {
    text = readFileSync(path, "utf8");
  } catch {
    return {};
  }
  try {
    const value = JSON.parse(text) as unknown;
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("not an object");
    return value as Settings;
  } catch (err) {
    throw new SettingsError(`${path} is not valid JSON (${(err as Error).message}); Tempa left it alone`);
  }
}

function write(ctx: Context, path: string, merge: Merge): boolean {
  if (merge.changed) {
    const backup = `${path}.tempa-backup`;
    if (existsSync(path) && !existsSync(backup)) copyFileSync(path, backup);
    writeFileAtomic(path, `${JSON.stringify(merge.settings, null, 2)}\n`);
  }
  const owned = ownedPath(ctx, path);
  if (ownsKeys(merge.owned)) {
    const record = path === defaultSettingsPath(ctx) ? merge.owned : { ...merge.owned, settings_path: path };
    writeJsonAtomic(owned, record, { mode: 0o600, dirMode: 0o700 });
  } else {
    rmSync(owned, { force: true });
  }
  return merge.changed;
}

/** The content capture variables the user settings switch on, the developer's own; none when unreadable. */
export function userContentVariables(ctx: Context): ContentVariable[] {
  try {
    return contentVariablesOn(readSettings(claudeSettingsPath(ctx)));
  } catch {
    return [];
  }
}

/**
 * Write Tempa's env block and helper; returns whether the file changed. The content capture keys an earlier CLI
 * wrote here (#590) are owned keys Tempa no longer wants, so this removes them and leaves the developer's own.
 */
export function applyClaudeSettings(ctx: Context, inputs: TelemetryInputs): boolean {
  const env = desiredEnv(inputs);
  const helper = Object.keys(env).length ? inputs.helper : null;
  const path = claudeSettingsPath(ctx);
  return write(ctx, path, mergeSettings(readSettings(path), readOwned(ctx, path), env, helper));
}

/**
 * Remove exactly what Tempa wrote (logout), from every settings file it wrote to: `~/.claude` and each
 * CLAUDE_CONFIG_DIR it ran with. Returns the files that changed; a file it cannot parse does not stop the others.
 */
export function removeClaudeSettings(ctx: Context): string[] {
  const changed: string[] = [];
  let failure: unknown;
  for (const path of ownedClaudeSettingsFiles(ctx)) {
    const owned = readOwned(ctx, path);
    if (!ownsKeys(owned)) continue;
    try {
      if (write(ctx, path, mergeSettings(readSettings(path), owned, {}, null))) changed.push(path);
    } catch (err) {
      failure ??= err;
    }
  }
  if (failure) throw failure;
  return changed;
}

/** This CLI as a command line: absolute paths when known, so it works without the shell's PATH. */
export function cliCommand(ctx: Context): string {
  const runtime = ctx.runtime;
  if (runtime?.cli) return `${shellQuote(runtime.node)} ${shellQuote(runtime.cli)}`;
  return "tempa";
}

/** The helper command Claude Code runs for its OTLP headers. */
export function helperCommand(ctx: Context): string {
  return `${cliCommand(ctx)} otel-headers`;
}
