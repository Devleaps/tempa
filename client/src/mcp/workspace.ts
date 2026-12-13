// Which repo the MCP proxy serves when the harness does not say (TEMPA-181). Antigravity documents no workspace
// variable for MCP servers, so the proxy takes, in this order: the client's MCP roots, when it sends them; the
// workspace the Antigravity hook saw last (`workspacePaths[0]` at session start and at each prompt); its own working
// directory. It records which it used, for `tempa doctor`.
import { existsSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import type { Context } from "../context.js";
import { readJsonLenient, writeJsonAtomic } from "../fsutil.js";

export type WorkspaceSource = "roots" | "hook" | "cwd";

export interface Workspace {
  dir: string;
  source: WorkspaceSource;
}

/** What the Antigravity hook saw last: the workspace of the most recently active conversation. */
const HOOK_WORKSPACE = "antigravity-workspace.json";
/** Which workspace the Antigravity MCP proxy used last, and where it came from. */
const PROXY_WORKSPACE = "antigravity-mcp-workspace.json";

interface Recorded {
  workspace: string;
  at: string;
  source?: WorkspaceSource;
}

const isRecorded = (value: unknown): value is Recorded =>
  typeof value === "object" &&
  value !== null &&
  typeof (value as Recorded).workspace === "string" &&
  typeof (value as Recorded).at === "string";

function write(ctx: Context, file: string, value: Recorded): void {
  try {
    writeJsonAtomic(join(ctx.tempaHome, file), value, { mode: 0o600 });
  } catch {
    // a hint for the proxy and doctor only: never fail a hook or the proxy over it
  }
}

function read(ctx: Context, file: string): Recorded | undefined {
  const value = readJsonLenient<unknown>(join(ctx.tempaHome, file));
  return isRecorded(value) ? value : undefined;
}

/** The hook: the conversation's workspace (only a real one, not the home directory it falls back to). */
export function recordHookWorkspace(ctx: Context, workspace: string): void {
  if (read(ctx, HOOK_WORKSPACE)?.workspace === workspace) return;
  write(ctx, HOOK_WORKSPACE, { workspace, at: new Date(ctx.now()).toISOString() });
}

/** The proxy's working directory when the client sends no roots: the hook's workspace if it still exists. */
export function startWorkspace(ctx: Context): Workspace {
  const recorded = read(ctx, HOOK_WORKSPACE)?.workspace;
  if (recorded && existsSync(recorded)) return { dir: recorded, source: "hook" };
  return { dir: ctx.cwd, source: "cwd" };
}

/** The first `file:` root the client sent, as a local path. */
export function rootDir(roots: readonly { uri: string }[] | undefined): string | undefined {
  for (const root of roots ?? []) {
    if (!root.uri.startsWith("file:")) continue;
    try {
      return fileURLToPath(root.uri);
    } catch {
      // not a local file URL
    }
  }
  return undefined;
}

export function recordProxyWorkspace(ctx: Context, workspace: Workspace): void {
  write(ctx, PROXY_WORKSPACE, {
    workspace: workspace.dir,
    source: workspace.source,
    at: new Date(ctx.now()).toISOString(),
  });
}

export function proxyWorkspace(ctx: Context): (Workspace & { at: string }) | undefined {
  const recorded = read(ctx, PROXY_WORKSPACE);
  if (!recorded?.source) return undefined;
  return { dir: recorded.workspace, source: recorded.source, at: recorded.at };
}
