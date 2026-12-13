import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import { readCachedProfile } from "../cache.js";
import type { Context } from "../context.js";
import { lookupHarness, supportedHarnessIds } from "../harness/registry.js";
import { describeRender, renderProfile, renderSession } from "../render/index.js";
import type { Renderer } from "../render/plan.js";
import { repoContext, syncProfile } from "../sync.js";
import { afterSync } from "../telemetry/after-sync.js";
import { flush } from "../telemetry/events.js";
import type { Profile } from "../generated/index.js";
import { hasPerUser, signInNotice, unconnected } from "../mcp/sign-ins.js";
import { ensureModule, pruneModules } from "../policy/modules.js";
import { recordProfileChanges } from "../profile-changes.js";
import { TENANT_REASON, ago, profileCounts, teamPhrase } from "../profile-view.js";
import { ambiguityWarning, loginForRepo, rootRuleNotice } from "../tenants.js";

/** What changed since the last sync (TEMPA-258); `undefined` is the repo's first profile. */
function changeLines(changes: string[] | undefined): string[] {
  if (!changes) return ["First sync for this repo."];
  if (!changes.length) return ["No changes to guardrails, skills or MCP servers since the last sync."];
  return ["Changes since the last sync:", ...changes.map((line) => `  ${line}`)];
}

/** `--harness`: whose layout to render (default Claude Code's); only a harness with a renderer. */
function rendererFor(args: ParsedArgs): Renderer {
  const id = stringOption(args, "harness") ?? "claude-code";
  const renderers = supportedHarnessIds().filter((h) => lookupHarness(h)?.adapter?.renderer);
  const renderer = lookupHarness(id)?.adapter?.renderer;
  if (!renderer)
    throw new UsageError(`tempa sync cannot render for ${id} (it can for: ${renderers.join(", ")})`);
  return renderer;
}

/** The profile's policy module for local evaluation (TEMPA-123b); a failure only means /v1/decide decides. */
async function syncModule(ctx: Context, key: string, profile: Profile): Promise<void> {
  const wasm = profile.policies.wasm;
  if (!wasm) return;
  try {
    const status = await ensureModule(ctx, profile, loginForRepo(ctx, key), 10_000);
    pruneModules(ctx);
    const how = status === "downloaded" ? "downloaded" : "cached";
    ctx.io.stdout(`Shell calls are decided on this device (policy module ${how}).`);
  } catch (err) {
    ctx.io.stderr(
      `tempa: policy module not downloaded (${(err as Error).message}); shell calls ask the control plane`,
    );
  }
}

export async function sync(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["repo", "tenant", "endpoint", "harness"]);
  const renderer = rendererFor(args);
  const repo = repoContext(stringOption(args, "repo") ?? ctx.cwd);
  const tenant = stringOption(args, "tenant");
  const endpoint = stringOption(args, "endpoint");
  const previousVersion = readCachedProfile(ctx, repo.key)?.profile.version;
  const startedAt = ctx.now();
  const result = await syncProfile(ctx, repo, {
    refreshTenant: true,
    ...(tenant ? { tenant } : {}),
    ...(endpoint ? { endpoint } : {}),
  });
  const { profile, meta } = result;
  const where = repo.repo ?? (repo.git ? "this git repo (no remote)" : "this directory (not a git repo)");
  ctx.io.stdout(`Synced ${where} for ${teamPhrase(profile, meta.matched_by)}`);
  ctx.io.stdout(profileCounts(profile));
  if (result.tenant && result.tenant.how !== "only-login") {
    ctx.io.stdout(`Tenant ${result.tenant.tenant} (${TENANT_REASON[result.tenant.how]})`);
  }
  if (result.tenant?.endpoint) ctx.io.stdout(`Endpoint ${result.tenant.endpoint} (chosen with --endpoint)`);
  const rootRule = rootRuleNotice(repo.repo ?? "This directory", result.tenant);
  if (rootRule) ctx.io.stdout(rootRule);
  const ambiguous = ambiguityWarning(repo.repo ?? "This repo", result.tenant);
  if (ambiguous) ctx.io.stderr(`tempa: ${ambiguous}`);
  for (const line of changeLines(recordProfileChanges(ctx, repo.key, profile))) ctx.io.stdout(line);
  const report = renderProfile(repo, profile, ctx.now, renderer, renderSession(ctx, renderer.id));
  if (report) for (const line of describeRender(report)) ctx.io.stdout(line);
  else
    ctx.io.stdout(
      "Not a git repo: nothing rendered; standards reach the harness through the session context.",
    );
  await syncModule(ctx, repo.key, profile);
  if (hasPerUser(profile)) {
    // MCP servers of this profile you sign in to yourself and have not yet (TEMPA-283).
    const signIns = await unconnected(ctx, loginForRepo(ctx, repo.key), 5000).catch(() => []);
    for (const item of signIns) ctx.io.stderr(`tempa: ${signInNotice(item)}`);
  }
  for (const warning of afterSync(ctx, {
    repo,
    result,
    ...(report ? { report } : {}),
    startedAt,
    ...(previousVersion ? { previousVersion } : {}),
  })) {
    ctx.io.stderr(`tempa: ${warning}`);
  }
  await flush(ctx).catch(() => undefined);
  if (result.source === "cache") {
    const when = ago(meta.fetched_at, ctx.now());
    ctx.io.stderr(`tempa: using the cached profile from ${when}: ${result.remoteError?.message}`);
    return 1;
  }
  return 0;
}
