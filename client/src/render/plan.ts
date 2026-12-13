// The harness-neutral renderer interface (TEMPA-126). A renderer turns the signed profile into a RenderPlan:
// files and settings edits, each at the repo or the user level. apply.ts executes any plan the same way for
// every harness. Pure: no I/O here. See docs/harnesses.md#rendering.
import { createHash } from "node:crypto";

import type { Harness, Profile } from "../generated/index.js";

/** Every file and block Tempa writes carries this text; apply treats a file with it as Tempa's. */
export const MANAGED_MARKER = "tempa: managed by Tempa";

export type AssetKind = "standard" | "skill" | "command" | "agent";

/**
 * What a rendered file is: a profile asset, the harness's telemetry settings (TEMPA-165), or its permission rules
 * in the harness's own format (Codex's execpolicy rules, TEMPA-143), its hooks, or what starts its MCP server
 * (Codex, TEMPA-195).
 */
export type FileKind = AssetKind | "telemetry" | "permissions" | "hooks" | "mcp";

/**
 * Where a file or settings edit lands. `repo`: the working tree, always kept out of git through
 * `.git/info/exclude`. `user`: the developer's home directory (for example `~/.codex/config.toml`).
 */
export type RenderTarget = "repo" | "user";

export interface PlannedFile {
  /** POSIX path relative to the target's root. */
  path: string;
  content: string;
  kind: FileKind;
  /** The profile asset the file comes from. */
  asset: string;
  /** Default `repo`. */
  target?: RenderTarget;
  /** File mode, for example 0o755 for a script; default 0o644. */
  mode?: number;
}

/** A list in a JSON settings file, by key path (`["permissions", "allow"]`). */
export interface JsonList {
  key: string[];
  entries: string[];
}

/** An object in a JSON settings file, by key path (`["env"]`), and the keys Tempa sets in it. */
export interface JsonValues {
  key: string[];
  values: Record<string, unknown>;
}

/**
 * Tempa's part of a JSON settings file the developer shares with Tempa. Entries Tempa adds to `lists` and
 * keys it sets in `values` are Tempa's: a later render removes only those when the profile drops them, and
 * everything else in the file stays as the developer left it.
 */
export interface JsonSettingsMerge {
  format: "json";
  path: string;
  target?: RenderTarget;
  /** What the edit is, for messages ("permission rules"). */
  what?: string;
  lists?: JsonList[];
  values?: JsonValues[];
}

/**
 * A block of lines Tempa owns in a text settings file (TOML, YAML, ini), between `<comment> >>> tempa` and
 * `<comment> <<< tempa` markers. The rest of the file is left alone; an empty `text` removes the block. In TOML
 * the block must start with a table header (`[mcp_servers.tempa]`) so its keys never join the table above it.
 */
export interface BlockSettingsMerge {
  format: "block";
  path: string;
  target?: RenderTarget;
  what?: string;
  /** The file's line comment, `#` for TOML and YAML. */
  comment: string;
  text: string;
}

export type SettingsMerge = JsonSettingsMerge | BlockSettingsMerge;

export interface RenderPlan {
  harness: Harness;
  profileVersion: string;
  files: PlannedFile[];
  settings: SettingsMerge[];
  /** Assets that could not be rendered, with the reason. */
  skipped: { asset: string; reason: string }[];
  /**
   * Repo paths this harness rendered before that another harness's render owns now (Codex's `.agents/skills`, which
   * Antigravity reads too, TEMPA-180): dropped from this harness's manifest without being deleted.
   */
  handedOver?: string[];
}

/** What a renderer may need besides the profile. Claude Code needs only `userContentOn`. */
export interface RenderEnvironment {
  /**
   * Claude Code's content capture variables (`OTEL_LOG_USER_PROMPTS`, ...) that the user settings switch on for
   * every repo (#590); the render switches them off in a repo whose profile does not opt in.
   */
  userContentOn?: readonly string[];
  /** This tempa CLI as a command line (absolute paths when known), for scripts that call it back. */
  cli?: string;
  /** The same as an executable and its first arguments, for settings that take no shell command line. */
  cliArgv?: string[];
  /**
   * A stable `tempa` command for Codex's MCP server, if there is one it may run (TEMPA-146, TEMPA-195): the command a
   * lock-down's `requirements.toml` MCP identity names, or else the `tempa` on the PATH when it is this CLI.
   */
  tempaPath?: string;
  /** `TEMPA_HOME` when it is not `~/.tempa`, for scripts a harness starts without the developer's environment. */
  tempaHome?: string;
  /** The home directory, for settings that must name a user-level file by its absolute path (TEMPA-145). */
  home?: string;
  /** How Codex's user-level hooks are trusted (TEMPA-145, `codex_hook_trust` in ~/.tempa/config.json). */
  codexHookTrust?: "once" | "per-release";
  /**
   * The repo paths Claude Code's render owns (its manifest), so another harness that reads them too does not get
   * the same asset twice (TEMPA-161).
   */
  claudeCodeFiles?: readonly string[];
  /**
   * The text of the repo's committed `AGENTS.md`, when it has one (TEMPA-144). Codex's render cannot overwrite it,
   * so it writes `AGENTS.override.md` with this text followed by Tempa's standards.
   */
  committedAgentsMd?: string;
  /**
   * The repo paths Codex's render owns (its manifest): Gemini reads `.agents/skills` and, through
   * `context.fileName`, maybe `AGENTS.md`, so it does not get them twice (TEMPA-154).
   */
  codexFiles?: readonly string[];
  /**
   * The repo paths the Gemini CLI's render owns (its manifest): Antigravity reads its `GEMINI.md` (or `AGENTS.md`),
   * so it does not get the standards twice (TEMPA-180).
   */
  geminiFiles?: readonly string[];
  /** The context file names the Gemini CLI reads in this repo (`context.fileName`; default `GEMINI.md`). */
  geminiContextFileNames?: readonly string[];
  /** Repo paths among the ones a renderer asked about that git tracks, which Tempa must not write (TEMPA-154). */
  committedFiles?: readonly string[];
  /** Telemetry settings to render into the harness's config (OTEL endpoint and resource attributes). */
  telemetry?: {
    /** OTLP base URL from discovery. */
    endpoint: string;
    deviceId: string;
    /** Command that prints the OTLP auth headers (`tempa otel-headers`). */
    headersHelper?: string;
  };
}

/** One per harness: the profile as that harness's files and settings. Pure and deterministic. */
export interface Renderer {
  id: Harness;
  plan(profile: Profile, env?: RenderEnvironment): RenderPlan;
}

export function sha256(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

/**
 * The header every rendered file carries. Markdown gets an HTML comment; pass the file's line comment
 * (`#`) for TOML, YAML or scripts.
 */
export function header(profileVersion: string, contentHash: string, comment?: string): string {
  const text = `${MANAGED_MARKER}, profile ${profileVersion}, content ${contentHash}. tempa sync overwrites changes.`;
  return comment ? `${comment} ${text}` : `<!-- ${text} -->`;
}

export function targetOf(item: { target?: RenderTarget }): RenderTarget {
  return item.target ?? "repo";
}
