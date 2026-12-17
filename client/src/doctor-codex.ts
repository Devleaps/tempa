// tempa doctor's checks of what Codex itself decides (TEMPA-195): whether it trusts Tempa's hooks, and what its
// `[mcp_servers.tempa]` runs. Codex keeps both in its config.toml; the parsing is pure.
import { accessSync, closeSync, constants, openSync, readFileSync, readSync, realpathSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "./context.js";
import type { CheckResult } from "./doctor.js";
import { onPath } from "./fsutil.js";
import { codexHome } from "./harness/codex.js";
import { CODEX_CONFIG, CODEX_HOOK_EVENTS, CODEX_USER_HOOKS, tomlStringValue } from "./render/codex.js";
import { MANAGED_MARKER } from "./render/plan.js";

const KEY = String.raw`("(?:[^"\\]|\\.)*"|'[^']*')`;
const TRUST_TABLE = new RegExp(String.raw`^\[\s*hooks\s*\.\s*state\s*\.\s*${KEY}\s*\]`);
const STATE_TABLE = /^\[\s*hooks\s*\.\s*state\s*\]/;
const INLINE_TRUST = new RegExp(String.raw`^${KEY}\s*=\s*\{.*\btrusted_hash\s*=`);

/**
 * The hook keys Codex has a `trusted_hash` for: `[hooks.state."<key>"]` tables (the form `/hooks` writes, Codex CLI
 * 0.157.1), or inline tables under `[hooks.state]`.
 */
export function trustedHookKeys(configToml: string): Set<string> {
  const keys = new Set<string>();
  let table: string | "state" | undefined;
  for (const line of configToml.split("\n").map((l) => l.trim())) {
    if (line.startsWith("[")) {
      const key = TRUST_TABLE.exec(line)?.[1];
      table = key ? tomlStringValue(key) : STATE_TABLE.test(line) ? "state" : undefined;
      continue;
    }
    if (table === "state") {
      const key = INLINE_TRUST.exec(line)?.[1];
      if (key) keys.add(tomlStringValue(key));
    } else if (table && /^trusted_hash\s*=\s*["']/.test(line)) keys.add(table);
  }
  return keys;
}

/** Codex's event names in its trust keys: `PreToolUse` is `pre_tool_use`. */
export const snakeEvent = (event: string) => event.replace(/(?<!^)([A-Z])/g, "_$1").toLowerCase();

/**
 * Codex's trust key for each of Tempa's hooks in one hooks file: `<source>:<event>:<group>:<handler>`, where the
 * source is `tempa@devleaps:hooks/hooks.json` for the plugin and the hooks file's absolute path for the user-level
 * hooks (TEMPA-149). Tempa writes one group with one handler per event.
 */
export const trustKeys = (source: string) =>
  CODEX_HOOK_EVENTS.map(([event]) => ({
    event: snakeEvent(event),
    key: `${source}:${snakeEvent(event)}:0:0`,
  }));

function readText(path: string): string {
  try {
    return readFileSync(path, "utf8");
  } catch {
    return "";
  }
}

function realpath(path: string): string {
  try {
    return realpathSync(path);
  } catch {
    return path;
  }
}

/**
 * Whether Codex trusts Tempa's hooks (TEMPA-195): it runs no hook until the developer trusts it in `/hooks`. Only the
 * entries are checked: the hash is Codex's own hash of a hook's declaration, and Codex asks again by itself once a
 * declaration no longer matches its trusted hash.
 */
export function codexHookTrustCheck(ctx: Context, pluginInstalled: boolean): CheckResult {
  const name = "Codex hook trust";
  const userHooks = join(ctx.home, CODEX_USER_HOOKS);
  const sets = [
    ...(pluginInstalled
      ? [{ what: "the plugin's hooks", sources: ["tempa@devleaps:hooks/hooks.json"] }]
      : []),
    ...(readText(userHooks).includes(MANAGED_MARKER)
      ? [{ what: `~/${CODEX_USER_HOOKS}`, sources: [...new Set([userHooks, realpath(userHooks)])] }]
      : []),
  ];
  if (!sets.length) return { name, status: "pass", detail: "Codex has no Tempa hooks to trust yet" };
  const trusted = trustedHookKeys(readText(join(codexHome(ctx), "config.toml")));
  const untrusted = sets.map((set) => ({
    what: set.what,
    events: trustKeys(set.sources[0] as string)
      .filter((_, i) => !set.sources.some((s) => trusted.has(trustKeys(s)[i]?.key ?? "")))
      .map((k) => k.event),
  }));
  const missing = untrusted.filter((u) => u.events.length);
  if (!missing.length)
    return { name, status: "pass", detail: `Codex trusts ${sets.map((s) => s.what).join(" and ")}` };
  const guarded = untrusted.some((u) => !u.events.includes("pre_tool_use"));
  return {
    name,
    status: guarded ? "warn" : "fail",
    detail: `Codex does not run what it has not trusted: ${missing
      .map((m) => `${m.what} (${m.events.length === CODEX_HOOK_EVENTS.length ? "all" : m.events.join(", ")})`)
      .join("; ")}${guarded ? "" : ", so no Tempa guardrail runs in Codex"}`,
    fix: "In Codex, run /hooks and trust Tempa's hooks",
  };
}

/** `command` of `[mcp_servers.tempa]` in a Codex config, if there is one. */
export function mcpServerCommand(configToml: string): string | undefined {
  const lines = configToml.split("\n").map((l) => l.trim());
  const start = lines.findIndex((l) => /^\[\s*mcp_servers\s*\.\s*(tempa|"tempa"|'tempa')\s*\]/.test(l));
  if (start === -1) return undefined;
  for (const line of lines.slice(start + 1)) {
    if (line.startsWith("[")) return undefined;
    const value = new RegExp(String.raw`^command\s*=\s*${KEY}`).exec(line)?.[1];
    if (value) return tomlStringValue(value);
  }
  return undefined;
}

/** The first bytes of a file (a command may be the standalone binary). */
function head(path: string): string {
  let fd: number | undefined;
  try {
    fd = openSync(path, "r");
    const buf = Buffer.alloc(256);
    return buf.toString("utf8", 0, readSync(fd, buf, 0, buf.length, 0));
  } catch {
    return "";
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

function executable(path: string): boolean {
  try {
    accessSync(path, constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

/**
 * What Codex runs for Tempa's MCP server (TEMPA-195). Codex reports a server that exits at once (an older tempa that
 * does not know `mcp --harness codex`) as a failed handshake and offers no Tempa tools.
 */
export function codexMcpCheck(ctx: Context): CheckResult {
  const name = "Codex MCP server";
  const fix = "tempa sync --harness codex in a repo (a Codex session start does the same)";
  const command = mcpServerCommand(readText(join(ctx.home, CODEX_CONFIG)));
  if (!command)
    return {
      name,
      status: "warn",
      detail: `~/${CODEX_CONFIG} has no [mcp_servers.tempa], so Codex offers no Tempa tools`,
      fix,
    };
  const path = /[\\/]/.test(command) ? command : onPath(ctx.env, command);
  if (!path || !executable(path))
    return {
      name,
      status: "fail",
      detail: `${command} is missing, so Codex cannot start Tempa's MCP server`,
      fix,
    };
  if (head(path).split("\n")[1]?.startsWith("# Installed by /tempa:install-cli"))
    return {
      name,
      status: "warn",
      detail: `${command} runs whichever plugin's CLI ran last, which may not know mcp --harness codex`,
      fix,
    };
  return { name, status: "pass", detail: `runs ${command}` };
}
