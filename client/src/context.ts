// Everything the CLI touches outside its own code, in one object, so tests can swap any of it.
import { spawn } from "node:child_process";
import { closeSync, openSync, realpathSync, writeSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import * as sea from "node:sea";

import type { Harness } from "./generated/index.js";

export interface Io {
  stdout: (line: string) => void;
  stderr: (line: string) => void;
}

export type FetchFn = (input: string, init?: RequestInit) => Promise<Response>;

export interface Context {
  io: Io;
  env: Record<string, string | undefined>;
  /** The user's home directory (for ~/.claude). */
  home: string;
  /** Tempa's own directory, `~/.tempa` unless TEMPA_HOME is set. */
  tempaHome: string;
  /** The MDM-managed config file, which wins over flags and the user's config. */
  managedConfigPath: string;
  cwd: string;
  platform: NodeJS.Platform;
  fetch: FetchFn;
  /** Milliseconds since the epoch. */
  now: () => number;
  sleep: (ms: number) => Promise<void>;
  /** Open a URL in the browser; must never throw. */
  openUrl: (url: string) => void;
  /** All of stdin (hook payloads). */
  readStdin: () => Promise<string>;
  /**
   * The node binary and tempa entry point running now; unset in tests. In the standalone binary (TEMPA-112)
   * `node` is the binary itself and `standalone` is set: it runs without a script.
   */
  runtime?: { node: string; cli?: string; standalone?: boolean };
  /** The process that started this one (Copilot, for its headers provider, TEMPA-199). Unset in tests. */
  parentPid?: number;
  /** The harness whose hook is running: tags the CLI's telemetry events (TEMPA-136). Unset outside hooks. */
  harness?: Harness;
  /**
   * Whether the process has a controlling terminal: false in CI and other runs without one, undefined where it
   * cannot be told (Windows, tests). A hook's own stdin and stdout are pipes either way.
   */
  hasTerminal?: () => boolean | undefined;
  /** When this process started (epoch ms): a hook's deadline counts from it (#592). Unset in tests. */
  startedAt?: number;
  /** Inside a hook: when it must have answered (epoch ms), so /v1/decide and a duplicate's wait end before it. */
  deadlineAt?: number;
}

/** POSIX: whether /dev/tty can be opened, which needs a controlling terminal. Undefined on Windows. */
export function controllingTerminal(platform: NodeJS.Platform = process.platform): boolean | undefined {
  if (platform === "win32") return undefined;
  try {
    closeSync(openSync("/dev/tty", "r"));
    return true;
  } catch {
    return false;
  }
}

/** Whether this is the standalone binary (TEMPA-112): Node is inside it, so there is no node and no script. */
export function isStandalone(): boolean {
  // `isSea` is Node 20.12+; older Node has no binary build at all.
  return typeof sea.isSea === "function" && sea.isSea();
}

function currentRuntime(): Context["runtime"] {
  // The binary is not a Node: it is never recorded as node-path (runtime.ts), or the launcher would run
  // `binary <binary>`; it starts itself without a script (the resident evaluator).
  if (isStandalone()) return { node: process.execPath, standalone: true };
  const script = process.argv[1];
  let cli: string | undefined;
  try {
    cli = script ? realpathSync(script) : undefined;
  } catch {
    cli = undefined;
  }
  return { node: process.execPath, ...(cli && /tempa(\.js)?$/.test(cli) ? { cli } : {}) };
}

function writeAll(fd: number, text: string): void {
  const buf = Buffer.from(text, "utf8");
  let offset = 0;
  while (offset < buf.length) {
    try {
      offset += writeSync(fd, buf, offset);
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== "EAGAIN") throw err;
    }
  }
}

export async function readAllStdin(): Promise<string> {
  const chunks: Buffer[] = [];
  for await (const chunk of process.stdin) chunks.push(chunk as Buffer);
  return Buffer.concat(chunks).toString("utf8");
}

export function managedConfigPath(
  platform: NodeJS.Platform,
  env: Record<string, string | undefined>,
): string {
  if (env.TEMPA_MANAGED_CONFIG) return env.TEMPA_MANAGED_CONFIG;
  if (platform === "darwin") return "/Library/Application Support/Tempa/config.json";
  if (platform === "win32") return join(env.ProgramData ?? "C:\\ProgramData", "Tempa", "config.json");
  return "/etc/tempa/config.json";
}

export function openInBrowser(url: string, platform: NodeJS.Platform = process.platform): void {
  // Only web pages: the OS opener would also run a file: URL or another scheme's handler (TEMPA-237).
  if (!/^https?:\/\//i.test(url)) return;
  const command = platform === "darwin" ? "open" : platform === "win32" ? "explorer" : "xdg-open";
  try {
    const child = spawn(command, [url], { stdio: "ignore", detached: true });
    child.on("error", () => undefined);
    child.unref();
  } catch {
    // No browser opener on this machine: the URL is printed anyway.
  }
}

export function createContext(overrides: Partial<Context> = {}): Context {
  const env = overrides.env ?? process.env;
  const home = overrides.home ?? env.HOME ?? homedir();
  const platform = overrides.platform ?? process.platform;
  return {
    io: {
      // Synchronous, so a hook's one JSON object is fully written before the process exits.
      stdout: (line) => writeAll(1, `${line}\n`),
      stderr: (line) => writeAll(2, `${line}\n`),
    },
    env,
    home,
    tempaHome: env.TEMPA_HOME ?? join(home, ".tempa"),
    managedConfigPath: managedConfigPath(platform, env),
    cwd: process.cwd(),
    platform,
    fetch: (input, init) => fetch(input, init),
    now: () => Date.now(),
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    openUrl: (url) => {
      if (env.TEMPA_NO_BROWSER) return;
      openInBrowser(url, platform);
    },
    readStdin: readAllStdin,
    runtime: currentRuntime(),
    parentPid: process.ppid,
    hasTerminal: () => controllingTerminal(platform),
    startedAt: Math.round(performance.timeOrigin),
    ...overrides,
  };
}
