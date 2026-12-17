// tempa setup (TEMPA-138): which coding harnesses are on this machine, what Tempa supports in each, and the
// commands that install the right plugin. Detection is read-only: a binary on the PATH or the harness's config
// directory. One login (per endpoint and tenant, in ~/.tempa) serves every harness.
import { existsSync, readdirSync } from "node:fs";
import { join } from "node:path";

import { claudeConfig, claudeExecEnv, claudeSettingsFile } from "./claude-config.js";
import type { Context } from "./context.js";
import type { ExecFn } from "./doctor.js";
import { onPath, readJsonLenient } from "./fsutil.js";
import type { HarnessDescriptor, HarnessId } from "./harness/adapter.js";
import { CAPABILITIES } from "./harness/adapter.js";
import { codexHome } from "./harness/codex.js";
import { HARNESSES } from "./harness/registry.js";

export const PLUGIN_ID = "tempa@devleaps";

/**
 * The plugin repositories that carry their own `devleaps` marketplace (TEMPA-171; PLUGIN_SPECS in
 * client/plugins/build.ts, a test keeps them in step). Codex, Gemini CLI and Antigravity still install from
 * Devleaps/tempa's release branches.
 */
export const CLAUDE_CODE_PLUGIN_REPO = "Devleaps/tempa-claude-code";
export const COPILOT_PLUGIN_REPO = "Devleaps/tempa-copilot";

interface HarnessInstall {
  /** The harness's command on the PATH. */
  binary: string;
  /** Its config directory: an override from the environment, or a folder in the home directory. */
  configDir(ctx: Context): string;
  /** The commands that install Tempa's plugin; empty while the harness is planned. */
  install: string[][];
  /** The commands when the harness's command is not on the PATH but its config folder is (an app without a CLI). */
  installWithoutBinary?(ctx: Context): string[][];
  /** What the developer does after the commands, where the harness has no command for it. */
  next?: string;
  /** Whether Tempa's plugin is installed and enabled; undefined when it cannot tell. */
  pluginInstalled(ctx: Context, exec: ExecFn): Promise<boolean | undefined>;
}

const home = (ctx: Context, envVar: string, folder: string) => ctx.env[envVar] || join(ctx.home, folder);

export const copilotHome = (ctx: Context) => home(ctx, "COPILOT_HOME", ".copilot");

/** Where `copilot plugin install tempa@devleaps` puts the plugin (docs/install.md#github-copilot). */
export const copilotPluginDir = (ctx: Context) =>
  join(copilotHome(ctx), "installed-plugins", "devleaps", "tempa");

/**
 * The newest installed version of the Codex plugin: Codex keeps one folder per version in
 * `~/.codex/plugins/cache/<marketplace>/<plugin>/<version>/` (docs/install.md#codex). Undefined when none is.
 */
export function codexPluginDir(ctx: Context): string | undefined {
  const dir = join(codexHome(ctx), "plugins", "cache", "devleaps", "tempa");
  let versions: string[];
  try {
    versions = readdirSync(dir);
  } catch {
    return undefined;
  }
  const installed = versions
    .filter((v) => existsSync(join(dir, v, "bin", "tempa-launch")))
    .sort((a, b) => a.localeCompare(b, "en", { numeric: true }));
  const newest = installed.at(-1);
  return newest === undefined ? undefined : join(dir, newest);
}

/** The Gemini CLI's home: `~/.gemini`. */
export const geminiHome = (ctx: Context) => join(ctx.home, ".gemini");

/** Where `gemini extensions install` puts Tempa's extension: a copy, named after its manifest's `name`. */
export const geminiExtensionDir = (ctx: Context) => join(geminiHome(ctx), "extensions", "tempa");

/** The Gemini extension's release branch (PLUGIN_SPECS in client/plugins/build.ts). */
export const GEMINI_RELEASE_BRANCH = "plugin-release-gemini-cli";

export const GEMINI_INSTALL = [
  "gemini",
  "extensions",
  "install",
  "https://github.com/Devleaps/tempa",
  "--ref",
  GEMINI_RELEASE_BRANCH,
  "--consent",
] as const;

/**
 * Antigravity's config folder, which the CLI, the App and the IDE all read: `~/.gemini/config`, or under
 * `GEMINI_HOME`, which moves the whole folder (TEMPA-176 spike; unverified, TEMPA-185).
 */
export const antigravityConfigDir = (ctx: Context) => join(home(ctx, "GEMINI_HOME", ".gemini"), "config");

/** Where `agy plugin install` puts Tempa's plugin: a read-only copy, named after its manifest's `name`. */
export const antigravityPluginDir = (ctx: Context) => join(antigravityConfigDir(ctx), "plugins", "tempa");

/** The Antigravity plugin's release branch (PLUGIN_SPECS in client/plugins/build.ts). */
export const ANTIGRAVITY_RELEASE_BRANCH = "plugin-release-antigravity";

export const ANTIGRAVITY_INSTALL = [
  "agy",
  "plugin",
  "install",
  `https://github.com/Devleaps/tempa/tree/${ANTIGRAVITY_RELEASE_BRANCH}`,
] as const;

async function claudePluginInstalled(ctx: Context, exec: ExecFn): Promise<boolean | undefined> {
  const config = claudeConfig(ctx);
  const env = claudeExecEnv(ctx, config);
  const list = await exec("claude", ["plugin", "list", "--json"], {
    timeoutMs: 20_000,
    ...(env ? { env } : {}),
  });
  if (list.code === 0) {
    try {
      const plugin = (JSON.parse(list.stdout) as { id: string; enabled?: boolean }[]).find(
        (p) => p.id === PLUGIN_ID,
      );
      return Boolean(plugin?.enabled);
    } catch {
      // fall back to the settings file
    }
  }
  const settings = readJsonLenient<{ enabledPlugins?: Record<string, boolean> }>(
    claudeSettingsFile(ctx, config),
  );
  return settings?.enabledPlugins?.[PLUGIN_ID];
}

export const INSTALLS: Record<HarnessId, HarnessInstall> = {
  "claude-code": {
    binary: "claude",
    configDir: (ctx) => claudeConfig(ctx).dir,
    install: [
      ["claude", "plugin", "marketplace", "add", CLAUDE_CODE_PLUGIN_REPO],
      ["claude", "plugin", "install", PLUGIN_ID],
    ],
    pluginInstalled: claudePluginInstalled,
  },
  copilot: {
    binary: "copilot",
    configDir: copilotHome,
    install: [
      ["copilot", "plugin", "marketplace", "add", COPILOT_PLUGIN_REPO],
      ["copilot", "plugin", "install", PLUGIN_ID],
    ],
    pluginInstalled: async (ctx) => existsSync(join(copilotPluginDir(ctx), "bin", "tempa-launch")),
  },
  codex: {
    binary: "codex",
    configDir: codexHome,
    // `codex plugin add` installs without the /plugins screen (Codex CLI 0.157, TEMPA-149).
    install: [
      ["codex", "plugin", "marketplace", "add", "Devleaps/tempa"],
      ["codex", "plugin", "add", PLUGIN_ID],
    ],
    // Hooks that are not managed run only once trusted (TEMPA-145).
    next: "then trust Tempa's hooks in Codex: /hooks",
    pluginInstalled: async (ctx) => codexPluginDir(ctx) !== undefined,
  },
  "gemini-cli": {
    binary: "gemini",
    configDir: geminiHome,
    // From the release branch, by git clone (TEMPA-151). --consent: `tempa setup --yes` cannot answer Gemini's
    // prompts (the install's own, and whether to clone when the repo has no GitHub release by that name).
    install: [[...GEMINI_INSTALL]],
    pluginInstalled: async (ctx) => existsSync(join(geminiExtensionDir(ctx), "gemini-extension.json")),
  },
  antigravity: {
    binary: "agy",
    configDir: antigravityConfigDir,
    // A GitHub subpath with the release branch (TEMPA-177). The App installs the same folder; its marketplace does
    // not list Tempa.
    install: [[...ANTIGRAVITY_INSTALL]],
    // Without `agy` (the App or the IDE alone): the release branch cloned into the plugins folder they read (TEMPA-184).
    installWithoutBinary: (ctx) => [
      [
        "git",
        "clone",
        "--branch",
        ANTIGRAVITY_RELEASE_BRANCH,
        "--depth",
        "1",
        "https://github.com/Devleaps/tempa.git",
        antigravityPluginDir(ctx),
      ],
    ],
    pluginInstalled: async (ctx) => existsSync(join(antigravityPluginDir(ctx), "plugin.json")),
  },
};

export { onPath };

export interface DetectedHarness {
  descriptor: HarnessDescriptor;
  /** The binary on the PATH, if any. */
  binary?: string;
  /** The config directory, if it exists. */
  configDir?: string;
  found: boolean;
  /** Undefined for a harness that is not found, not supported or whose plugin is not released (nothing to look for). */
  plugin?: boolean;
  install: string[][];
  /** What the developer does after the install commands, if anything. */
  next?: string;
}

/** Every harness Tempa knows, and whether it is on this machine. Read-only. */
export async function detectHarnesses(ctx: Context, exec: ExecFn): Promise<DetectedHarness[]> {
  const detected: DetectedHarness[] = [];
  for (const { descriptor } of Object.values(HARNESSES)) {
    const spec = INSTALLS[descriptor.id];
    const binary = onPath(ctx.env, spec.binary);
    const dir = spec.configDir(ctx);
    const configDir = existsSync(dir) ? dir : undefined;
    const found = Boolean(binary || configDir);
    const supported = descriptor.support === "supported";
    const released = supported && spec.install.length > 0;
    const install = !binary && spec.installWithoutBinary ? spec.installWithoutBinary(ctx) : spec.install;
    detected.push({
      descriptor,
      ...(binary ? { binary } : {}),
      ...(configDir ? { configDir } : {}),
      found,
      ...(found && released ? { plugin: (await spec.pluginInstalled(ctx, exec)) ?? false } : {}),
      install: supported ? install : [],
      ...(supported && spec.next ? { next: spec.next } : {}),
    });
  }
  return detected;
}

/** What Tempa can carry into a harness, in one line, from its capability matrix. */
export function supportLine(d: HarnessDescriptor): string {
  if (d.support === "planned") {
    return `planned (${d.epic}): no Tempa plugin for ${d.name} yet, so its tool calls are not guarded`;
  }
  const levels = CAPABILITIES.map((c) => d.capabilities[c]);
  const native = levels.filter((s) => s.level === "native").length;
  const gaps = CAPABILITIES.flatMap((c) => {
    const s = d.capabilities[c];
    if (s.level === "degraded") return [`${c} degraded (${s.rule})`];
    if (s.level === "none") return [`${c} advisory`];
    return [];
  });
  const failMode = { closed: "fail closed", open: "fail open", "open-on-timeout": "fail open on a timeout" };
  return (
    `supported: ${native} of ${CAPABILITIES.length} capabilities native` +
    (gaps.length ? `, ${gaps.join(", ")}` : "") +
    `; hooks ${failMode[d.failMode]}`
  );
}

export const shellLine = (argv: string[]) => argv.join(" ");

/**
 * The install commands per harness as JSON for the control plane, whose first-run checklist shows them
 * (TEMPA-106). Committed as api/tempa_api/harness_setup.json; a test keeps the file in line with INSTALLS.
 * `install_path` names today's path: `public` since TEMPA-110 made the Claude Code and Copilot plugin repositories
 * public (before, `private-plugin-repos`), and the checklist follows.
 */
export function setupCommandsJson(): string {
  const body = {
    $comment:
      "Generated from client/src/setup.ts (INSTALLS). Do not edit: run " +
      "`TEMPA_WRITE_HARNESSES=1 pnpm --filter @devleaps/tempa test setup` (docs/onboarding.md).",
    install_path: "public",
    harnesses: (Object.keys(INSTALLS) as HarnessId[]).map((id) => ({
      id,
      name: HARNESSES[id].descriptor.name,
      support: HARNESSES[id].descriptor.support,
      commands: INSTALLS[id].install.map(shellLine),
      next: INSTALLS[id].next ?? null,
    })),
  };
  return `${JSON.stringify(body, null, 2)}\n`;
}

/** The report `tempa setup` prints, one block per harness. */
export function setupReport(detected: DetectedHarness[]): string[] {
  const lines: string[] = [];
  for (const h of detected) {
    const d = h.descriptor;
    const where = [h.binary, h.configDir].filter(Boolean).join(", ");
    lines.push(`${d.name} (${d.id}): ${h.found ? `found (${where})` : "not found"}`);
    if (!h.found) continue;
    lines.push(`  Tempa: ${supportLine(d)}`);
    if (h.plugin === undefined) {
      if (d.support === "supported") lines.push(`  Plugin: not released yet (${d.epic})`);
      continue;
    }
    if (h.plugin) {
      lines.push(`  Plugin: ${PLUGIN_ID} installed`);
    } else {
      lines.push(`  Plugin: not installed; to install it:`);
      for (const argv of h.install) lines.push(`    ${shellLine(argv)}`);
      if (h.next) lines.push(`    ${h.next}`);
    }
  }
  return lines;
}

/** The plugins `tempa setup --yes` installs: found, supported, not installed yet. */
export function pendingInstalls(detected: DetectedHarness[]): DetectedHarness[] {
  return detected.filter((h) => h.found && h.plugin === false && h.install.length > 0);
}
