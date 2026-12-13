// Antigravity's surfaces (TEMPA-184): the `agy` CLI, the Antigravity App, the standalone IDE and the editor
// extensions all read plugins from `~/.gemini/config/plugins/`, but Antigravity's hooks reference lists plugin hooks
// as "CLI only", while hooks in `~/.gemini/config/hooks.json` run in every surface (the TEMPA-176 spike). So where the
// App or the IDE is installed, `tempa setup` adds a `tempa` group to that file with the plugin's own hook lines,
// pointed at the installed plugin's launcher; Tempa's hook claims each event once (TEMPA-178), so the plugin's and
// the user-level hooks give one answer per event. Which surfaces really run plugin hooks is checked in TEMPA-185.
import { existsSync, readFileSync } from "node:fs";
import { join, relative, sep } from "node:path";

import type { Context } from "./context.js";
import type { CheckResult, ExecFn } from "./doctor.js";
import { onPath, writeFileAtomic } from "./fsutil.js";
import { antigravityHookRecords } from "./hook/antigravity-hooks.js";
import { antigravityConfigDir, antigravityPluginDir } from "./setup.js";

/** The user-level group's name in `~/.gemini/config/hooks.json`, as the plugin's group is named. */
export const ANTIGRAVITY_USER_GROUP = "tempa";

/** How the plugin's hook lines start: its launcher, relative to the plugin's folder. */
const PLUGIN_LAUNCH = "node ./bin/tempa-launch.mjs ";

/** A path the hook line cannot carry as it is: some surfaces run the line without a shell, so nothing is quoted. */
const NEEDS_QUOTING = /[\s"'`$&|;<>()*?!%^]/;

export interface AntigravitySurfaces {
  /** `agy` on the PATH. */
  cli?: string;
  /** The Antigravity App. */
  app?: string;
  /** The standalone IDE's data folder. */
  ide?: string;
}

type Raw = Record<string, unknown>;
const isObject = (value: unknown): value is Raw =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/**
 * Where the App is installed (antigravity.google/download; unverified per OS, TEMPA-185). `TEMPA_ANTIGRAVITY_APP`
 * names it instead (an unusual install, or a test that must not see this machine's App); empty: none.
 */
export function antigravityAppPaths(ctx: Context, platform: NodeJS.Platform = process.platform): string[] {
  const named = ctx.env.TEMPA_ANTIGRAVITY_APP;
  if (named !== undefined) return named ? [named] : [];
  if (platform === "darwin")
    return ["/Applications/Antigravity.app", join(ctx.home, "Applications", "Antigravity.app")];
  if (platform === "win32") {
    const local = ctx.env.LOCALAPPDATA || join(ctx.home, "AppData", "Local");
    return [join(local, "Programs", "Antigravity", "Antigravity.exe")];
  }
  return [];
}

/** Which Antigravity surfaces are on this machine. Read-only. */
export function detectAntigravitySurfaces(
  ctx: Context,
  platform: NodeJS.Platform = process.platform,
): AntigravitySurfaces {
  const cli = onPath(ctx.env, "agy", platform);
  // On Linux the App is a tarball run from where it was unpacked: found when `antigravity` is on the PATH.
  const app =
    antigravityAppPaths(ctx, platform).find((p) => existsSync(p)) ??
    (ctx.env.TEMPA_ANTIGRAVITY_APP === undefined ? onPath(ctx.env, "antigravity", platform) : undefined);
  const ide = join(ctx.env.GEMINI_HOME || join(ctx.home, ".gemini"), "antigravity-ide");
  return {
    ...(cli ? { cli } : {}),
    ...(app ? { app } : {}),
    ...(existsSync(ide) ? { ide } : {}),
  };
}

/** Whether a surface that may not run plugin hooks is installed: the App or the IDE. */
export const needsUserHooks = (s: AntigravitySurfaces): boolean => s.app !== undefined || s.ide !== undefined;

export const antigravityUserHooksPath = (ctx: Context) => join(antigravityConfigDir(ctx), "hooks.json");

/**
 * The launcher in the user-level hook line: the installed plugin's, by its absolute path (in the OS's own form, so
 * with backslashes on Windows). A path that would need quoting (a space in the home folder) is given relative to
 * `~/.gemini/config`, the folder user-level hooks run in (unverified outside the CLI, TEMPA-185).
 */
export function antigravityUserLauncher(ctx: Context): string {
  const launcher = join(antigravityPluginDir(ctx), "bin", "tempa-launch.mjs");
  if (!NEEDS_QUOTING.test(launcher)) return launcher;
  return `./${relative(antigravityConfigDir(ctx), launcher).split(sep).join("/")}`;
}

/**
 * The user-level group from the plugin's own `hooks.json`: the same events, matchers, timeouts and arguments, with
 * the launcher at `launcher`. Undefined when the plugin's hooks are not in the shape Tempa ships.
 */
export function antigravityUserGroup(pluginHooks: unknown, launcher: string): Raw | undefined {
  const group = isObject(pluginHooks) ? pluginHooks[ANTIGRAVITY_USER_GROUP] : undefined;
  if (!isObject(group)) return undefined;
  let ok = true;
  const text = JSON.stringify(group, (key, value: unknown) => {
    if (key !== "command") return value;
    if (typeof value !== "string" || !value.startsWith(PLUGIN_LAUNCH)) {
      ok = false;
      return value;
    }
    return `node ${launcher} ${value.slice(PLUGIN_LAUNCH.length)}`;
  });
  return ok ? (JSON.parse(text) as Raw) : undefined;
}

function readJson(path: string): { value?: unknown; invalid?: true } {
  let text: string;
  try {
    text = readFileSync(path, "utf8");
  } catch {
    return {};
  }
  if (!text.trim()) return {};
  try {
    return { value: JSON.parse(text) as unknown };
  } catch {
    return { invalid: true };
  }
}

export type UserHooksState =
  /** The plugin is not installed, or its hooks are not Tempa's shape: nothing to point the group at. */
  | "no-plugin"
  /** `~/.gemini/config/hooks.json` is not a JSON object: Tempa leaves it alone. */
  | "invalid"
  | "missing"
  /** The group differs from the installed plugin's hook lines (an update, or an edit). */
  | "stale"
  | "current";

interface Planned {
  state: UserHooksState;
  /** The file with Tempa's group in place, where it can be written. */
  file?: Raw;
}

function plan(ctx: Context): Planned {
  const plugin = readJson(join(antigravityPluginDir(ctx), "hooks.json")).value;
  const wanted = antigravityUserGroup(plugin, antigravityUserLauncher(ctx));
  if (!wanted) return { state: "no-plugin" };
  const current = readJson(antigravityUserHooksPath(ctx));
  if (current.invalid || (current.value !== undefined && !isObject(current.value)))
    return { state: "invalid" };
  const file: Raw = isObject(current.value) ? { ...current.value } : {};
  const existing = file[ANTIGRAVITY_USER_GROUP];
  // A developer who switched the group off in a UI keeps it off.
  const enabled = isObject(existing) && "enabled" in existing ? { enabled: existing.enabled } : {};
  const group = { ...enabled, ...wanted };
  file[ANTIGRAVITY_USER_GROUP] = group;
  if (existing === undefined) return { state: "missing", file };
  return { state: JSON.stringify(existing) === JSON.stringify(group) ? "current" : "stale", file };
}

/** The state of Tempa's user-level group, for setup and doctor. Read-only. */
export const antigravityUserHooksState = (ctx: Context): UserHooksState => plan(ctx).state;

/**
 * Writes Tempa's `tempa` group into `~/.gemini/config/hooks.json`, a JSON merge Tempa owns: only that key changes,
 * every other group stays as the developer left it. Writes nothing when it is current, when the file is not a JSON
 * object, or when there is no plugin to point it at. Returns the state it found.
 */
export function writeAntigravityUserHooks(ctx: Context): UserHooksState {
  const { state, file } = plan(ctx);
  if ((state === "missing" || state === "stale") && file)
    writeFileAtomic(antigravityUserHooksPath(ctx), `${JSON.stringify(file, null, 2)}\n`);
  return state;
}

/** What `tempa setup` says about Antigravity's surfaces and its user-level hooks. */
export function antigravitySetupLines(surfaces: AntigravitySurfaces, state: UserHooksState): string[] {
  const found = [
    surfaces.cli ? `CLI (${surfaces.cli})` : undefined,
    surfaces.app ? `App (${surfaces.app})` : undefined,
    surfaces.ide ? `IDE (${surfaces.ide})` : undefined,
  ].filter(Boolean);
  const lines = [`  Surfaces: ${found.length ? found.join(", ") : "none found besides the config folder"}`];
  if (!needsUserHooks(surfaces)) {
    lines.push("  User-level hooks: not needed (the CLI runs the plugin's hooks)");
    return lines;
  }
  const said: Record<UserHooksState, string> = {
    "no-plugin": "added once the plugin is installed",
    invalid:
      "~/.gemini/config/hooks.json is not a JSON object, so Tempa leaves it alone; fix it and run tempa setup again",
    missing: "to add (the App and the IDE may not run plugin hooks)",
    stale: "to update to the installed plugin's hook lines",
    current: "in place",
  };
  lines.push(`  User-level hooks: ${said[state]}`);
  return lines;
}

/** The record's hook: the plugin's (its folder), the user-level group's (`~/.gemini/config`), or another. */
function hookSource(ctx: Context, cwd: string): "plugin" | "user-level" | "other" {
  const inside = (dir: string) => {
    const r = relative(dir, cwd);
    return r === "" || (!r.startsWith("..") && !r.includes(":"));
  };
  if (inside(antigravityPluginDir(ctx))) return "plugin";
  if (inside(antigravityConfigDir(ctx))) return "user-level";
  return "other";
}

/** `tempa doctor`: which surfaces are installed, Tempa's user-level group, and which of Tempa's hooks have fired. */
export async function antigravitySurfaceChecks(ctx: Context, exec: ExecFn): Promise<CheckResult[]> {
  const surfaces = detectAntigravitySurfaces(ctx);
  let cli = "CLI not found";
  if (surfaces.cli) {
    const version = await exec(surfaces.cli, ["--version"], { timeoutMs: 5_000 });
    cli = `CLI ${version.code === 0 ? version.stdout.trim() || "agy" : "agy (no version)"} (${surfaces.cli})`;
  }
  const results: CheckResult[] = [
    {
      name: "Antigravity surfaces",
      status: "pass",
      detail: [
        cli,
        surfaces.app ? `App (${surfaces.app})` : "App not found",
        surfaces.ide ? `IDE (${surfaces.ide})` : "IDE not found",
      ].join("; "),
    },
  ];
  const state = antigravityUserHooksState(ctx);
  const name = "Antigravity user-level hooks";
  const file = "~/.gemini/config/hooks.json";
  if (!needsUserHooks(surfaces) && state !== "stale")
    results.push({ name, status: "pass", detail: "not needed: the CLI runs the plugin's hooks" });
  else if (state === "current") results.push({ name, status: "pass", detail: `Tempa's group in ${file}` });
  else if (state === "invalid")
    results.push({
      name,
      status: "warn",
      detail: `${file} is not a JSON object, so Tempa left it alone`,
      fix: `fix ${file}, then tempa setup --yes --harness antigravity`,
    });
  else if (state !== "no-plugin")
    results.push({
      name,
      status: "warn",
      detail:
        state === "stale"
          ? `Tempa's group in ${file} differs from the installed plugin's hook lines`
          : `no Tempa group in ${file}: the App and the IDE may run no Tempa hooks`,
      fix: "tempa setup --yes --harness antigravity",
    });
  results.push(firedCheck(ctx));
  return results;
}

function firedCheck(ctx: Context): CheckResult {
  const name = "Antigravity hooks fired";
  const records = antigravityHookRecords(ctx);
  if (!records.length)
    return {
      name,
      status: "warn",
      detail: "no Tempa hook has fired in Antigravity yet",
      fix: "start a conversation; if none fires, check that hooks are on (/hooks in the CLI, the App's settings)",
    };
  const latest = (source: string) => records.find((r) => hookSource(ctx, r.cwd) === source);
  const plugin = latest("plugin");
  const user = latest("user-level");
  const other = latest("other");
  const say = (label: string, r: (typeof records)[number] | undefined) =>
    r ? `${label}: last session start ${r.at} (conversation ${r.session})` : `${label}: never`;
  return {
    name,
    status: "pass",
    detail: [
      say("the plugin's hooks", plugin),
      say("the user-level group", user),
      ...(other ? [say(`hooks in ${other.cwd}`, other)] : []),
    ].join("; "),
  };
}
