// `tempa mcp [--harness <id>]`: the stdio MCP server a harness starts from its plugin's MCP declaration
// (Claude Code's .mcp.json, Copilot's mcp.json with `--harness copilot`, TEMPA-164).
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { RootsListChangedNotificationSchema } from "@modelcontextprotocol/sdk/types.js";

import type { ParsedArgs } from "../args.js";
import { UsageError, rejectUnknown, stringOption } from "../args.js";
import type { Context } from "../context.js";
import type { Harness } from "../generated/index.js";
import { harnessIds, lookupHarness } from "../harness/registry.js";
import type { ProxyOptions } from "../mcp/proxy.js";
import { McpProxy } from "../mcp/proxy.js";
import type { Workspace } from "../mcp/workspace.js";
import { recordProxyWorkspace, rootDir, startWorkspace } from "../mcp/workspace.js";
import { loadVerifiedCache, repoContext, syncIntervalMs, syncProfile } from "../sync.js";
import { repoEndpoint } from "../tenants.js";

/** How long requests wait for the client's MCP roots before the start workspace answers. */
const ROOTS_TIMEOUT_MS = 2000;

/**
 * The directory the harness runs in. Claude Code names it in CLAUDE_PROJECT_DIR. The Copilot CLI starts a plugin's
 * MCP server in the plugin's own folder with a bare environment (TEMPA-167, recorded with 0.0.400), so the plugin's
 * `.mcp.json` passes the session's directory as TEMPA_PROJECT_DIR from `${PWD}`; a value left unexpanded falls back
 * to the working directory. The Gemini extension starts the server with `cwd` set to `${workspacePath}` (TEMPA-155).
 * Antigravity has no workspace variable: the workspace its hook saw last, until the client's MCP roots say
 * otherwise (TEMPA-181).
 */
function projectDir(ctx: Context, harness: Harness): Workspace {
  if (harness === "antigravity") return startWorkspace(ctx);
  if (harness === "claude-code") return { dir: ctx.env.CLAUDE_PROJECT_DIR ?? ctx.cwd, source: "cwd" };
  const copilotDir = harness === "copilot" ? ctx.env.TEMPA_PROJECT_DIR : undefined;
  return { dir: copilotDir && !copilotDir.startsWith("${") ? copilotDir : ctx.cwd, source: "cwd" };
}

/** The profile of the directory the harness runs in: cache when fresh, else the control plane. */
export async function proxyOptions(
  ctx: Context,
  harness: Harness = "claude-code",
  dir: string = projectDir(ctx, harness).dir,
): Promise<ProxyOptions> {
  const repo = repoContext(dir);
  // The work_item tool records the item per repo, so it is only offered inside a git checkout.
  const work = repo.git ? { workRepo: repo } : {};
  try {
    const cached = loadVerifiedCache(ctx, repoEndpoint(ctx, repo.key), repo.key);
    const result = await syncProfile(ctx, repo, {
      maxAgeMs: cached ? syncIntervalMs(cached.profile) : 0,
      timeoutMs: 5000,
    });
    return { profile: result.profile, repo: repo.remote, harness, ...work };
  } catch (err) {
    return { repo: repo.remote, noProfileReason: (err as Error).message, harness, ...work };
  }
}

/**
 * Follow the client's MCP roots (Antigravity, TEMPA-181): when the first `file:` root is another repo than the one
 * the proxy started with, serve that repo's profile instead. Records which workspace it used, for `tempa doctor`.
 */
export async function followRoots(
  ctx: Context,
  proxy: McpProxy,
  harness: Harness,
  current: Workspace,
): Promise<Workspace> {
  let dir: string | undefined;
  if (proxy.server.getClientCapabilities()?.roots) {
    try {
      dir = rootDir((await proxy.server.listRoots(undefined, { timeout: ROOTS_TIMEOUT_MS })).roots);
    } catch {
      // the client did not answer: keep the start workspace
    }
  }
  if (!dir) {
    recordProxyWorkspace(ctx, current);
    return current;
  }
  const next: Workspace = { dir, source: "roots" };
  if (repoContext(dir).key !== repoContext(current.dir).key)
    await proxy.reload(await proxyOptions(ctx, harness, dir));
  recordProxyWorkspace(ctx, next);
  return next;
}

/**
 * Before the proxy connects: once the client is initialized, read its roots, and hold every request until then
 * (at most a few seconds); read them again when the client says they changed.
 */
export function watchRoots(ctx: Context, proxy: McpProxy, harness: Harness, start: Workspace): void {
  let workspace = start;
  let rootsRead: () => void = () => undefined;
  proxy.holdUntil(new Promise<void>((resolve) => (rootsRead = resolve)), ROOTS_TIMEOUT_MS + 1000);
  const follow = () =>
    followRoots(ctx, proxy, harness, workspace)
      .then((w) => (workspace = w))
      .catch(() => undefined);
  proxy.server.oninitialized = () => void follow().finally(rootsRead);
  proxy.server.setNotificationHandler(RootsListChangedNotificationSchema, async () => {
    await follow();
  });
}

export async function mcp(ctx: Context, args: ParsedArgs): Promise<number> {
  rejectUnknown(args, ["harness"]);
  const harness = stringOption(args, "harness") ?? "claude-code";
  if (!lookupHarness(harness))
    throw new UsageError(`Unknown harness: ${harness} (known: ${harnessIds().join(", ")})`);
  const start = projectDir(ctx, harness as Harness);
  const proxy = new McpProxy(ctx, await proxyOptions(ctx, harness as Harness, start.dir));
  if (harness === "antigravity") watchRoots(ctx, proxy, "antigravity", start);
  const transport = new StdioServerTransport();
  await proxy.server.connect(transport);
  const closed = new Promise<void>((resolve) => {
    proxy.server.onclose = () => resolve();
    process.stdin.on("end", () => resolve());
    process.stdin.on("close", () => resolve());
  });
  await closed;
  await proxy.close().catch(() => undefined);
  return 0;
}
