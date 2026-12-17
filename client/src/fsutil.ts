import {
  accessSync,
  chmodSync,
  constants,
  mkdirSync,
  readFileSync,
  renameSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { delimiter, dirname, join } from "node:path";

/**
 * The first executable `name` on the PATH, if any. On Windows a program has an extension from PATHEXT
 * (`tempa.cmd`, `claude.exe`), tried before the bare name (TEMPA-115).
 */
export function onPath(
  env: Record<string, string | undefined>,
  name: string,
  platform: NodeJS.Platform = process.platform,
): string | undefined {
  const extensions =
    platform === "win32"
      ? [
          ...(env.PATHEXT ?? ".COM;.EXE;.BAT;.CMD")
            .split(";")
            .filter(Boolean)
            .map((e) => e.toLowerCase()),
          "",
        ]
      : [""];
  for (const dir of (env.PATH ?? "").split(platform === "win32" ? ";" : delimiter)) {
    if (!dir) continue;
    for (const extension of extensions) {
      const path = join(dir, `${name}${extension}`);
      try {
        accessSync(path, constants.X_OK);
        if (statSync(path).isFile()) return path;
      } catch {
        // next
      }
    }
  }
  return undefined;
}

export function readJsonFile<T>(path: string): T | undefined {
  let text: string;
  try {
    text = readFileSync(path, "utf8");
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === "ENOENT") return undefined;
    throw err;
  }
  return JSON.parse(text) as T;
}

/** Read JSON, treating a missing or unparseable file as absent. */
export function readJsonLenient<T>(path: string): T | undefined {
  try {
    return readJsonFile<T>(path);
  } catch {
    return undefined;
  }
}

export interface WriteOptions {
  /** File mode, for example 0o600 for credentials; set exactly, also on an existing file. */
  mode?: number;
  /**
   * Mode for a file that does not exist yet (masked by the umask), when `mode` is not set: 0o600 unless the caller
   * names another (0o644 for files in a repo or a pack). An existing file keeps its own mode (TEMPA-225).
   */
  newMode?: number;
  /** Mode for directories created on the way. */
  dirMode?: number;
}

/** The permission bits of an existing file, undefined when there is none. */
function existingMode(path: string): number | undefined {
  try {
    return statSync(path).mode & 0o7777;
  } catch {
    return undefined;
  }
}

/**
 * Write through a temp file and rename, so a crash never leaves half a file behind. The file keeps its mode on a
 * rewrite (a 0600 settings file with keys stays 0600); a new one is private unless the caller says otherwise.
 */
export function writeFileAtomic(
  path: string,
  content: string | Uint8Array,
  options: WriteOptions = {},
): void {
  mkdirSync(dirname(path), { recursive: true, ...(options.dirMode ? { mode: options.dirMode } : {}) });
  const tmp = `${path}.${process.pid}.${Math.random().toString(36).slice(2)}.tmp`;
  const keep = options.mode ?? existingMode(path);
  writeFileSync(tmp, content, { mode: keep ?? options.newMode ?? 0o600 });
  if (keep !== undefined) chmodSync(tmp, keep);
  renameSync(tmp, path);
}

export function writeJsonAtomic(path: string, value: unknown, options: WriteOptions = {}): void {
  writeFileAtomic(path, `${JSON.stringify(value, null, 2)}\n`, options);
}

/** Create a directory and make sure it has exactly this mode (mkdir's mode is masked by the umask). */
export function ensurePrivateDir(path: string): void {
  mkdirSync(path, { recursive: true, mode: 0o700 });
  chmodSync(path, 0o700);
}
