// tempa doctor: one line per check, with a one-line fix for anything that is wrong.
import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { extname, join } from "node:path";

import { antigravitySurfaceChecks } from "./antigravity-surfaces.js";
import type { ClaudeConfig } from "./claude-config.js";
import {
  claudeConfigForChecks,
  claudeExecEnv,
  claudeSettingsFile,
  defaultClaudeConfigDir,
  isAbsoluteConfigDir,
} from "./claude-config.js";
import { isExpired, readCachedProfile } from "./cache.js";
import type { CliUpdate } from "./cli-version.js";
import { cliStatus, isDevelopment, loginKey, rememberedCliUpdate, updateCommand } from "./cli-version.js";
import { docsLink, resolveEndpoint } from "./config.js";
import type { Context } from "./context.js";
import { isStandalone } from "./context.js";
import type { Discovery } from "./discovery.js";
import { cachedDiscovery, fetchDiscovery } from "./discovery.js";
import { codexHookTrustCheck, codexMcpCheck } from "./doctor-codex.js";
import { readJsonLenient } from "./fsutil.js";
import type { Harness, Profile, TempaEvent } from "./generated/index.js";
import { CLAUDE_CODE_HOOK, decide, decideTimeoutMs } from "./hook/handler.js";
import { proxyWorkspace } from "./mcp/workspace.js";
import { bashParser } from "./policy/grammar.js";
import { evaluatorFor } from "./policy/engine.js";
import { localEvaluationEnabled } from "./policy/local.js";
import { readModule } from "./policy/modules.js";
import type { GitInfo } from "./git.js";
import { checkDrift } from "./render/apply.js";
import { CODEX_OTEL_SCRIPT, CODEX_USER_HOOKS } from "./render/codex.js";
import { GEMINI_OTEL_SCRIPT } from "./render/gemini.js";
import { MANAGED_MARKER } from "./render/plan.js";
import { COPILOT_OTEL_SCRIPT } from "./render/copilot.js";
import { excludeEntries, excludeEntry } from "./render/local-files.js";
import { cliPathFile, nodePathFile } from "./runtime.js";
import type { DetectedHarness } from "./setup.js";
import {
  CLAUDE_CODE_PLUGIN_REPO,
  PLUGIN_ID,
  antigravityPluginDir,
  codexPluginDir,
  copilotPluginDir,
  detectHarnesses,
  geminiExtensionDir,
  onPath,
  shellLine,
} from "./setup.js";
import { pinnedKeys } from "./key-pins.js";
import { verifyProfile } from "./signature.js";
import { loginStatus } from "./commands/status.js";
import type { RepoContext } from "./sync.js";
import { repoContext, syncIntervalMs } from "./sync.js";
import type { RepoLogin } from "./tenants.js";
import { loginForRepo } from "./tenants.js";
import { telemetryToken } from "./telemetry/token.js";
import { trailEnabled } from "./trail/capture.js";
import { trailCheck } from "./trail/doctor.js";
import { VERSION } from "./version.js";

export type CheckStatus = "pass" | "warn" | "fail";

export interface CheckResult {
  name: string;
  status: CheckStatus;
  detail: string;
  fix?: string;
}

export interface ExecResult {
  code: number | null;
  stdout: string;
  stderr: string;
}

export type ExecFn = (
  command: string,
  args: string[],
  options?: { env?: Record<string, string | undefined>; timeoutMs?: number },
) => Promise<ExecResult>;

export const defaultExec: ExecFn = (command, args, options = {}) =>
  new Promise((resolve) => {
    execFile(
      command,
      args,
      { timeout: options.timeoutMs ?? 10_000, env: options.env ?? process.env, encoding: "utf8" },
      (err, stdout, stderr) => {
        const code = err ? (typeof err.code === "number" ? err.code : null) : 0;
        // A command killed by its timeout, or one that could not start, has empty output: say why.
        const why =
          err && !stderr && !stdout ? (err.killed ? `timed out (${err.message})` : err.message) : "";
        resolve({ code, stdout: String(stdout ?? ""), stderr: String(stderr || why) });
      },
    );
  });

export const MIN_CLAUDE_VERSION = "2.1.295";
export { PLUGIN_ID };

/**
 * What an IDE-started harness on Windows may have: the session's variables (Windows PowerShell needs them),
 * but only Windows' own folders on the PATH, and none of the developer's TEMPA_NODE or TEMPA_CLI.
 */
export function windowsMinimalEnv(env: Record<string, string | undefined>): Record<string, string> {
  const root = env.SystemRoot ?? env.SYSTEMROOT ?? "C:\\Windows";
  const kept = Object.fromEntries(
    Object.entries(env).flatMap(([k, v]) =>
      v === undefined || k.toUpperCase() === "PATH" || /^TEMPA_(NODE|CLI|BINARY)$/i.test(k) ? [] : [[k, v]],
    ),
  );
  return {
    ...kept,
    SystemRoot: root,
    PATH: [`${root}\\System32`, root, `${root}\\System32\\WindowsPowerShell\\v1.0`].join(";"),
  };
}
export const MINIMAL_PATH = "/usr/bin:/bin:/usr/sbin:/sbin";

export function compareVersions(a: string, b: string): number {
  const pa = a.split(".").map(Number);
  const pb = b.split(".").map(Number);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const d = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (d) return Math.sign(d);
  }
  return 0;
}

function readText(path: string): string {
  try {
    return readFileSync(path, "utf8");
  } catch {
    return "";
  }
}

function readLine(path: string): string | undefined {
  return readText(path).trim() || undefined;
}

function ago(ms: number): string {
  const min = Math.round(ms / 60_000);
  if (min < 60) return `${min} min ago`;
  const h = Math.round(min / 60);
  return h < 48 ? `${h} h ago` : `${Math.round(h / 24)} days ago`;
}

interface InstalledPlugin {
  id: string;
  enabled?: boolean;
  installPath?: string;
}

/** Drift and `.git/info/exclude` for one harness's render; Claude Code's names stay as they were. */
function renderedChecks(add: (r: CheckResult) => void, git: GitInfo, harness: Harness): void {
  const names: Partial<Record<Harness, string>> = {
    copilot: "GitHub Copilot",
    codex: "Codex",
    "gemini-cli": "Gemini CLI",
    antigravity: "Antigravity",
  };
  const suffix = names[harness] ? ` (${names[harness]})` : "";
  const sync = harness === "claude-code" ? "tempa sync" : `tempa sync --harness ${harness}`;
  const name = `Rendered files${suffix}`;
  const drift = checkDrift(git, harness);
  if (!drift.manifest) {
    add({ name, status: "warn", detail: "nothing rendered in this repo yet", fix: sync });
    return;
  }
  if (drift.missing.length || drift.modified.length) {
    const parts = [...drift.missing.map((p) => `${p} missing`), ...drift.modified.map((p) => `${p} changed`)];
    add({
      name,
      status: "fail",
      detail: parts.slice(0, 3).join(", ") + (parts.length > 3 ? ` and ${parts.length - 3} more` : ""),
      fix: `${sync} (restores them; put your own rules in files without the tempa- prefix)`,
    });
  } else {
    add({
      name,
      status: "pass",
      detail: `${drift.ok.length} file(s) from profile ${drift.manifest.profile_version}, unchanged`,
    });
  }
  const wanted = drift.manifest.excluded;
  const present = new Set(excludeEntries(readText(git.excludePath), harness));
  const missing = wanted.filter((p) => !present.has(excludeEntry(p)));
  add(
    missing.length
      ? {
          name: `Git exclude${suffix}`,
          status: "fail",
          detail: `${missing.length} rendered path(s) not in ${git.excludePath}`,
          fix: sync,
        }
      : {
          name: `Git exclude${suffix}`,
          status: "pass",
          detail: `${wanted.length} path(s) in .git/info/exclude`,
        },
  );
}

/** Shell start files that may load the Copilot wrapper. */
const SHELL_PROFILES = [
  ".zshrc",
  ".zprofile",
  ".bashrc",
  ".bash_profile",
  ".profile",
  ".config/fish/config.fish",
];

interface TelemetryWrapper {
  /** Shown in the check's name. */
  name: string;
  harness: "copilot" | "codex" | "gemini-cli";
  /** The wrapper, relative to the home directory. */
  script: string;
}

/**
 * Copilot (TEMPA-165) and Codex (TEMPA-147) export telemetry only through the wrapper Tempa renders, which the
 * developer loads from their shell profile once. Tempa never edits a shell profile, so this only checks and explains.
 */
function wrapperTelemetryCheck(ctx: Context, enabled: boolean, w: TelemetryWrapper): CheckResult {
  const name = `Telemetry (${w.name})`;
  if (!enabled) return { name, status: "pass", detail: "turned off by your profile" };
  const fix = `add '. "$HOME/${w.script}"' to your shell profile, then open a new terminal`;
  if (!existsSync(join(ctx.home, w.script)))
    return {
      name,
      status: "warn",
      detail: `~/${w.script} is missing`,
      fix: `tempa sync --harness ${w.harness}`,
    };
  const file = w.script.split("/").pop() as string;
  const loadedFrom = SHELL_PROFILES.find((profile) => readText(join(ctx.home, profile)).includes(file));
  if (!loadedFrom)
    return { name, status: "warn", detail: `no shell profile loads the ${w.harness} wrapper`, fix };
  return { name, status: "pass", detail: `${w.harness} wrapper loaded from ~/${loadedFrom}` };
}

const COPILOT_WRAPPER: TelemetryWrapper = {
  name: "GitHub Copilot",
  harness: "copilot",
  script: COPILOT_OTEL_SCRIPT,
};
const CODEX_WRAPPER: TelemetryWrapper = { name: "Codex", harness: "codex", script: CODEX_OTEL_SCRIPT };
const GEMINI_WRAPPER: TelemetryWrapper = {
  name: "Gemini CLI",
  harness: "gemini-cli",
  script: GEMINI_OTEL_SCRIPT,
};

export interface DoctorDeps {
  exec: ExecFn;
  /** Directory to check rendered files for; default ctx.cwd. */
  repoDir?: string;
}

/**
 * The `tempa` command for the terminal. The plugin runs the CLI it carries, so this is only a warning. On Windows a
 * file without an extension (the Git Bash wrapper, scripts/tempa) is found but PowerShell and cmd do not run it:
 * they need scripts/tempa.cmd.
 */
export function tempaOnPathCheck(
  env: Record<string, string | undefined>,
  platform: NodeJS.Platform,
): CheckResult {
  const name = "tempa on PATH";
  const docs = docsLink("install", "the-cli-in-your-terminal-optional");
  const found = onPath(env, "tempa", platform);
  if (!found)
    return {
      name,
      status: "warn",
      detail: "not found (the Claude Code plugin does not need it)",
      fix: `/tempa:install-cli in Claude Code, or copy the plugin's scripts/tempa to ~/.local/bin (${docs})`,
    };
  if (platform === "win32" && !extname(found))
    return {
      name,
      status: "warn",
      detail: `${found} runs in Git Bash only: PowerShell and cmd need tempa.cmd`,
      fix: `/tempa:install-cli in Claude Code, or copy the plugin's scripts/tempa.cmd next to it (${docs})`,
    };
  return { name, status: "pass", detail: found };
}

function harnessesCheck(harnesses: DetectedHarness[]): CheckResult {
  const found = harnesses.filter((h) => h.found).map((h) => h.descriptor.name);
  return found.length
    ? { name: "Harnesses", status: "pass", detail: `found: ${found.join(", ")}` }
    : {
        name: "Harnesses",
        status: "warn",
        detail: "no coding harness found",
        fix: "Install Claude Code or GitHub Copilot, then run tempa setup",
      };
}

/** The plugin's launcher, run with the PATH an IDE-started harness may have. */
async function launchCheck(
  ctx: Context,
  deps: DoctorDeps,
  name: string,
  launcher: string,
): Promise<CheckResult> {
  const tempaHome = ctx.env.TEMPA_HOME ? { TEMPA_HOME: ctx.env.TEMPA_HOME } : {};
  // Windows (TEMPA-115): the .cmd twin, through cmd.exe, with only Windows' own folders on the PATH.
  const r =
    ctx.platform === "win32"
      ? await deps.exec("cmd.exe", ["/d", "/c", `${launcher}.cmd`, "--version"], {
          env: { ...windowsMinimalEnv(ctx.env), USERPROFILE: ctx.home, HOME: ctx.home, ...tempaHome },
          timeoutMs: 20_000,
        })
      : await deps.exec("/bin/sh", [launcher, "--version"], {
          env: { PATH: MINIMAL_PATH, HOME: ctx.home, ...tempaHome },
          timeoutMs: 10_000,
        });
  return r.code === 0 && r.stdout.trim()
    ? { name, status: "pass", detail: `the plugin starts tempa ${r.stdout.trim()} without your shell's PATH` }
    : {
        name,
        status: "fail",
        detail: (r.stderr || r.stdout).trim().split("\n")[0] ?? "the launcher failed",
        fix: "Run tempa doctor from a terminal where tempa works (it remembers node and tempa for the plugin), or set TEMPA_NODE",
      };
}

/** Which Claude Code config folder the checks read, and why: a terminal may not have the variable Claude Code has. */
function claudeConfigCheck(ctx: Context, config: ClaudeConfig): CheckResult {
  const name = "Claude config";
  const { dir } = config;
  if (config.source === "env" && config.raw !== undefined && !isAbsoluteConfigDir(ctx, config.raw)) {
    return {
      name,
      status: "warn",
      detail: `CLAUDE_CONFIG_DIR is "${config.raw}": Tempa reads ${dir}, Claude Code may read another folder`,
      fix: "Set CLAUDE_CONFIG_DIR to an absolute path (Claude Code does not expand ~)",
    };
  }
  if (config.source === "env") return { name, status: "pass", detail: `${dir} (from CLAUDE_CONFIG_DIR)` };
  if (config.source === "hook") {
    return {
      name,
      status: "pass",
      detail: `${dir}: CLAUDE_CONFIG_DIR is not set in this terminal, but Claude Code's Tempa hook last ran with this folder`,
    };
  }
  if (config.source === "found") {
    return {
      name,
      status: "warn",
      detail: `${dir}: CLAUDE_CONFIG_DIR is not set here and ${defaultClaudeConfigDir(ctx)} has no Tempa plugin, but this folder has`,
      fix: `Set CLAUDE_CONFIG_DIR=${dir} in this terminal (PowerShell: $env:CLAUDE_CONFIG_DIR = "${dir}"), or start Claude Code once so Tempa's hook remembers the folder`,
    };
  }
  return { name, status: "pass", detail: `${dir} (CLAUDE_CONFIG_DIR is not set)` };
}

async function claudeChecks(
  ctx: Context,
  deps: DoctorDeps,
  claudeVersion: string | undefined,
  config: ClaudeConfig,
  enabledPlugins: Record<string, boolean> | undefined,
): Promise<CheckResult[]> {
  const results: CheckResult[] = [];
  const add = (r: CheckResult) => results.push(r);
  if (!claudeVersion) {
    add({
      name: "Claude Code",
      status: "fail",
      detail: "claude not found",
      fix: "Install Claude Code: https://code.claude.com",
    });
  } else if (compareVersions(claudeVersion, MIN_CLAUDE_VERSION) < 0) {
    add({
      name: "Claude Code",
      status: "fail",
      detail: `${claudeVersion} ignores onFailure, so guardrails fail open`,
      fix: `Update Claude Code to ${MIN_CLAUDE_VERSION} or newer (claude update)`,
    });
  } else {
    add({ name: "Claude Code", status: "pass", detail: claudeVersion });
  }
  add(claudeConfigCheck(ctx, config));

  let plugin: InstalledPlugin | undefined;
  if (claudeVersion) {
    const env = claudeExecEnv(ctx, config);
    const list = await deps.exec("claude", ["plugin", "list", "--json"], {
      timeoutMs: 20_000,
      ...(env ? { env } : {}),
    });
    try {
      plugin = (JSON.parse(list.stdout) as InstalledPlugin[]).find((p) => p.id === PLUGIN_ID);
    } catch {
      plugin = undefined;
    }
  }
  const enabledInSettings = enabledPlugins?.[PLUGIN_ID];
  if (plugin?.enabled || (!plugin && enabledInSettings === true)) {
    add({ name: "Plugin", status: "pass", detail: `${PLUGIN_ID} installed and enabled` });
  } else if (plugin || enabledInSettings === false) {
    add({
      name: "Plugin",
      status: "fail",
      detail: `${PLUGIN_ID} is disabled`,
      fix: `claude plugin enable ${PLUGIN_ID}`,
    });
  } else {
    add({
      name: "Plugin",
      status: "fail",
      detail: `${PLUGIN_ID} is not installed`,
      fix: `claude plugin marketplace add ${CLAUDE_CODE_PLUGIN_REPO} && claude plugin install ${PLUGIN_ID}`,
    });
  }

  // The launcher with the PATH an IDE-started Claude Code may have.
  const launcher = plugin?.installPath ? join(plugin.installPath, "bin", "tempa-launch") : undefined;
  if (launcher && existsSync(launcher)) {
    add(await launchCheck(ctx, deps, "Minimal PATH launch", launcher));
  } else {
    const node = readLine(nodePathFile(ctx));
    const cli = readLine(cliPathFile(ctx));
    add(
      node && cli && existsSync(node) && existsSync(cli)
        ? { name: "Minimal PATH launch", status: "pass", detail: `the launcher will use ${node} and ${cli}` }
        : {
            name: "Minimal PATH launch",
            status: "warn",
            detail: "cannot check without the installed plugin, and no remembered node and tempa paths",
            fix: "Run tempa doctor again from the shell you use tempa in",
          },
    );
  }
  return results;
}

/** A harness other than Claude Code that is on this machine: its plugin, or that Tempa does not cover it yet. */
async function otherHarnessChecks(
  ctx: Context,
  deps: DoctorDeps,
  h: DetectedHarness,
): Promise<CheckResult[]> {
  const d = h.descriptor;
  if (d.support === "planned") {
    return [
      {
        name: d.name,
        status: "warn",
        detail: `found, but Tempa does not support ${d.name} yet (${d.epic}): its tool calls are not guarded`,
        fix: "Work under Tempa's guardrails in a supported harness; tempa setup shows what each one covers",
      },
    ];
  }
  if (h.plugin === undefined) {
    return [
      {
        name: d.name,
        status: "warn",
        detail: `found, but Tempa's plugin for ${d.name} is not released yet (${d.epic}): its tool calls are not guarded`,
        fix: "Work under Tempa's guardrails in a harness whose plugin is released; tempa setup shows them",
      },
    ];
  }
  if (!h.plugin) {
    return [
      {
        name: d.name,
        status: "fail",
        detail: `found, but ${PLUGIN_ID} is not installed for it`,
        fix: `tempa setup --yes (runs: ${h.install.map(shellLine).join(" && ")})${h.next ? `, ${h.next}` : ""}`,
      },
    ];
  }
  const results: CheckResult[] = [{ name: d.name, status: "pass", detail: `${PLUGIN_ID} installed` }];
  if (d.id === "copilot") {
    const launcher = join(copilotPluginDir(ctx), "bin", "tempa-launch");
    results.push(await launchCheck(ctx, deps, `${d.name} launch`, launcher));
  }
  const codexDir = d.id === "codex" ? codexPluginDir(ctx) : undefined;
  if (codexDir) {
    results.push(await launchCheck(ctx, deps, `${d.name} launch`, join(codexDir, "bin", "tempa-launch")));
  }
  if (d.id === "codex")
    results.push(codexUserHooksCheck(ctx), codexHookTrustCheck(ctx, !!codexDir), codexMcpCheck(ctx));
  if (d.id === "gemini-cli") {
    // The extension's hooks run bin/tempa-launch.mjs with node, which hands over to this launcher (TEMPA-151).
    const launcher = join(geminiExtensionDir(ctx), "bin", "tempa-launch");
    results.push(await launchCheck(ctx, deps, `${d.name} launch`, launcher));
  }
  if (d.id === "antigravity") {
    // The plugin's hooks run `node ./bin/tempa-launch.mjs` from its folder, which hands over to this (TEMPA-177).
    const launcher = join(antigravityPluginDir(ctx), "bin", "tempa-launch");
    results.push(await launchCheck(ctx, deps, `${d.name} launch`, launcher));
    results.push(antigravityMcpCheck(ctx));
    // The CLI, the App and the IDE; Tempa's user-level group; which of Tempa's hooks fire (TEMPA-184).
    results.push(...(await antigravitySurfaceChecks(ctx, deps.exec)));
  }
  return results;
}

const WORKSPACE_SOURCES = {
  roots: "the MCP roots Antigravity sent",
  hook: "the workspace Tempa's hook saw last",
  cwd: "its working directory",
} as const;

/** Which repo's profile the Antigravity MCP proxy served last, and how it found the repo (TEMPA-181). */
export function antigravityMcpCheck(ctx: Context): CheckResult {
  const name = "Antigravity MCP workspace";
  const used = proxyWorkspace(ctx);
  if (!used) return { name, status: "pass", detail: "the MCP server has not started yet" };
  const detail = `${used.dir}, from ${WORKSPACE_SOURCES[used.source]} (${used.at})`;
  if (used.source !== "cwd") return { name, status: "pass", detail };
  return {
    name,
    status: "warn",
    detail: `${detail}: it may not be the repo you work in`,
    fix: "Start a conversation in the repo's folder, so Tempa's hook records it, then restart the MCP server",
  };
}

/**
 * Codex's user-level hooks (TEMPA-145), which the IDE extension runs since it loads no plugins. Whether Codex trusts
 * them is `codexHookTrustCheck` (TEMPA-195).
 */
function codexUserHooksCheck(ctx: Context): CheckResult {
  const name = "Codex hooks (IDE extension)";
  const text = readText(join(ctx.home, CODEX_USER_HOOKS));
  if (!text)
    return {
      name,
      status: "warn",
      detail: `~/${CODEX_USER_HOOKS} is missing, so the IDE extension runs no Tempa hooks`,
      fix: "tempa sync --harness codex in a repo, then trust Tempa's hooks in Codex's /hooks",
    };
  if (!text.includes(MANAGED_MARKER))
    return {
      name,
      status: "warn",
      detail: `~/${CODEX_USER_HOOKS} is your own, so Tempa left it alone and the IDE extension runs no Tempa hooks`,
      fix: `move your hooks into ~/.codex/config.toml ([hooks]), remove ~/${CODEX_USER_HOOKS}, then tempa sync --harness codex`,
    };
  return {
    name,
    status: "pass",
    detail: `~/${CODEX_USER_HOOKS} is Tempa's (whether Codex trusts it: Codex hook trust)`,
  };
}

/** Whether shell calls are decided on this device (TEMPA-123b): the grammar loads, and so does the module. */
export async function localEvaluationCheck(ctx: Context, profile: Profile): Promise<CheckResult> {
  const name = "Local policies";
  if (!localEvaluationEnabled(ctx, profile))
    return { name, status: "pass", detail: "switched off: /v1/decide decides shell calls" };
  try {
    await bashParser();
  } catch (err) {
    return {
      name,
      status: "fail",
      detail: `the bash grammar does not load: ${(err as Error).message}`,
      fix: `Reinstall the plugin, which carries the CLI (${docsLink("install")})`,
    };
  }
  const wasm = profile.policies.wasm;
  if (!wasm)
    return {
      name,
      status: "pass",
      detail: "the profile has no policy module: /v1/decide decides shell calls",
    };
  const short = wasm.sha256.slice(0, 12);
  const bytes = readModule(ctx, wasm);
  if (!bytes)
    return {
      name,
      status: "warn",
      detail: `policy module ${short} not downloaded yet: shell calls ask /v1/decide`,
      fix: "tempa sync",
    };
  try {
    await evaluatorFor(wasm.sha256, bytes, wasm.abi);
  } catch (err) {
    return {
      name,
      status: "warn",
      detail: `policy module ${short} does not load (${(err as Error).message}): shell calls ask /v1/decide`,
      fix: "Update the CLI; if it persists, tell the platform team",
    };
  }
  return {
    name,
    status: "pass",
    detail: `policy module ${short} (OPA ${wasm.opa}): shell calls are decided here`,
  };
}

/**
 * The CLI against the version policy (TEMPA-114): the installation's minimum and latest from discovery, and
 * what the control plane last said for this repo's tenant (whose minimum may be higher). Pure.
 */
export function cliVersionCheck(
  discovery: Discovery | undefined,
  remembered: CliUpdate | undefined,
  version: string,
): CheckResult {
  const name = "CLI version";
  if (isDevelopment(version)) return { name, status: "pass", detail: `${version}, a development build` };
  const latest = remembered?.latest ?? discovery?.cli?.latest_version ?? undefined;
  const minimum = remembered?.minimum ?? discovery?.cli?.min_version ?? undefined;
  const fromServer = cliStatus(version, minimum, latest);
  const status = remembered?.status === "unsupported" ? "unsupported" : fromServer;
  const range = [minimum ? `minimum ${minimum}` : "", latest ? `latest ${latest}` : ""].filter(Boolean);
  const detail = `${version}${range.length ? ` (${range.join(", ")})` : ""}`;
  const fix = `Update the plugin, which carries the CLI: ${updateCommand("claude-code")} (other harnesses: ${docsLink("install", "updates")})`;
  if (status === "unsupported")
    return {
      name,
      status: "fail",
      detail: `${detail}: no longer supported; it keeps working for now`,
      fix,
    };
  if (status === "outdated")
    return { name, status: "warn", detail: `${detail}: an update is available`, fix };
  return { name, status: "pass", detail: discovery || remembered ? `${detail}, supported` : version };
}

/** The share of the /v1/decide budget above which the doctor warns: a slower moment then runs out of it. */
export const DECIDE_WARN_SHARE = 0.7;

export type DecideProbe = { firstRequestMs: number } & ({ decideMs: number } | { error: string });

/**
 * One harmless decision (a Read of the repo's README) against the control plane, timed. It counts as one
 * /v1/decide call in the tenant's usage, like any hook's.
 */
async function probeDecide(
  ctx: Context,
  repo: RepoContext,
  login: RepoLogin | undefined,
  claudeVersion: string | undefined,
): Promise<{ decideMs: number } | { error: string }> {
  const body: TempaEvent = {
    type: "tool.pre",
    harness: "claude-code",
    harness_version: claudeVersion ?? "unknown",
    session_id: `tempa-doctor-${randomUUID()}`,
    cwd: repo.dir,
    repo: repo.repo,
    timestamp: new Date(ctx.now()).toISOString(),
    tool: { name: "Read", kind: "read", input: { file_path: join(repo.dir, "README.md") } },
  };
  const started = performance.now();
  try {
    await decide(ctx, body, 10_000, login);
    return { decideMs: performance.now() - started };
  } catch (err) {
    return { error: (err as Error).message };
  }
}

/**
 * The control plane's answer time against the hook's /v1/decide budget. A hook pays for a new connection on
 * every call, so the slower of the first request and the decision counts. Past the budget every call the
 * cached profile does not allow offline is asked about (or blocked, when the tenant fails closed). Pure.
 */
export function decisionLatencyCheck(probe: DecideProbe, budgetMs: number): CheckResult {
  const name = "Decision latency";
  const first = Math.round(probe.firstRequestMs);
  const fix =
    `Raise "decide_timeout_ms" in ~/.tempa/config.json (or TEMPA_DECIDE_TIMEOUT_MS), and check for a proxy, ` +
    `VPN or TLS inspection between this device and the control plane`;
  if ("error" in probe) {
    return {
      name,
      status: "warn",
      detail: `/v1/decide did not answer (${probe.error}); hooks use the cached profile's offline rules`,
      fix,
    };
  }
  const slowest = Math.max(probe.firstRequestMs, probe.decideMs);
  const detail =
    `first request ${first} ms (new connection), /v1/decide ${Math.round(probe.decideMs)} ms; ` +
    `a hook waits ${budgetMs} ms`;
  if (slowest >= budgetMs) {
    return { name, status: "fail", detail: `${detail}: hooks fall back to the offline rules`, fix };
  }
  if (slowest >= budgetMs * DECIDE_WARN_SHARE) {
    return { name, status: "warn", detail: `${detail}: close to the limit`, fix };
  }
  return { name, status: "pass", detail };
}

export async function runChecks(ctx: Context, deps: DoctorDeps): Promise<CheckResult[]> {
  const results: CheckResult[] = [];
  const add = (r: CheckResult) => results.push(r);

  // Node and PATH
  const nodeMajor = Number(process.versions.node.split(".")[0]);
  add(
    isStandalone()
      ? {
          name: "Node.js",
          status: "pass",
          detail: `v${process.versions.node}, inside the standalone binary ${process.execPath} (no Node needed)`,
        }
      : nodeMajor >= 20
        ? { name: "Node.js", status: "pass", detail: `v${process.versions.node} (${process.execPath})` }
        : {
            name: "Node.js",
            status: "fail",
            detail: `v${process.versions.node} is too old`,
            fix: "Install Node.js 20 or newer (brew install node, or nvm install 22)",
          },
  );
  add(tempaOnPathCheck(ctx.env, ctx.platform));

  // The coding harnesses on this machine (TEMPA-138). Claude Code is checked when it is installed, or when no
  // other supported harness is (so a machine without any harness still fails here).
  const harnesses = await detectHarnesses(ctx, deps.exec);
  add(harnessesCheck(harnesses));
  const others = harnesses.filter((h) => h.found && h.descriptor.id !== "claude-code");
  const claude = await deps.exec("claude", ["--version"], { timeoutMs: 10_000 });
  const claudeVersion = claude.code === 0 ? /\d+\.\d+\.\d+/.exec(claude.stdout)?.[0] : undefined;
  const claudeInUse = Boolean(claudeVersion) || !others.some((h) => h.descriptor.support === "supported");
  const config = claudeConfigForChecks(ctx);
  const settingsPath = claudeSettingsFile(ctx, config);
  const settings = readJsonLenient<{
    enabledPlugins?: Record<string, boolean>;
    env?: Record<string, string>;
  }>(settingsPath);
  if (claudeInUse) {
    results.push(...(await claudeChecks(ctx, deps, claudeVersion, config, settings?.enabledPlugins)));
  } else {
    add({ name: "Claude Code", status: "pass", detail: "not installed; nothing to check" });
  }
  for (const h of others) results.push(...(await otherHarnessChecks(ctx, deps, h)));

  // Login and the control plane. The login check is the first request to the control plane, on a new
  // connection as every hook's is: its time is what a hook pays before /v1/decide answers.
  const { endpoint } = resolveEndpoint(ctx);
  const loginStarted = performance.now();
  const login = await loginStatus(ctx);
  const firstRequestMs = performance.now() - loginStarted;
  if (login.state === "logged-in") {
    add({
      name: "Login",
      status: "pass",
      detail: `${login.user} on ${endpoint} (device ${login.deviceId}), shared by every harness`,
    });
  } else if (login.state === "unreachable") {
    add({ name: "Login", status: "warn", detail: `${login.user}, not verified: control plane unreachable` });
  } else if (login.state === "suspended") {
    add({
      name: "Login",
      status: "warn",
      detail: `${login.user}: ${login.detail ?? "your organisation is suspended"} Tempa uses the cached profile's offline rules.`,
      fix: "Ask your Tempa administrator; nothing to change on this device",
    });
  } else {
    const detail = login.state === "logged-out" ? "not logged in" : (login.detail ?? login.state);
    add({ name: "Login", status: "fail", detail, fix: "tempa login" });
  }
  let discovery: Discovery | undefined;
  try {
    discovery = await fetchDiscovery(ctx, endpoint, 5000);
    add({ name: "Endpoint", status: "pass", detail: `${endpoint} answers` });
  } catch (err) {
    add({
      name: "Endpoint",
      status: "fail",
      detail: (err as Error).message,
      fix: "Check your network or VPN; the endpoint comes from ~/.tempa/config.json or your organisation",
    });
  }

  // The profile for this directory
  const repo = repoContext(deps.repoDir ?? ctx.cwd);
  const repoLogin = loginForRepo(ctx, repo.key);
  add(
    cliVersionCheck(
      discovery ?? cachedDiscovery(ctx, endpoint)?.document,
      repoLogin ? rememberedCliUpdate(ctx, loginKey(repoLogin.endpoint, repoLogin.tenant)) : undefined,
      VERSION,
    ),
  );
  const cached = readCachedProfile(ctx, repo.key);
  const where = repo.repo ?? (repo.git ? "this repo (no remote)" : "this directory");
  // Strict mode's root rule (TEMPA-290): only the default tenant's top-level rules apply here, by design.
  const rootOnly = repoLogin?.rootOnly === true;
  if (rootOnly) {
    add({
      name: "Tenant",
      status: "warn",
      detail:
        `${where} is not registered in any of your tenants (or in several, and you did not choose); strict ` +
        `mode applies only the top-level rules of ${repoLogin?.tenant} here: no team's, no MCP tools, no telemetry`,
      fix:
        "ask the platform team of its tenant to register it, then run 'tempa sync'; registered in several: " +
        "'tempa sync --tenant <id>' in the repo",
    });
  }
  if (!cached || cached.meta.endpoint !== endpoint) {
    add({ name: "Profile", status: "fail", detail: `no cached profile for ${where}`, fix: "tempa sync" });
  } else {
    // The keys sync verifies with: pinned at login (TEMPA-237), else (a login from before pinning) the cached
    // discovery document's. A device that logged in with pinning has no discovery cache until its next sync.
    const keys = pinnedKeys(ctx, endpoint) ?? cachedDiscovery(ctx, endpoint)?.document.signing_keys ?? [];
    let signatureError: string | undefined;
    try {
      verifyProfile(cached.profile, keys);
    } catch (err) {
      signatureError = (err as Error).message;
    }
    const age = ctx.now() - Date.parse(cached.meta.fetched_at);
    const summary = `${cached.profile.version} for ${cached.profile.node.path}, fetched ${ago(age)}`;
    if (signatureError) {
      add({ name: "Profile", status: "fail", detail: signatureError, fix: "tempa sync" });
    } else if (isExpired(ctx, cached.profile)) {
      add({
        name: "Profile",
        status: "fail",
        detail: `${summary}, expired ${cached.profile.expires_at}`,
        fix: "tempa sync",
      });
    } else if (age > syncIntervalMs(cached.profile) * 4) {
      add({
        name: "Profile",
        status: "warn",
        detail: `${summary}, signed; older than the sync interval`,
        fix: "tempa sync",
      });
    } else {
      add({
        name: "Profile",
        status: "pass",
        detail: `${summary}, signed, valid until ${cached.profile.expires_at}`,
      });
    }
    if (!signatureError && !isExpired(ctx, cached.profile))
      add(await localEvaluationCheck(ctx, cached.profile));
  }
  // Parts that wait on this machine, or were given up, whatever this directory's profile says
  const trail = trailCheck(ctx, trailEnabled(cached?.profile));
  if (trail) add(trail);
  if (login.state === "logged-in") {
    const probe = await probeDecide(ctx, repo, repoLogin, claudeVersion);
    add(
      decisionLatencyCheck(
        { firstRequestMs, ...probe },
        decideTimeoutMs(ctx, CLAUDE_CODE_HOOK.decideTimeoutMs),
      ),
    );
  }

  // Rendered files and .git/info/exclude
  if (!repo.git) {
    add({ name: "Rendered files", status: "pass", detail: "not a git repo: nothing is rendered here" });
  } else {
    renderedChecks(add, repo.git, "claude-code");
    // Copilot's render (TEMPA-162), once a Copilot session or `tempa sync --harness copilot` made one.
    if (checkDrift(repo.git, "copilot").manifest) {
      renderedChecks(add, repo.git, "copilot");
      add(wrapperTelemetryCheck(ctx, cached?.profile.telemetry.enabled ?? true, COPILOT_WRAPPER));
    }
    // Codex's render (TEMPA-144) and its telemetry wrapper (TEMPA-147), likewise.
    if (checkDrift(repo.git, "codex").manifest) {
      renderedChecks(add, repo.git, "codex");
      add(wrapperTelemetryCheck(ctx, cached?.profile.telemetry.enabled ?? true, CODEX_WRAPPER));
    }
    // The Gemini CLI's render (TEMPA-154), likewise.
    if (checkDrift(repo.git, "gemini-cli").manifest) {
      renderedChecks(add, repo.git, "gemini-cli");
      add(wrapperTelemetryCheck(ctx, cached?.profile.telemetry.enabled ?? true, GEMINI_WRAPPER));
    }
    // Antigravity's render (TEMPA-180), likewise; it has no telemetry wrapper (telemetry-from-hook).
    if (checkDrift(repo.git, "antigravity").manifest) renderedChecks(add, repo.git, "antigravity");
  }

  // Telemetry
  const env = settings?.env ?? {};
  const helper = (settings as { otelHeadersHelper?: unknown } | undefined)?.otelHeadersHelper;
  if (!claudeInUse) {
    // Copilot's own telemetry is configured by TEMPA-165; Tempa's hook events reach the control plane anyway.
    add({ name: "Telemetry", status: "pass", detail: "Claude Code is not installed; nothing to check" });
  } else if (cached && !cached.profile.telemetry.enabled) {
    add({ name: "Telemetry", status: "pass", detail: "turned off by your profile" });
  } else if (env.CLAUDE_CODE_ENABLE_TELEMETRY !== "1" || !env.OTEL_EXPORTER_OTLP_ENDPOINT || !helper) {
    add({
      name: "Telemetry",
      status: "fail",
      detail: `the Tempa env block or otelHeadersHelper is missing from ${settingsPath}`,
      fix: "tempa sync (then restart Claude Code)",
    });
  } else if (login.state !== "logged-in") {
    add({
      name: "Telemetry",
      status: "warn",
      detail: `configured for ${env.OTEL_EXPORTER_OTLP_ENDPOINT}, token not checked`,
    });
  } else if (rootOnly) {
    add({
      name: "Telemetry",
      status: "pass",
      detail: "none for this repo: strict mode's root rule sends none",
    });
  } else {
    try {
      await telemetryToken(ctx, repo.remote, { timeoutMs: 5000 });
      add({ name: "Telemetry", status: "pass", detail: `exporting to ${env.OTEL_EXPORTER_OTLP_ENDPOINT}` });
    } catch (err) {
      add({
        name: "Telemetry",
        status: "fail",
        detail: `otelHeadersHelper cannot get a token: ${(err as Error).message}`,
        fix: "tempa login; if it persists, ask the platform team (telemetry tokens may not be configured)",
      });
    }
  }
  return results;
}

const LABEL: Record<CheckStatus, string> = { pass: "[ ok ]", warn: "[warn]", fail: "[FAIL]" };

export function formatResults(results: CheckResult[]): string[] {
  const width = Math.max(...results.map((r) => r.name.length));
  const lines = [`tempa ${VERSION} doctor`, ""];
  for (const r of results) {
    lines.push(`${LABEL[r.status]} ${r.name.padEnd(width)}  ${r.detail}`);
    if (r.fix && r.status !== "pass") lines.push(`       ${" ".repeat(width)}  Fix: ${r.fix}`);
  }
  const failed = results.filter((r) => r.status === "fail").length;
  const warned = results.filter((r) => r.status === "warn").length;
  lines.push(
    "",
    failed
      ? `${failed} check(s) failed, ${warned} warning(s).`
      : `All checks passed${warned ? ` (${warned} warning(s))` : ""}.`,
  );
  return lines;
}
