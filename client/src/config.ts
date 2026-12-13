// Which control plane to talk to, and the user's local settings.
import { join } from "node:path";

import type { Context } from "./context.js";
import { readJsonFile, writeJsonAtomic } from "./fsutil.js";

export const DEFAULT_ENDPOINT = "https://tempa.devleaps.nl";

/** The public docs (TEMPA-104), which every hint links to; the files in docs/ are not public (TEMPA-116). */
export const DOCS_URL = `${DEFAULT_ENDPOINT}/docs`;

/** A public docs page, for example `docsLink("install", "github-copilot")`. */
export function docsLink(page: string, anchor?: string): string {
  return `${DOCS_URL}/${page}${anchor ? `#${anchor}` : ""}`;
}

export interface TempaConfig {
  /** Base URL of the control plane; discovery lives at `<endpoint>/.well-known/tempa.json`. */
  endpoint?: string;
  /** Budget for one remote decision in the PreToolUse hook. */
  decide_timeout_ms?: number;
  /**
   * Codex's user-level hooks (TEMPA-145): `once` runs a script whose path never changes, so the hooks are trusted
   * once; `per-release` runs the CLI directly, so Codex asks to trust them again after every Tempa release.
   */
  codex_hook_trust?: "once" | "per-release";
}

export type EndpointSource = "managed" | "flag" | "user-config" | "default";

export interface ResolvedEndpoint {
  endpoint: string;
  source: EndpointSource;
  /** Set when a flag was given but the managed file pins another endpoint. */
  ignoredFlag?: string;
}

export function userConfigPath(ctx: Context): string {
  return join(ctx.tempaHome, "config.json");
}

export class ConfigError extends Error {}

function readConfig(path: string): TempaConfig | undefined {
  try {
    return readJsonFile<TempaConfig>(path);
  } catch (err) {
    throw new ConfigError(`Cannot read ${path}: ${(err as Error).message}`);
  }
}

export function readUserConfig(ctx: Context): TempaConfig {
  return readConfig(userConfigPath(ctx)) ?? {};
}

export function readManagedConfig(ctx: Context): TempaConfig {
  return readConfig(ctx.managedConfigPath) ?? {};
}

export function writeUserConfig(ctx: Context, config: TempaConfig): void {
  writeJsonAtomic(userConfigPath(ctx), config, { mode: 0o600, dirMode: 0o700 });
}

export function normalizeEndpoint(value: string): string {
  const trimmed = value.trim().replace(/\/+$/, "");
  let url: URL;
  try {
    url = new URL(trimmed);
  } catch {
    throw new ConfigError(`Not a valid endpoint URL: ${value}`);
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") {
    throw new ConfigError(`The endpoint must be an http(s) URL: ${value}`);
  }
  if (url.protocol === "http:" && !["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) {
    throw new ConfigError(`Use https for a remote endpoint: ${value}`);
  }
  return trimmed;
}

/** MDM-managed file > --endpoint flag > ~/.tempa/config.json > the default, Tempa's SaaS host. */
export function resolveEndpoint(ctx: Context, flag?: string): ResolvedEndpoint {
  const managed = readManagedConfig(ctx).endpoint;
  if (managed) {
    const endpoint = normalizeEndpoint(managed);
    const ignored = flag && normalizeEndpoint(flag) !== endpoint ? flag : undefined;
    return { endpoint, source: "managed", ...(ignored ? { ignoredFlag: ignored } : {}) };
  }
  if (flag) return { endpoint: normalizeEndpoint(flag), source: "flag" };
  const user = readUserConfig(ctx).endpoint;
  if (user) return { endpoint: normalizeEndpoint(user), source: "user-config" };
  return { endpoint: DEFAULT_ENDPOINT, source: "default" };
}

export const SOURCE_LABEL: Record<EndpointSource, string> = {
  managed: "managed by your organisation",
  flag: "--endpoint",
  "user-config": "~/.tempa/config.json",
  default: "default",
};
