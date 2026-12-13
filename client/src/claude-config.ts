// Claude Code's user config folder: `CLAUDE_CONFIG_DIR` when it is set, else `~/.claude`. Claude Code keeps its user
// settings and its plugins there (code.claude.com/docs/en/env-vars), so Tempa writes, cleans and checks the same folder.
// A hook inherits the variable from Claude Code, but a terminal may not have it, and Claude Code scrubs it from
// subprocesses with CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1: the SessionStart hook remembers the folder it ran with.
import { existsSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { posix, win32 } from "node:path";

import type { Context } from "./context.js";
import { writeFileAtomic } from "./fsutil.js";

export type ClaudeConfigSource =
  /** CLAUDE_CONFIG_DIR in this process's environment. */
  | "env"
  /** The folder Claude Code's SessionStart hook last ran with; this process does not have the variable. */
  | "hook"
  /** Not set anywhere Tempa can see, but Tempa's plugin is installed in this other folder (doctor only). */
  | "found"
  | "default";

export interface ClaudeConfig {
  dir: string;
  source: ClaudeConfigSource;
  /** The variable as it was set, when the source is `env`. */
  raw?: string;
}

interface Where {
  home: string;
  cwd: string;
  platform: NodeJS.Platform;
}

const pathFor = (platform: NodeJS.Platform) => (platform === "win32" ? win32 : posix);

/**
 * The platform whose paths the files have: Windows when the context says so (a test of Windows paths), else this
 * machine's (a test context says linux on a Windows runner too, where its temp folders are Windows paths).
 */
const filePlatform = (ctx: Context): NodeJS.Platform =>
  ctx.platform === "win32" ? "win32" : process.platform;
const filePath = (ctx: Context) => pathFor(filePlatform(ctx));

/**
 * The folder a CLAUDE_CONFIG_DIR value names, or undefined when it is unset or blank. A leading `~` is the home
 * directory and a relative path is taken from the working directory (what a shell would have done). Pure.
 */
export function resolveConfigDir(raw: string | undefined, where: Where): string | undefined {
  const value = raw?.trim();
  if (!value) return undefined;
  const path = pathFor(where.platform);
  const tilde = /^~(?=$|[\\/])/.exec(value);
  const expanded = tilde ? path.join(where.home, value.slice(1)) : value;
  return path.resolve(where.cwd, expanded);
}

/** Whether a CLAUDE_CONFIG_DIR value is an absolute path (Claude Code does not expand `~`). */
export function isAbsoluteConfigDir(ctx: Context, raw: string): boolean {
  return filePath(ctx).isAbsolute(raw.trim());
}

/** The config folder above a plugin installed in Claude Code's cache (`<dir>/plugins/cache/...`). Pure. */
export function configDirOfPlugin(pluginRoot: string): string | undefined {
  const match = /^(.+?)[\\/]plugins[\\/]cache[\\/]/.exec(pluginRoot);
  return match?.[1];
}

export function defaultClaudeConfigDir(ctx: Context): string {
  return filePath(ctx).join(ctx.home, ".claude");
}

function rememberedPath(ctx: Context): string {
  return filePath(ctx).join(ctx.tempaHome, "claude-config-dir");
}

function remembered(ctx: Context): string | undefined {
  try {
    return readFileSync(rememberedPath(ctx), "utf8").trim() || undefined;
  } catch {
    return undefined;
  }
}

function fromEnv(ctx: Context): ClaudeConfig | undefined {
  const raw = ctx.env.CLAUDE_CONFIG_DIR;
  const dir = resolveConfigDir(raw, { home: ctx.home, cwd: ctx.cwd, platform: filePlatform(ctx) });
  return dir && raw ? { dir, source: "env", raw } : undefined;
}

/**
 * Claude Code's config folder for this process: CLAUDE_CONFIG_DIR, else the folder its hook last ran with, else
 * `~/.claude`.
 */
export function claudeConfig(ctx: Context): ClaudeConfig {
  const env = fromEnv(ctx);
  if (env) return env;
  const hook = remembered(ctx);
  if (hook) return { dir: hook, source: "hook" };
  return { dir: defaultClaudeConfigDir(ctx), source: "default" };
}

export function claudeSettingsFile(ctx: Context, config: ClaudeConfig = claudeConfig(ctx)): string {
  return filePath(ctx).join(config.dir, "settings.json");
}

/** Tempa's Claude Code plugin in a config folder's plugin cache. */
export function tempaPluginCached(ctx: Context, dir: string): boolean {
  return existsSync(filePath(ctx).join(dir, "plugins", "cache", "devleaps", "tempa"));
}

/** Other config folders in the home directory (`~/.claude-work`) that hold Tempa's plugin. */
function otherConfigDirs(ctx: Context): string[] {
  let names: string[];
  try {
    names = readdirSync(ctx.home);
  } catch {
    return [];
  }
  const path = filePath(ctx);
  return names
    .filter((n) => n.startsWith(".claude") && n !== ".claude" && !n.endsWith(".json"))
    .map((n) => path.join(ctx.home, n))
    .filter((dir) => tempaPluginCached(ctx, dir))
    .sort();
}

/**
 * For tempa doctor: like claudeConfig, and where nothing names a folder and `~/.claude` has no Tempa plugin, the one
 * other `~/.claude*` folder that has it.
 */
export function claudeConfigForChecks(ctx: Context): ClaudeConfig {
  const config = claudeConfig(ctx);
  if (config.source !== "default" || tempaPluginCached(ctx, config.dir)) return config;
  const others = otherConfigDirs(ctx);
  return others.length === 1 && others[0] ? { dir: others[0], source: "found" } : config;
}

/** The environment for a `claude` command that must read `config`, where this process's own would not. */
export function claudeExecEnv(
  ctx: Context,
  config: ClaudeConfig,
): Record<string, string | undefined> | undefined {
  if (config.source !== "hook" && config.source !== "found") return undefined;
  return { ...ctx.env, CLAUDE_CONFIG_DIR: config.dir };
}

/**
 * Inside Claude Code's SessionStart hook: remember the config folder Claude Code runs with, for commands started
 * from a terminal without CLAUDE_CONFIG_DIR. The plugin's own folder tells it where the variable was scrubbed.
 * Best effort.
 */
export function rememberClaudeConfig(ctx: Context): void {
  const pluginRoot = ctx.env.CLAUDE_CODE_PLUGIN_CACHE_DIR ? undefined : ctx.env.CLAUDE_PLUGIN_ROOT;
  const dir = fromEnv(ctx)?.dir ?? (pluginRoot ? configDirOfPlugin(pluginRoot) : undefined);
  try {
    if (!dir || dir === defaultClaudeConfigDir(ctx)) rmSync(rememberedPath(ctx), { force: true });
    else if (remembered(ctx) !== dir) writeFileAtomic(rememberedPath(ctx), `${dir}\n`, { dirMode: 0o700 });
  } catch {
    // not worth failing a session for
  }
}
