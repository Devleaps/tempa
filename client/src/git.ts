// What Tempa needs to know about the git checkout around a directory.
import { execFileSync } from "node:child_process";
import { realpathSync } from "node:fs";
import { resolve } from "node:path";

export interface GitInfo {
  /** Top of the working tree. */
  root: string;
  /** This worktree's git dir (per worktree; the manifest lives here). */
  gitDir: string;
  /** `info/exclude` as git resolves it (shared between worktrees). */
  excludePath: string;
  /** Where Tempa keeps the list of files it rendered into this working tree. */
  manifestPath: string;
  /** Raw URL of `origin`, else of the first remote; null without remotes. */
  remote: string | null;
  remoteName: string | null;
}

const GIT_TIMEOUT_MS = 5000;

let hookEndBy: number | undefined;

/**
 * The running hook's deadline (#592), epoch ms; undefined outside a hook. Git runs synchronously, so no timer can
 * stop a slow call while it runs: each call is cut off at the deadline instead.
 */
export function setGitDeadline(endBy: number | undefined): void {
  hookEndBy = endBy;
}

function gitTimeout(): number {
  if (hookEndBy === undefined) return GIT_TIMEOUT_MS;
  return Math.max(1, Math.min(GIT_TIMEOUT_MS, hookEndBy - Date.now()));
}

function git(cwd: string, args: string[]): string | undefined {
  try {
    return execFileSync("git", ["-C", cwd, ...args], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
      timeout: gitTimeout(),
      env: { ...process.env, GIT_OPTIONAL_LOCKS: "0" },
    });
  } catch {
    return undefined;
  }
}

/** Pick `origin`, else the first remote in config order. `lines` are `remote.<name>.url <url>`. */
export function pickRemote(lines: string[]): { name: string; url: string } | null {
  const remotes: { name: string; url: string }[] = [];
  for (const line of lines) {
    const m = /^remote\.(.+)\.url\s+(.+)$/.exec(line.trim());
    if (m && !remotes.some((r) => r.name === m[1]))
      remotes.push({ name: m[1] as string, url: m[2] as string });
  }
  return remotes.find((r) => r.name === "origin") ?? remotes[0] ?? null;
}

/** Git facts for `cwd`, or undefined outside a working tree (or without git). */
export function gitInfo(dir: string): GitInfo | undefined {
  let cwd = dir;
  try {
    cwd = realpathSync(dir); // git prints real paths; resolve relative ones against the same base
  } catch {
    return undefined;
  }
  const out = git(cwd, [
    "rev-parse",
    "--show-toplevel",
    "--absolute-git-dir",
    "--git-path",
    "info/exclude",
    "--git-path",
    "tempa-manifest.json",
  ]);
  const lines = out?.split("\n").filter(Boolean);
  if (!lines || lines.length < 4) return undefined;
  const [root, gitDir, exclude, manifest] = lines as [string, string, string, string];
  const remotes = git(cwd, ["config", "--get-regexp", "^remote\\..*\\.url$"]);
  const remote = pickRemote(remotes?.split("\n") ?? []);
  return {
    root,
    gitDir,
    excludePath: resolve(cwd, exclude),
    manifestPath: resolve(cwd, manifest),
    remote: remote?.url ?? null,
    remoteName: remote?.name ?? null,
  };
}

/** The checked-out branch; null when HEAD is detached, undefined outside a working tree. */
export function currentBranch(dir: string): string | null | undefined {
  const out = git(dir, ["rev-parse", "--abbrev-ref", "HEAD"])?.trim();
  if (!out) return undefined;
  return out === "HEAD" ? null : out;
}

/** The subset of `paths` (relative to root) that git tracks. */
export function trackedPaths(root: string, paths: string[]): Set<string> {
  if (!paths.length) return new Set();
  const out = git(root, ["ls-files", "-z", "--", ...paths]);
  return new Set((out ?? "").split("\0").filter(Boolean));
}
