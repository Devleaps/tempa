// `tempa profile [--repo PATH|URL] [--json] [--offline]` (TEMPA-258): what the developer's agent gets in a repo
// and why, from the same signed profile the hooks use (strict mode's root rule included), cached when offline.
import { existsSync } from "node:fs";
import { resolve } from "node:path";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import { repoKey } from "../cache.js";
import type { Context } from "../context.js";
import type { ProfileView } from "../profile-view.js";
import { describeProfile, profileJson } from "../profile-view.js";
import { normalizeRemote } from "../repo.js";
import type { RepoContext } from "../sync.js";
import { NoProfileError, repoContext, syncProfile } from "../sync.js";

const TIMEOUT_MS = 10_000;

/** `--repo`: a folder (its git remote), or a git remote for a repo that is not checked out here. */
export function profileRepo(ctx: Context, value: string | undefined): RepoContext {
  if (value === undefined) return repoContext(ctx.cwd);
  const dir = resolve(ctx.cwd, value);
  if (existsSync(dir)) return repoContext(dir);
  const repo = normalizeRemote(value);
  if (!repo) throw new UsageError(`--repo: not a folder or a git remote: ${value}`);
  return { dir: ctx.cwd, remote: value, repo, key: repoKey(repo) };
}

export async function profile(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["repo", "json", "offline"]);
  const repo = profileRepo(ctx, stringOption(args, "repo"));
  const offline = args.options.offline === true;
  const result = await syncProfile(ctx, repo, { offline, timeoutMs: TIMEOUT_MS }).catch((err: unknown) => {
    if (err instanceof NoProfileError)
      throw new NoProfileError(
        `${err.message}. Run 'tempa sync' in the repo when the control plane is reachable.`,
      );
    throw err;
  });
  const view: ProfileView = {
    profile: result.profile,
    repo: repo.repo,
    git: repo.git !== undefined,
    matchedBy: result.meta.matched_by,
    fetchedAt: result.meta.fetched_at,
    source: result.source,
    ...(result.remoteError ? { remoteError: result.remoteError } : {}),
    ...(result.tenant ? { tenant: result.tenant } : {}),
    now: ctx.now(),
  };
  if (args.options.json === true) ctx.io.stdout(JSON.stringify(profileJson(view), null, 2));
  else for (const line of describeProfile(view)) ctx.io.stdout(line);
  if (result.remoteError) ctx.io.stderr(`tempa: no fresh profile: ${result.remoteError.message}`);
  return 0;
}
