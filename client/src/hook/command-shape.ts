// The shape of a tool call Tempa asked about (#679): what the asks report groups on, without what the call said.
// A shell command keeps its program and subcommand (`gh api`, `git push`, `kubectl get`), an MCP call its server
// and tool (`mcp:github:create_issue`), any other tool its name; each with a path class (`path:home`) where the
// call names a path. Never an argument, a flag's value, a URL, a file name or a quoted string. Pure: no I/O.
// tempa-api checks the same format at ingest and drops anything else (`telemetry/processing.py`, SHAPE).
import { basename, dirname, isAbsolute, relative, resolve, sep } from "node:path";

import type { NormalisedTool } from "../harness/tools.js";
import { shellCommandOf } from "../policy/exceptions.js";
import { toolPaths } from "./paths.js";

/** Where a path points, from the widest reach down: the home folder, elsewhere on the disk, outside the repo, in it. */
export type PathClass = "home" | "absolute" | "outside-repo" | "repo-relative";

const REACH: readonly PathClass[] = ["repo-relative", "outside-repo", "absolute", "home"];

export interface ShapeContext {
  /** The session's directory. */
  cwd: string;
  /** The session's directory and the repo root: a path inside one is repo-relative. */
  roots: string[];
  home: string;
}

/** The fallback when a shell command has no program Tempa can name (only a substitution, a quoted path). */
export const UNKNOWN_SHELL = "shell";
/** A program run by its path (`./deploy.sh`, `scripts/x`): the file's name is not kept. */
export const SCRIPT = "<script>";
/** At most this many commands of a chain or pipeline are kept. */
export const MAX_SEGMENTS = 3;

const PROGRAM = /^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$/;
const SUBCOMMAND = /^[a-z][a-z0-9_-]{0,30}$/;
const NAME = /^[A-Za-z0-9_.-]{1,64}$/;
const ASSIGNMENT = /^[A-Za-z_][A-Za-z0-9_]*=/;
const BIN_DIRS = new Set(["/bin", "/usr/bin", "/usr/local/bin", "/sbin", "/usr/sbin", "/opt/homebrew/bin"]);

/** Programs that run another command: the shape is the command they run. */
const WRAPPERS = new Set(["sudo", "env", "command", "builtin", "exec", "time", "nohup", "nice"]);
/** Their options that take the next word (`sudo -u deploy`, `env -C dir`, `nice -n 5`). */
const WRAPPER_VALUES = new Set(["-u", "--user", "-g", "--group", "-C", "--chdir", "-n", "--adjustment"]);

/** Programs whose second word is a subcommand; the others keep their name only (`rm`, `curl`, `cat`). */
const SUBCOMMANDS = new Set([
  "ansible-galaxy",
  "apt",
  "apt-get",
  "argocd",
  "aws",
  "az",
  "brew",
  "bun",
  "bunx",
  "cargo",
  "cdk",
  "claude",
  "codex",
  "composer",
  "conda",
  "copilot",
  "deno",
  "docker",
  "docker-compose",
  "dotnet",
  "firebase",
  "fly",
  "flyctl",
  "gcloud",
  "gemini",
  "gh",
  "git",
  "glab",
  "go",
  "gradle",
  "gsutil",
  "helm",
  "heroku",
  "just",
  "kind",
  "kubectl",
  "kustomize",
  "make",
  "minikube",
  "mix",
  "mvn",
  "nix",
  "npm",
  "npx",
  "opa",
  "pip",
  "pip3",
  "pnpm",
  "pnpx",
  "podman",
  "poetry",
  "pulumi",
  "rustup",
  "scw",
  "supabase",
  "swift",
  "systemctl",
  "tempa",
  "terraform",
  "terragrunt",
  "tofu",
  "uv",
  "uvx",
  "vault",
  "vercel",
  "wrangler",
  "yarn",
]);

const DOCKER_GROUPS = new Set([
  "builder",
  "buildx",
  "compose",
  "config",
  "container",
  "context",
  "image",
  "manifest",
  "network",
  "node",
  "plugin",
  "secret",
  "service",
  "stack",
  "swarm",
  "system",
  "trust",
  "volume",
]);

/**
 * Programs whose subcommand has a subcommand of its own (`gh pr merge`, `aws s3 cp`, `docker compose up`): for
 * every subcommand (`all`) or only these groups. `gh api user` and `docker run alpine` keep `gh api` and
 * `docker run`: the word after them is an argument.
 */
const NESTED: ReadonlyMap<string, ReadonlySet<string> | "all"> = new Map<string, ReadonlySet<string> | "all">(
  [
    ["aws", "all"],
    ["az", "all"],
    ["gcloud", "all"],
    ["scw", "all"],
    ["docker", DOCKER_GROUPS],
    ["podman", DOCKER_GROUPS],
    [
      "gh",
      new Set([
        "alias",
        "attestation",
        "auth",
        "cache",
        "codespace",
        "config",
        "extension",
        "gist",
        "gpg-key",
        "issue",
        "label",
        "org",
        "pr",
        "project",
        "release",
        "repo",
        "ruleset",
        "run",
        "search",
        "secret",
        "ssh-key",
        "variable",
        "workflow",
      ]),
    ],
  ],
);

function nests(program: string, sub: string): boolean {
  const groups = NESTED.get(program);
  return groups === "all" || (groups !== undefined && groups.has(sub));
}

/** Options that take the next word as their value, before a subcommand (`git -C <dir> push`). */
const FLAG_VALUES = new Set([
  "-C",
  "-c",
  "-F",
  "-H",
  "-R",
  "-f",
  "-n",
  "--context",
  "--dir",
  "--directory",
  "--file",
  "--filter",
  "--host",
  "--kube-context",
  "--kubeconfig",
  "--manifest-path",
  "--namespace",
  "--prefix",
  "--profile",
  "--project",
  "--region",
  "--repo",
  "--subscription",
]);

/** Steps of a chain that only set the scene; left out when the chain has another. */
const NOISE = new Set([
  "cd",
  "pushd",
  "popd",
  "export",
  "set",
  "echo",
  "printf",
  "true",
  "false",
  ":",
  "sleep",
]);

interface Token {
  text: string;
  quoted: boolean;
}

/** One shell command line in words and the operators between commands. A heredoc's body is cut off. */
function tokenize(command: string): (Token | null)[] {
  const heredoc = /<<-?\s*['"]?\w/.exec(command);
  const cut = heredoc ? command.indexOf("\n", heredoc.index) : -1;
  const text = cut < 0 ? command : command.slice(0, cut);
  const out: (Token | null)[] = [];
  let word = "";
  let quoted = false;
  let open = false;
  const end = () => {
    if (open) out.push({ text: word, quoted });
    word = "";
    quoted = false;
    open = false;
  };
  for (let i = 0; i < text.length; i++) {
    const c = text[i]!;
    if (c === "\\") {
      word += text[i + 1] ?? "";
      open = true;
      i++;
    } else if (c === "'" || c === '"') {
      const close = text.indexOf(c, i + 1);
      const stop = close < 0 ? text.length : close;
      word += text.slice(i + 1, stop);
      quoted = true;
      open = true;
      i = stop;
    } else if (c === " " || c === "\t") {
      end();
    } else if (c === "&" && (word.endsWith(">") || text[i + 1] === ">")) {
      word += c; // a redirect: 2>&1, &>file
      open = true;
    } else if ("\n;&|()".includes(c)) {
      end();
      out.push(null);
    } else {
      word += c;
      open = true;
    }
  }
  end();
  return out;
}

function segments(tokens: (Token | null)[]): Token[][] {
  const out: Token[][] = [[]];
  for (const t of tokens) {
    if (t === null) out.push([]);
    else out[out.length - 1]!.push(t);
  }
  return out.filter((s) => s.length);
}

function within(root: string, path: string): boolean {
  const rel = relative(root, path);
  return rel === "" || (rel !== ".." && !rel.startsWith(`..${sep}`) && !isAbsolute(rel));
}

/** The class of one path as the call names it; never the path. */
export function pathClass(raw: string, where: ShapeContext): PathClass {
  if (/^(~|\$HOME\b|\$\{HOME\})/.test(raw)) return "home";
  const path = resolve(where.cwd, raw);
  if (where.roots.some((root) => within(resolve(root), path))) return "repo-relative";
  if (!isAbsolute(raw)) return "outside-repo";
  return within(resolve(where.home), path) ? "home" : "absolute";
}

/** The widest class of the paths, or undefined without one. */
export function widest(classes: PathClass[]): PathClass | undefined {
  let best = -1;
  for (const c of classes) best = Math.max(best, REACH.indexOf(c));
  return best < 0 ? undefined : REACH[best];
}

/**
 * Whether a shell word names a path: it starts like one (`/`, `~`, `./`, `../`, `$HOME`), also after a redirect or
 * as an option's value. A bare `src/x` is not told from an API route or a branch (`gh api repos/x`, `origin/main`),
 * so it gets no class.
 */
function pathWord(token: Token): string | undefined {
  let text = token.text.replace(/^(\d*>>?|&>|<)/, "");
  if (text.startsWith("&")) return undefined; // 2>&1
  if (/^--?[A-Za-z0-9-]+=/.test(text)) text = text.slice(text.indexOf("=") + 1);
  if (!text || text.includes("://")) return undefined;
  return /^(\/|~|\.\.?(\/|$)|\$HOME\b|\$\{HOME\})/.test(text) ? text : undefined;
}

/** The program a word runs: its name, the name of a standard bin folder's program, or `<script>`. */
function program(word: string): string | undefined {
  if (word.includes("/")) return BIN_DIRS.has(dirname(word)) ? program(basename(word)) : SCRIPT;
  return PROGRAM.test(word) ? word : undefined;
}

/** A command's words after its variable assignments and wrappers (`FOO=1 sudo -u x git push` is `git push`). */
function commandWords(words: Token[]): Token[] {
  let i = 0;
  while (i < words.length) {
    const w = words[i]!;
    if (!w.quoted && ASSIGNMENT.test(w.text)) i++;
    else if (!w.quoted && WRAPPERS.has(w.text)) {
      i++;
      while (i < words.length && words[i]!.text.startsWith("-"))
        i += WRAPPER_VALUES.has(words[i]!.text) ? 2 : 1;
    } else break;
  }
  return words.slice(i);
}

/** The subcommand at `i` after the options before it, and where the search went on; undefined without one. */
function subcommand(words: Token[], i: number): { name?: string; next: number } {
  let j = i;
  while (j < words.length && words[j]!.text.startsWith("-") && !words[j]!.quoted)
    j += FLAG_VALUES.has(words[j]!.text) ? 2 : 1;
  const w = words[j];
  if (!w || w.quoted || !SUBCOMMAND.test(w.text)) return { next: j };
  return { name: w.text, next: j + 1 };
}

/** One command of a chain: `program [subcommand [subcommand]] [path:<class>]`; undefined without a program. */
function segmentShape(words: Token[], where: ShapeContext): string | undefined {
  const rest = commandWords(words);
  const first = rest[0];
  if (!first) return undefined;
  const name = program(first.text);
  if (!name) return undefined;
  const parts = [name];
  let i = 1;
  if (SUBCOMMANDS.has(name)) {
    const sub = subcommand(rest, i);
    if (sub.name) {
      parts.push(sub.name);
      i = sub.next;
      if (nests(name, sub.name)) {
        const nested = subcommand(rest, i);
        if (nested.name) {
          parts.push(nested.name);
          i = nested.next;
        }
      }
    }
  }
  const paths = rest.slice(i).flatMap((t) => {
    const p = pathWord(t);
    return p === undefined ? [] : [pathClass(p, where)];
  });
  if (name === SCRIPT) paths.push(pathClass(first.text, where));
  const reach = widest(paths);
  return reach ? `${parts.join(" ")} path:${reach}` : parts.join(" ");
}

/** A shell command line's shape: each command's shape (scene-setting steps left out), at most three, joined by ` + `. */
export function shellShape(command: string, where: ShapeContext): string {
  const shapes: string[] = [];
  for (const words of segments(tokenize(command))) {
    const shape = segmentShape(words, where);
    if (shape && !shapes.includes(shape)) shapes.push(shape);
  }
  const kept = shapes.filter((s) => !NOISE.has(s.split(" ")[0]!));
  const chosen = (kept.length ? kept : shapes).slice(0, MAX_SEGMENTS);
  return chosen.length ? chosen.join(" + ") : UNKNOWN_SHELL;
}

const safe = (name: string | null | undefined): string => (name && NAME.test(name) ? name : "other");

/**
 * The shape of a tool call: `mcp:<server>:<tool>` for an MCP tool (`tempa/<endpoint>` as the server for Tempa's
 * proxy), the command's shape for a shell, else the tool's name with the class of the paths it names.
 */
export function commandShape(tool: NormalisedTool, where: ShapeContext): string {
  if (tool.kind === "mcp" && tool.mcp) {
    const server = tool.mcp.endpoint ? `tempa/${safe(tool.mcp.endpoint)}` : safe(tool.mcp.server);
    return `mcp:${server}:${safe(tool.mcp.tool)}`;
  }
  const input = (tool.input ?? {}) as Record<string, unknown>;
  if (tool.kind === "shell") {
    const command = shellCommandOf(input);
    return command === undefined ? UNKNOWN_SHELL : shellShape(command, where);
  }
  const name = safe(tool.name);
  const reach = widest(toolPaths(tool.name, input).map((p) => pathClass(p, where)));
  return reach ? `${name} path:${reach}` : name;
}
