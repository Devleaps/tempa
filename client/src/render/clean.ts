// `tempa clean` (TEMPA-241): take back what Tempa rendered into a repo, for every harness that rendered there.
// Rendering an empty profile removes exactly what Tempa wrote (files it wrote and nobody changed since, its own
// settings entries); then each harness's block leaves `.git/info/exclude` and its manifest goes. A file the
// developer changed is kept and reported, never deleted.
import { existsSync, rmSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../context.js";
import { readJsonLenient, writeFileAtomic, writeJsonAtomic } from "../fsutil.js";
import type { Harness } from "../generated/index.js";
import type { GitInfo } from "../git.js";
import { gitInfo } from "../git.js";
import { applyRender, checkDrift, readManifest, readText, repoManifestPath } from "./apply.js";
import { excludeEntries, updateExcludeBlock } from "./local-files.js";

export const RENDERING_HARNESSES: readonly Harness[] = [
  "claude-code",
  "codex",
  "gemini-cli",
  "copilot",
  "antigravity",
];

export interface CleanResult {
  harness: Harness;
  removed: string[];
  /** Files the developer changed after Tempa wrote them: left in place. */
  kept: string[];
  /** Settings files Tempa's own entries are taken out of. */
  settings: string[];
}

/** What `tempa clean` takes back in one repo; with `dryRun` nothing is changed. */
export function cleanRepo(git: GitInfo, dryRun: boolean): CleanResult[] {
  const results: CleanResult[] = [];
  for (const harness of RENDERING_HARNESSES) {
    const manifest = readManifest(git, harness);
    const exclude = readText(git.excludePath) ?? "";
    const blocked = excludeEntries(exclude, harness).length > 0;
    if (!manifest && !blocked) continue;
    if (dryRun) {
      const drift = checkDrift(git, harness);
      results.push({
        harness,
        removed: drift.ok,
        kept: [...drift.modified, ...(manifest?.kept ?? [])],
        settings: Object.keys(manifest?.settings ?? {}),
      });
      continue;
    }
    const settings = Object.keys(manifest?.settings ?? {});
    const report = manifest
      ? applyRender(git, { harness, profileVersion: "", files: [], settings: [], skipped: [] })
      : undefined;
    const after = updateExcludeBlock(readText(git.excludePath) ?? "", [], harness);
    if (after !== (readText(git.excludePath) ?? ""))
      writeFileAtomic(git.excludePath, after, { newMode: 0o644 });
    rmSync(repoManifestPath(git, harness), { force: true });
    results.push({ harness, removed: report?.removed ?? [], kept: report?.kept ?? [], settings });
  }
  return results;
}

// --- the repos Tempa rendered into, for `tempa clean --all` ---------------------------------------------------

function renderedPath(ctx: Context): string {
  return join(ctx.tempaHome, "rendered-repos.json");
}

/** Remember a repo Tempa rendered into; best effort. */
export function rememberRenderedRepo(ctx: Context, root: string): void {
  const roots = readJsonLenient<string[]>(renderedPath(ctx)) ?? [];
  if (roots.includes(root)) return;
  try {
    writeJsonAtomic(renderedPath(ctx), [...roots, root].sort(), { mode: 0o600, dirMode: 0o700 });
  } catch {
    // only --all misses it
  }
}

/** The repos Tempa remembers rendering into that are still git repos. */
export function renderedRepos(ctx: Context): GitInfo[] {
  const roots = readJsonLenient<string[]>(renderedPath(ctx)) ?? [];
  return roots.filter((r) => existsSync(r)).flatMap((r) => gitInfo(r) ?? []);
}

/** Forget the remembered repos (after `tempa clean --all`). */
export function forgetRenderedRepos(ctx: Context, dryRun: boolean): void {
  if (!dryRun) rmSync(renderedPath(ctx), { force: true });
}
