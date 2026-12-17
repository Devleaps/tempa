import { existsSync, readFileSync, realpathSync } from "node:fs";
import { join } from "node:path";

import { readUserConfig } from "../config.js";
import type { Context } from "../context.js";
import { onPath, readJsonLenient } from "../fsutil.js";
import type { GitInfo } from "../git.js";
import { trackedPaths } from "../git.js";
import type { Harness, Profile } from "../generated/index.js";
import type { RepoContext } from "../sync.js";
import { cliCommand, userContentVariables } from "../telemetry/claude-settings.js";
import type { RenderReport, UserRoot } from "./apply.js";
import { applyRender, readManifest } from "./apply.js";
import { claudeCodeRenderer } from "./claude-code.js";
import { mcpIdentityCommand } from "./codex.js";
import { GEMINI_MD, GEMINI_PROJECT_SETTINGS, TEMPA_MD } from "./gemini.js";
import type { RenderEnvironment, Renderer } from "./plan.js";

export type { RenderReport } from "./apply.js";

/** What a render needs from the session besides the profile; `user` only for harnesses with user-level files. */
export interface RenderSession {
  env: RenderEnvironment;
  user?: UserRoot;
}

/** Render the profile into the repo's working tree; undefined outside git (nothing is written there). */
export function renderProfile(
  repo: RepoContext,
  profile: Profile,
  now?: () => number,
  renderer: Renderer = claudeCodeRenderer,
  session?: RenderSession,
): RenderReport | undefined {
  if (!repo.git) return undefined;
  // What Claude Code rendered in this repo, which another harness may read too (TEMPA-161).
  const agentsMd = renderer.id === "codex" ? committedAgentsMd(repo.git.root) : undefined;
  const gemini = renderer.id === "gemini-cli" ? geminiRepo(repo.git, session?.env.home) : undefined;
  const antigravity = renderer.id === "antigravity" ? antigravityRepo(repo.git) : undefined;
  const env = session && {
    ...session.env,
    claudeCodeFiles: Object.keys(readManifest(repo.git, "claude-code")?.files ?? {}),
    ...(agentsMd !== undefined ? { committedAgentsMd: agentsMd } : {}),
    ...gemini,
    ...antigravity,
  };
  return applyRender(repo.git, renderer.plan(profile, env), {
    ...(now ? { now } : {}),
    ...(session?.user ? { user: session.user } : {}),
  });
}

/** The repo-root `AGENTS.md` when git tracks it (Codex's render works around it, TEMPA-144). */
export function committedAgentsMd(root: string): string | undefined {
  if (!trackedPaths(root, ["AGENTS.md"]).has("AGENTS.md")) return undefined;
  try {
    return readFileSync(join(root, "AGENTS.md"), "utf8");
  } catch {
    return undefined;
  }
}

/** `context.fileName` from a Gemini settings file: a name or a list of names; undefined when it sets none. */
export function contextFileNames(path: string): string[] | undefined {
  const value = readJsonLenient<{ context?: { fileName?: unknown } }>(path)?.context?.fileName;
  if (typeof value === "string" && value) return [value];
  if (Array.isArray(value)) {
    const names = value.filter((n): n is string => typeof n === "string" && n !== "");
    return names.length ? names : undefined;
  }
  return undefined;
}

/**
 * What the Gemini render needs from the repo (TEMPA-154): the context file names Gemini reads (the project's
 * `.gemini/settings.json`, else the user's, else `GEMINI.md`), which of those files and settings git tracks, and
 * what Codex rendered here.
 */
function geminiRepo(git: GitInfo, home: string | undefined): Partial<RenderEnvironment> {
  const names = contextFileNames(join(git.root, GEMINI_PROJECT_SETTINGS)) ??
    (home ? contextFileNames(join(home, ".gemini", "settings.json")) : undefined) ?? [GEMINI_MD];
  const tracked = trackedPaths(git.root, [...names, TEMPA_MD, GEMINI_PROJECT_SETTINGS]);
  return {
    geminiContextFileNames: names,
    committedFiles: [...tracked],
    codexFiles: Object.keys(readManifest(git, "codex")?.files ?? {}),
  };
}

/**
 * What the Antigravity render needs from the repo (TEMPA-180): the files Codex's and Gemini's renders wrote here and
 * that are still on disk, since Antigravity reads their `.agents/skills`, `AGENTS.md` and `GEMINI.md` too.
 */
function antigravityRepo(git: GitInfo): Partial<RenderEnvironment> {
  const present = (harness: "codex" | "gemini-cli") =>
    Object.keys(readManifest(git, harness)?.files ?? {}).filter((p) => existsSync(join(git.root, p)));
  return { codexFiles: present("codex"), geminiFiles: present("gemini-cli") };
}

/** `codex_hook_trust` from ~/.tempa/config.json (TEMPA-145); unset or unreadable: the renderer's default. */
function codexHookTrust(ctx: Context): "once" | "per-release" | undefined {
  try {
    const value = readUserConfig(ctx).codex_hook_trust;
    return value === "once" || value === "per-release" ? value : undefined;
  } catch {
    return undefined;
  }
}

/** Codex's system requirements file (TEMPA-148); `TEMPA_CODEX_REQUIREMENTS` points elsewhere (tests). */
export function codexRequirementsPath(ctx: Context): string {
  if (ctx.env.TEMPA_CODEX_REQUIREMENTS) return ctx.env.TEMPA_CODEX_REQUIREMENTS;
  if (ctx.platform === "win32")
    return join(ctx.env.ProgramData ?? "C:\\ProgramData", "OpenAI", "Codex", "requirements.toml");
  return "/etc/codex/requirements.toml";
}

/**
 * A stable command for Codex's MCP server (TEMPA-195): the one a lock-down's MCP identity allows, else the `tempa` on
 * the PATH when it is this very CLI (an older one, such as the `/tempa:install-cli` wrapper running another plugin's
 * CLI, may not know `mcp --harness codex`). Undefined: the renderer uses its script.
 */
function codexMcpTempa(ctx: Context): string | undefined {
  let requirements = "";
  try {
    requirements = readFileSync(codexRequirementsPath(ctx), "utf8");
  } catch {
    // no lock-down on this machine
  }
  const identity = mcpIdentityCommand(requirements);
  if (identity) return identity;
  const path = onPath(ctx.env, "tempa");
  const self = ctx.runtime?.standalone ? ctx.runtime.node : ctx.runtime?.cli;
  if (!path || !self) return undefined;
  try {
    return realpathSync(path) === realpathSync(self) ? path : undefined;
  } catch {
    return undefined;
  }
}

/**
 * The session for a harness's render: this CLI's command line, and the user-level manifest under the Tempa
 * home. Claude Code renders nothing at the user level (its telemetry env block is written by telemetry/).
 */
export function renderSession(ctx: Context, harness: Harness): RenderSession | undefined {
  // Claude Code has no user-level files to render; only what the user settings switch on machine-wide (#590).
  if (harness === "claude-code") return { env: { userContentOn: userContentVariables(ctx) } };
  const tempaPath = harness === "codex" ? codexMcpTempa(ctx) : undefined;
  const trust = harness === "codex" ? codexHookTrust(ctx) : undefined;
  const tempaHome = ctx.tempaHome !== join(ctx.home, ".tempa") ? ctx.tempaHome : undefined;
  return {
    env: {
      cli: cliCommand(ctx),
      cliArgv: ctx.runtime?.cli ? [ctx.runtime.node, ctx.runtime.cli] : ["tempa"],
      ...(tempaPath ? { tempaPath } : {}),
      home: ctx.home,
      ...(tempaHome ? { tempaHome } : {}),
      ...(trust ? { codexHookTrust: trust } : {}),
    },
    user: { root: ctx.home, manifestPath: join(ctx.tempaHome, `user-manifest-${harness}.json`) },
  };
}

export function describeRender(report: RenderReport): string[] {
  const counts = (
    [
      [report.written.length, "written"],
      [report.removed.length, "removed"],
    ] as const
  )
    .filter(([n]) => n > 0)
    .map(([n, what]) => `${n} ${what}`);
  const lines = [`Files in the repo: ${counts.length ? counts.join(", ") : "up to date"}`];
  if (report.restored.length) lines.push(`Restored edited files: ${report.restored.join(", ")}`);
  if (report.kept.length) lines.push(`Left in place (changed since rendered): ${report.kept.join(", ")}`);
  for (const c of report.conflicts) lines.push(`Skipped ${c.path}: ${c.reason}`);
  return lines;
}
