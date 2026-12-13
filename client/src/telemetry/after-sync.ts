// What happens after every sync (tempa sync and SessionStart): Tempa events and the Claude Code env block.
import { resolveEndpoint } from "../config.js";
import type { Context } from "../context.js";
import { loadCredentials } from "../credentials.js";
import { cachedDiscovery } from "../discovery.js";
import type { Profile } from "../generated/index.js";
import { rememberRenderedRepo } from "../render/clean.js";
import type { RenderReport } from "../render/index.js";
import type { RepoContext, SyncResult } from "../sync.js";
import { applyClaudeSettings, helperCommand } from "./claude-settings.js";
import { emit } from "./events.js";

/**
 * Write or update the env block and otelHeadersHelper in Claude Code's settings.json (in CLAUDE_CONFIG_DIR, else
 * ~/.claude). Returns a warning, if any.
 */
export function configureClaude(ctx: Context, profile: Profile): string | undefined {
  const creds = loadCredentials(ctx);
  const otelEndpoint = cachedDiscovery(ctx, resolveEndpoint(ctx).endpoint)?.document.otel_endpoint;
  if (!creds) return undefined;
  // Never silently without telemetry: a sync fetches the document when it is missing (a network failure then).
  if (!otelEndpoint)
    return "Tempa could not configure telemetry yet: the control plane's discovery document is not cached; run 'tempa sync' again";
  try {
    applyClaudeSettings(ctx, {
      otelEndpoint,
      deviceId: creds.device_id,
      telemetry: profile.telemetry,
      helper: helperCommand(ctx),
    });
    return undefined;
  } catch (err) {
    return `Tempa could not configure telemetry: ${(err as Error).message}`;
  }
}

export interface AfterSync {
  repo: RepoContext;
  result: SyncResult;
  report?: RenderReport;
  startedAt: number;
  previousVersion?: string;
  sessionId?: string;
}

export function afterSync(ctx: Context, info: AfterSync): string[] {
  const { repo, result, report } = info;
  const options = { repo: repo.repo, ...(info.sessionId ? { sessionId: info.sessionId } : {}) };
  if (result.source === "remote") {
    emit(
      ctx,
      "profile.synced",
      {
        profile_version: result.profile.version,
        changed: info.previousVersion !== result.profile.version,
        duration_ms: Math.max(0, ctx.now() - info.startedAt),
      },
      options,
    );
  }
  // Where Tempa rendered, for `tempa clean --all` (TEMPA-241).
  if (report && repo.git) rememberRenderedRepo(ctx, repo.git.root);
  if (report?.restored.length) {
    emit(ctx, "render.drift", { files: report.restored.length, repo: repo.repo ?? "" }, options);
  }
  // Strict mode's root rule (TEMPA-290) serves telemetry off for this repo only: the user-level env block, which
  // every other repo's sessions use, stays as it is (and its helper gets no token for this repo).
  if (result.tenant?.how === "unregistered") return [];
  const warning = configureClaude(ctx, result.profile);
  return warning ? [warning] : [];
}
