// Remember which node and which tempa worked, for the plugin's launcher (plugins/core/bin/tempa-launch),
// which may run with a minimal PATH (IDEs, the desktop app) and reads ~/.tempa/node-path and ~/.tempa/cli-path.
import { readFileSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "./context.js";
import { writeFileAtomic } from "./fsutil.js";

export function nodePathFile(ctx: Context): string {
  return join(ctx.tempaHome, "node-path");
}

export function cliPathFile(ctx: Context): string {
  return join(ctx.tempaHome, "cli-path");
}

function current(path: string): string | undefined {
  try {
    return readFileSync(path, "utf8").trim();
  } catch {
    return undefined;
  }
}

/** Best effort; only when this process is the real CLI (not a test runner). */
export function rememberRuntime(ctx: Context): void {
  const runtime = ctx.runtime;
  // The standalone binary (TEMPA-112) is neither a node nor a script for the launcher.
  if (!runtime || runtime.standalone) return;
  try {
    if (current(nodePathFile(ctx)) !== runtime.node) {
      writeFileAtomic(nodePathFile(ctx), `${runtime.node}\n`, { dirMode: 0o700 });
    }
    if (runtime.cli && current(cliPathFile(ctx)) !== runtime.cli) {
      writeFileAtomic(cliPathFile(ctx), `${runtime.cli}\n`, { dirMode: 0o700 });
    }
  } catch {
    // not worth failing a command for
  }
}
