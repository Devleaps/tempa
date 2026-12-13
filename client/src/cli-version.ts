// The CLI version compatibility policy (TEMPA-114, docs/cli-versions.md): the control plane says when this CLI
// should update, in the X-Tempa-Cli-Update header of profile and heartbeat answers. A notice only: an old CLI
// keeps working, and its hooks fail safe exactly as before.
import { join } from "node:path";

import type { Context } from "./context.js";
import { readJsonLenient, writeJsonAtomic } from "./fsutil.js";
import type { Harness } from "./generated/index.js";
import { VERSION } from "./version.js";

/** Sent on every request: this CLI's version. */
export const CLI_VERSION_HEADER = "x-tempa-cli-version";
/** Sent back when the CLI should update: `outdated; latest=X` or `unsupported; minimum=Y; latest=X`. */
export const CLI_UPDATE_HEADER = "x-tempa-cli-update";

export type CliStatus = "current" | "outdated" | "unsupported" | "unknown";

export interface CliUpdate {
  status: "outdated" | "unsupported";
  minimum?: string;
  latest?: string;
}

type Triple = [number, number, number];

/** `0.2.1`, `v0.2.1` or `0.2.1-rc.1` as numbers; undefined when it is not a version. */
export function parseVersion(value: string | null | undefined): Triple | undefined {
  const m = /^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:[-+][0-9A-Za-z.+-]{0,64})?$/.exec((value ?? "").trim());
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : undefined;
}

function below(a: Triple, b: Triple): boolean {
  for (let i = 0; i < 3; i++) if (a[i] !== b[i]) return (a[i] as number) < (b[i] as number);
  return false;
}

/** A build from a checkout (`0.0.0-dev`): never told to update. */
export function isDevelopment(version: string): boolean {
  return version.trim().startsWith("0.0.0");
}

/** Pure, the same rules as tempa-api's `services/cli_versions.py`. */
export function cliStatus(
  cli: string,
  minimum: string | null | undefined,
  latest: string | null | undefined,
): CliStatus {
  const mine = parseVersion(cli);
  if (!mine || isDevelopment(cli)) return "unknown";
  const low = parseVersion(minimum);
  if (low && below(mine, low)) return "unsupported";
  const newest = parseVersion(latest);
  if (newest && below(mine, newest)) return "outdated";
  return "current";
}

/** The X-Tempa-Cli-Update header; undefined when absent or not understood. */
export function parseUpdateHeader(value: string | null | undefined): CliUpdate | undefined {
  const [head, ...params] = (value ?? "").split(";").map((p) => p.trim());
  if (head !== "outdated" && head !== "unsupported") return undefined;
  const update: CliUpdate = { status: head };
  for (const param of params) {
    const [key, raw] = param.split("=", 2).map((p) => p.trim());
    if ((key === "minimum" || key === "latest") && parseVersion(raw)) update[key] = raw;
  }
  return update;
}

// --- what the control plane last said, per login --------------------------------------------------------

interface Remembered {
  /** The CLI version the answer was about: after an update it no longer applies. */
  cli_version: string;
  checked_at: string;
  update: CliUpdate | null;
}

function storePath(ctx: Context): string {
  return join(ctx.tempaHome, "cache", "cli-update.json");
}

/** One entry per login: a tenant's minimum is its own (TEMPA-066, TEMPA-113). */
export function loginKey(endpoint: string, tenant: string | null | undefined): string {
  return `${endpoint}#${tenant ?? ""}`;
}

/** Remember the answer's X-Tempa-Cli-Update (none: nothing to do). Best effort; writes only on a change. */
export function rememberCliUpdate(ctx: Context, key: string, headers: Headers, version = VERSION): void {
  const update = parseUpdateHeader(headers.get(CLI_UPDATE_HEADER)) ?? null;
  const all = readJsonLenient<Record<string, Remembered>>(storePath(ctx)) ?? {};
  const before = all[key];
  if (before?.cli_version === version && JSON.stringify(before.update) === JSON.stringify(update)) return;
  all[key] = { cli_version: version, checked_at: new Date(ctx.now()).toISOString(), update };
  try {
    writeJsonAtomic(storePath(ctx), all, { dirMode: 0o700 });
  } catch {
    // the next answer says it again
  }
}

/** What the control plane last said about this CLI for the login; undefined when it needs nothing. */
export function rememberedCliUpdate(ctx: Context, key: string, version = VERSION): CliUpdate | undefined {
  const entry = (readJsonLenient<Record<string, Remembered>>(storePath(ctx)) ?? {})[key];
  if (!entry || entry.cli_version !== version) return undefined;
  const status = entry.update?.status;
  return status === "outdated" || status === "unsupported" ? (entry.update ?? undefined) : undefined;
}

// --- telling the developer ------------------------------------------------------------------------------

/** How to update the CLI: it comes with the harness's plugin. */
export function updateCommand(harness: Harness | undefined): string {
  switch (harness) {
    case "copilot":
      return "copilot plugin marketplace update devleaps && copilot plugin update tempa@devleaps";
    case "codex":
      return "codex plugin marketplace upgrade devleaps, then update Tempa from /plugins";
    case "gemini-cli":
      return "gemini extensions update tempa";
    case "antigravity":
      // An update path for a GitHub install is not documented: installing again replaces the folder (TEMPA-185).
      return "agy plugin install https://github.com/Devleaps/tempa/tree/plugin-release-antigravity";
    default:
      return "claude plugin marketplace update devleaps && claude plugin update tempa@devleaps";
  }
}

/** One line for the developer; nothing changes for the session. */
export function updateNotice(update: CliUpdate, harness?: Harness, version = VERSION): string {
  const fix = `update the plugin: ${updateCommand(harness)}`;
  if (update.status === "unsupported") {
    const range = [
      update.minimum ? `minimum ${update.minimum}` : "",
      update.latest ? `latest ${update.latest}` : "",
    ]
      .filter(Boolean)
      .join(", ");
    return `Tempa: this CLI (${version}) is no longer supported by your organisation${range ? ` (${range})` : ""}. It keeps working for now; ${fix}.`;
  }
  return `Tempa: CLI ${update.latest ?? "a newer version"} is available (you have ${version}); ${fix}.`;
}
