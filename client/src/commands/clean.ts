import { existsSync, rmSync } from "node:fs";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import type { Context } from "../context.js";
import { gitInfo } from "../git.js";
import type { CleanResult } from "../render/clean.js";
import { cleanRepo, forgetRenderedRepos, renderedRepos } from "../render/clean.js";
import {
  ownedClaudeSettingsFiles,
  ownsKeys,
  readOwned,
  removeClaudeSettings,
} from "../telemetry/claude-settings.js";

/**
 * `tempa clean [--repo PATH] [--all] [--dry-run]` (TEMPA-241): take back what Tempa rendered into a repo (the
 * current one, or with --all every repo it remembers rendering into), and its blocks in `.git/info/exclude`.
 * --all also takes Tempa's keys out of Claude Code's settings.json (in ~/.claude and each CLAUDE_CONFIG_DIR Tempa
 * wrote to) and removes settings.json.tempa-backup. Files the developer changed are kept and listed. Logging out is
 * separate (`tempa logout`).
 */
export async function clean(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["repo", "all", "dry-run"]);
  const dryRun = args.options["dry-run"] === true;
  const all = args.options.all === true;
  const repoFlag = stringOption(args, "repo");
  if (all && repoFlag) throw new UsageError("tempa clean takes --repo or --all, not both");
  const here = gitInfo(repoFlag ?? ctx.cwd);
  if (!all && !here)
    throw new UsageError(`${repoFlag ?? ctx.cwd} is not a git repo; use --all for every repo`);
  const repos = all ? renderedRepos(ctx) : [];
  if (here && !repos.some((r) => r.root === here.root)) repos.unshift(here);

  const verb = dryRun ? "Would remove" : "Removed";
  let kept = 0;
  for (const git of repos) {
    const results = cleanRepo(git, dryRun);
    if (!results.length) {
      ctx.io.stdout(`${git.root}: nothing from Tempa`);
      continue;
    }
    for (const line of describe(git.root, results, verb)) ctx.io.stdout(line);
    kept += results.reduce((n, r) => n + r.kept.length, 0);
  }
  if (all) machineLevel(ctx, dryRun);
  forgetRenderedRepos(ctx, dryRun || !all);
  if (kept)
    ctx.io.stdout(
      `Kept ${kept} file(s) you changed after Tempa wrote them; delete them yourself if you want.`,
    );
  if (dryRun) ctx.io.stdout("Dry run: nothing was changed.");
  return 0;
}

function describe(root: string, results: CleanResult[], verb: string): string[] {
  const lines = [`${root}:`];
  for (const r of results) {
    lines.push(
      `  ${r.harness}: ${verb.toLowerCase()} ${r.removed.length} file(s) and its .git/info/exclude block`,
    );
    for (const path of r.removed) lines.push(`    - ${path}`);
    for (const path of r.settings) lines.push(`    ~ ${path} (Tempa's entries only)`);
    for (const path of r.kept) lines.push(`    kept (changed by you): ${path}`);
  }
  return lines;
}

/** --all: Tempa's keys in Claude Code's settings.json (each folder Tempa wrote to) and the backups Tempa made. */
function machineLevel(ctx: Context, dryRun: boolean): void {
  const files = ownedClaudeSettingsFiles(ctx);
  const backups = files.map((path) => `${path}.tempa-backup`).filter((backup) => existsSync(backup));
  if (dryRun) {
    for (const path of files.filter((p) => ownsKeys(readOwned(ctx, p)))) {
      ctx.io.stdout(`Would take Tempa's telemetry keys out of ${path}`);
    }
    for (const backup of backups) ctx.io.stdout(`Would remove ${backup}`);
    return;
  }
  for (const path of removeClaudeSettings(ctx)) ctx.io.stdout(`Took Tempa's telemetry keys out of ${path}`);
  for (const backup of backups) {
    rmSync(backup, { force: true });
    ctx.io.stdout(`Removed ${backup}`);
  }
}
