// ~/.tempa/installation-id: a random UUID that names this installation of the CLI, so the control plane shows
// one device per computer and a new login here replaces the previous one. Made once, not derived from the
// hardware, kept by `tempa logout`. It proves nothing about who is calling: the device token does that.
import { randomUUID } from "node:crypto";
import { linkSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import type { Context } from "./context.js";
import { ensurePrivateDir } from "./fsutil.js";

const RANDOM_UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

export function installationIdPath(ctx: Context): string {
  return join(ctx.tempaHome, "installation-id");
}

/** The ID on disk; "damaged" for a file that holds something else, undefined without one. */
function stored(path: string): string | undefined {
  try {
    const id = readFileSync(path, "utf8").trim();
    return RANDOM_UUID.test(id) ? id : "damaged";
  } catch {
    return undefined;
  }
}

/** Put the whole file in place only when there is none yet: of several processes at once, one wins. */
function createOnce(path: string, id: string): void {
  const tmp = `${path}.${id}.tmp`;
  writeFileSync(tmp, `${id}\n`, { mode: 0o600 });
  try {
    linkSync(tmp, path);
  } catch (err) {
    // A file system without hard links: create it directly, still only when there is none.
    if ((err as NodeJS.ErrnoException).code !== "EEXIST") {
      writeFileSync(path, `${id}\n`, { mode: 0o600, flag: "wx" });
    }
  } finally {
    rmSync(tmp, { force: true });
  }
}

/**
 * This installation's ID, made on first use. What is on disk decides, so processes that start together send
 * the same one. Undefined when it cannot be kept (a read-only home): the login then goes without, as with an
 * older CLI.
 */
export function installationId(ctx: Context): string | undefined {
  const path = installationIdPath(ctx);
  const known = stored(path);
  if (known && known !== "damaged") return known;
  try {
    ensurePrivateDir(ctx.tempaHome);
    // Only a file seen damaged (edited by hand) goes: without one, another process may be making it right now.
    if (known === "damaged") rmSync(path, { force: true });
    createOnce(path, randomUUID());
  } catch {
    // another process was first, or the home is not writable: what is on disk decides
  }
  const kept = stored(path);
  return kept === "damaged" ? undefined : kept;
}
