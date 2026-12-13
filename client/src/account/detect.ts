// Gathering the account signals (TEMPA-132) and keeping the device's account state in ~/.tempa: the last seen
// account kind and the training attestation. Reads only documented, non-secret sources: an allow-listed set
// of environment variables (the secret ones only for presence), `claude auth status` (its authMethod) and
// Claude Code's managed settings file (two login keys). Never a credential store or a token.
import { execFile } from "node:child_process";
import { readFileSync, rmSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../context.js";
import { readJsonLenient, writeJsonAtomic } from "../fsutil.js";
import { VERSION } from "../version.js";
import type { AccountClassification, AuthMethod, ManagedLogin } from "./kind.js";
import {
  CLOUD_ENV,
  SECRET_ENV,
  classifyAccount,
  isAccountKind,
  managedSettingsPath,
  parseAuthStatus,
  parseManagedLogin,
} from "./kind.js";
import type { Attestation } from "./policy.js";

/** Tempa's own switches the detection reads (tests and unusual installs). */
export const SKIP_AUTH_STATUS_ENV = "TEMPA_SKIP_CLAUDE_AUTH_STATUS";
export const MANAGED_SETTINGS_ENV = "TEMPA_CLAUDE_MANAGED_SETTINGS";

const AUTH_STATUS_TIMEOUT_MS = 1500;

export interface DetectDeps {
  /** stdout of `claude auth status`, or null when it could not run. */
  authStatus?: () => Promise<string | null>;
  readFile?: (path: string) => string;
}

/** The account variables, with every secret replaced by "1" when set: its value never leaves `env`. */
export function accountEnv(env: Record<string, string | undefined>): Record<string, string | undefined> {
  const out: Record<string, string | undefined> = {};
  for (const name of CLOUD_ENV) out[name] = env[name];
  for (const name of SECRET_ENV) out[name] = env[name] ? "1" : undefined;
  return out;
}

function runAuthStatus(): Promise<string | null> {
  return new Promise((resolve) => {
    try {
      // Exit code 1 means "not logged in" and still prints the JSON.
      execFile("claude", ["auth", "status"], { timeout: AUTH_STATUS_TIMEOUT_MS }, (_err, stdout) =>
        resolve(typeof stdout === "string" && stdout.trim() ? stdout : null),
      );
    } catch {
      resolve(null);
    }
  });
}

async function authMethod(ctx: Context, deps: DetectDeps): Promise<AuthMethod | null> {
  if (ctx.env[SKIP_AUTH_STATUS_ENV]) return null;
  const stdout = await (deps.authStatus ?? runAuthStatus)().catch(() => null);
  return stdout ? parseAuthStatus(stdout) : null;
}

function managedLogin(ctx: Context, deps: DetectDeps): ManagedLogin | null {
  const path = ctx.env[MANAGED_SETTINGS_ENV] ?? managedSettingsPath(ctx.platform);
  try {
    return parseManagedLogin((deps.readFile ?? ((p: string) => readFileSync(p, "utf8")))(path));
  } catch {
    return null; // no managed settings file: nothing pinned
  }
}

/** Classify this session's account for `harness`. */
export async function detectAccount(
  ctx: Context,
  harness: string,
  deps: DetectDeps = {},
): Promise<AccountClassification> {
  if (harness !== "claude-code")
    return classifyAccount({ harness, env: {}, authMethod: null, managed: null });
  return classifyAccount({
    harness,
    env: accountEnv(ctx.env),
    authMethod: await authMethod(ctx, deps),
    managed: managedLogin(ctx, deps),
  });
}

// --- device state ------------------------------------------------------------------------------------------

export interface SeenAccount extends AccountClassification {
  at: string;
}

function accountPath(ctx: Context): string {
  return join(ctx.tempaHome, "account.json");
}

function attestationPath(ctx: Context): string {
  return join(ctx.tempaHome, "attestation.json");
}

/** Remember the kind of the last session, for the heartbeat. */
export function rememberAccount(ctx: Context, account: AccountClassification): void {
  try {
    writeJsonAtomic(
      accountPath(ctx),
      { kind: account.kind, signal: account.signal, at: new Date(ctx.now()).toISOString() },
      { dirMode: 0o700 },
    );
  } catch {
    // best effort: the next session tries again
  }
}

export function lastAccount(ctx: Context): SeenAccount | null {
  const seen = readJsonLenient<Partial<SeenAccount>>(accountPath(ctx));
  if (!seen || !isAccountKind(seen.kind) || typeof seen.signal !== "string" || typeof seen.at !== "string")
    return null;
  return seen as SeenAccount;
}

export function readAttestation(ctx: Context): Attestation | null {
  const value = readJsonLenient<Partial<Attestation>>(attestationPath(ctx));
  if (!value || value.no_training !== true || typeof value.attested_at !== "string") return null;
  return { no_training: true, attested_at: value.attested_at, cli_version: String(value.cli_version ?? "") };
}

export function writeAttestation(ctx: Context): Attestation {
  const attestation: Attestation = {
    no_training: true,
    attested_at: new Date(ctx.now()).toISOString(),
    cli_version: VERSION,
  };
  writeJsonAtomic(attestationPath(ctx), attestation, { dirMode: 0o700, mode: 0o600 });
  return attestation;
}

/** Withdraw the attestation; true when there was one. */
export function clearAttestation(ctx: Context): boolean {
  const had = readAttestation(ctx) !== null;
  rmSync(attestationPath(ctx), { force: true });
  return had;
}
