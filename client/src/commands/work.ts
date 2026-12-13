// `tempa work [start <ref> [--title T] | stop | step <step>]`: say which issue or story you work on in this repo
// (TEMPA-033), and which SDLC step it is in, as the MCP `work_step` tool does (TEMPA-034).
import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import type { Context } from "../context.js";
import type { Profile } from "../generated/index.js";
import { currentBranch } from "../git.js";
import type { RepoContext } from "../sync.js";
import { loadVerifiedCache, repoContext } from "../sync.js";
import { flush } from "../telemetry/events.js";
import { repoEndpoint } from "../tenants.js";
import { findInBranch, matchersOf, parseRef } from "../work/references.js";
import { knownStep, parseStep, stepLabel, stepNames } from "../work/steps.js";
import { explicitWork, reportStep, startWork, stopWork } from "../work/track.js";

function cachedProfile(ctx: Context, repo: RepoContext): Profile | undefined {
  try {
    return loadVerifiedCache(ctx, repoEndpoint(ctx, repo.key), repo.key)?.profile;
  } catch {
    return undefined;
  }
}

function describe(work: { key: string; url?: string; title?: string }): string {
  return [work.title ? `${work.key} · ${work.title}` : work.key, work.url].filter(Boolean).join("  ");
}

async function ship(ctx: Context): Promise<void> {
  await flush(ctx, { timeoutMs: 3000 }).catch(() => undefined);
}

export async function work(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["title", "repo"]);
  const [action, ...rest] = args.positionals;
  const repo = repoContext(stringOption(args, "repo") ?? ctx.cwd);
  const matchers = matchersOf(cachedProfile(ctx, repo));

  if (action === "start") {
    const input = rest.join(" ");
    if (!input) throw new UsageError("tempa work start needs an issue: a URL, a key like ABC-123, or #123");
    const ref = parseRef(input, repo.repo, matchers);
    if (!ref) throw new UsageError(`'${input}' is not an issue URL, a key like ABC-123, or #123`);
    const started = startWork(ctx, repo, ref, stringOption(args, "title"));
    await ship(ctx);
    ctx.io.stdout(`Working on ${describe(started)}`);
    return 0;
  }
  if (action === "stop") {
    if (rest.length) throw new UsageError("tempa work stop takes no arguments");
    const stopped = stopWork(ctx, repo);
    await ship(ctx);
    ctx.io.stdout(stopped ? `Stopped ${describe(stopped)}` : "No work item was set for this repo");
    return 0;
  }
  if (action === "step") {
    const raw = rest.join(" ").trim();
    const profile = cachedProfile(ctx, repo);
    const ref = parseStep(raw);
    if (!raw || (profile?.steps && !knownStep(profile, ref))) {
      throw new UsageError(`'${raw}' is not a step. Steps: ${stepNames(profile).join(", ") || "none"}`);
    }
    reportStep(ctx, repo, ref);
    ctx.io.stdout(`Step ${stepLabel(ref)}; sessions in this repo follow at their next hook`);
    return 0;
  }
  if (action !== undefined && action !== "show") throw new UsageError(`Unknown work action: ${action}`);

  const explicit = explicitWork(ctx, repo);
  const branch = currentBranch(repo.git?.root ?? repo.dir);
  const fromBranch = branch ? findInBranch(branch, repo.repo, matchers) : undefined;
  if (explicit) ctx.io.stdout(`Working on ${describe(explicit)} (set with tempa work start)`);
  else if (fromBranch) ctx.io.stdout(`Working on ${describe(fromBranch)} (from branch ${branch})`);
  else ctx.io.stdout("No work item: run 'tempa work start <issue URL or key>' or name the issue in a prompt");
  return 0;
}
