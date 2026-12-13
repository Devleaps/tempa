// Which repo a Copilot session runs in, for its telemetry headers provider (TEMPA-199). Copilot runs
// `telemetry.headersProvider` from the home directory with only HOME, LANG, PATH, PWD, SHLVL and TMPDIR (Copilot CLI
// 1.0.105, TEMPA-167), so `tempa otel-headers --harness copilot` cannot see the repo, and a token for the home
// directory stamps the session with the login's default node. The `copilot` wrapper knows the repo: `tempa otel-env`
// records it under the wrapper's process id, which becomes Copilot's (`exec copilot`), and the provider, which
// Copilot starts, finds the record by its parent process (or, if Copilot starts it through a child, an ancestor).
import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, rmSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "../context.js";
import { readJsonLenient, writeJsonAtomic } from "../fsutil.js";

/** One file per Copilot process, `<pid>.json`, under the Tempa home. */
export const copilotSessionsDir = (ctx: Context) => join(ctx.tempaHome, "copilot-sessions");

/** How far up from the provider's parent to look: Copilot may start it through a helper process. */
const MAX_ANCESTORS = 4;

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return (err as NodeJS.ErrnoException).code === "EPERM";
  }
}

/** Remember that the Copilot process `pid` runs in `repoDir`. Best effort; drops records of ended processes. */
export function recordCopilotSession(ctx: Context, pid: number, repoDir: string): void {
  try {
    writeJsonAtomic(
      join(copilotSessionsDir(ctx), `${pid}.json`),
      { dir: repoDir, at: new Date(ctx.now()).toISOString() },
      { dirMode: 0o700 },
    );
    for (const name of readdirSync(copilotSessionsDir(ctx))) {
      const other = Number(name.replace(/\.json$/, ""));
      if (other !== pid && Number.isInteger(other) && other > 0 && !alive(other))
        rmSync(join(copilotSessionsDir(ctx), name), { force: true });
    }
  } catch {
    // Telemetry then lands on the login's default node, as before.
  }
}

/** A recorded repo for this process id that still exists. */
function recorded(ctx: Context, pid: number): string | undefined {
  const record = readJsonLenient<{ dir?: unknown }>(join(copilotSessionsDir(ctx), `${pid}.json`));
  return typeof record?.dir === "string" && existsSync(record.dir) ? record.dir : undefined;
}

/** Parent process ids above `pid` (POSIX `ps`), nearest first; none where `ps` is not available. */
export function ancestors(pid: number, platform: NodeJS.Platform, max = MAX_ANCESTORS): number[] {
  if (platform === "win32") return [];
  let table: string;
  try {
    table = execFileSync("ps", ["-A", "-o", "pid=,ppid="], { encoding: "utf8", timeout: 2000 });
  } catch {
    return [];
  }
  const parents = new Map<number, number>();
  for (const line of table.split("\n")) {
    const [child, parent] = line.trim().split(/\s+/).map(Number);
    if (child && parent) parents.set(child, parent);
  }
  const found: number[] = [];
  for (let next = parents.get(pid); next && next > 1 && found.length < max; next = parents.get(next))
    found.push(next);
  return found;
}

/** The repo of the Copilot session this provider serves, if the wrapper recorded it. */
export function copilotSessionDir(ctx: Context): string | undefined {
  const parent = ctx.parentPid;
  if (!parent) return undefined;
  const direct = recorded(ctx, parent);
  if (direct) return direct;
  for (const pid of ancestors(parent, ctx.platform)) {
    const dir = recorded(ctx, pid);
    if (dir) return dir;
  }
  return undefined;
}
