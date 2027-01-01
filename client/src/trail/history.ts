// What git itself recorded, read for the links between sessions and commits: the reflog, a commit's files and its
// patch id. Only reads, never fetches, and runs none of the repo's own diff programs. Everything answers empty when
// git fails.
import { execFileSync } from "node:child_process";

const TIMEOUT_MS = 20_000;
const MAX_OUTPUT = 128 * 1024 * 1024;
const MAX_REFLOG = 300;
/** The same commit gives the same patch id on every machine, whatever the person configured. */
const DIFF = [
  ...["--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--diff-algorithm=myers", "-U3"],
  ...["--full-index", "--src-prefix=a/", "--dst-prefix=b/"],
];

function git(root: string, args: string[], input?: string | Buffer): Buffer | undefined {
  try {
    return execFileSync("git", ["-C", root, ...args], {
      input: input ?? "",
      stdio: ["pipe", "pipe", "ignore"],
      timeout: TIMEOUT_MS,
      maxBuffer: MAX_OUTPUT,
      env: { ...process.env, GIT_OPTIONAL_LOCKS: "0", GIT_NO_LAZY_FETCH: "1", GIT_TERMINAL_PROMPT: "0" },
    });
  } catch {
    return undefined;
  }
}

const lines = (out: Buffer | undefined) => (out?.toString("utf8") ?? "").split("\n").filter(Boolean);

/** A step of this checkout's HEAD. */
export interface Step {
  sha: string;
  /** When, in seconds. */
  at: number;
  what: string;
}

/** The last steps of this checkout's HEAD, the newest first. */
export function steps(root: string): Step[] {
  const format = "--format=%H%x00%gd%x00%gs";
  const args = ["log", "-g", "--no-show-signature", "--date=unix", `-n${MAX_REFLOG}`, format, "HEAD", "--"];
  return lines(git(root, args)).flatMap((line) => {
    const [sha = "", when = "", what = ""] = line.split("\0");
    const at = /@\{(\d+)\}$/.exec(when)?.[1];
    return at ? [{ sha, at: Number(at), what }] : [];
  });
}

/**
 * Whether the step made a new commit. Not one that moved HEAD to a commit there was (a checkout, a fast-forward), and
 * not one that replayed a commit as it was (a rebase's pick, a cherry-pick): whoever replays a change did not make it.
 */
export const madeCommit = ({ what }: Step): boolean =>
  /^(?:commit(?: \([a-z-]+\))?:|rebase(?: -i)? \((?:continue|squash|fixup|edit)\):|revert:|am:|(?:merge|pull)\b.*: Merge made\b)/.test(
    what,
  );

/** What a commit is, as far as it says anything about a session. */
export interface Commit {
  sha: string;
  parents: string[];
  /** When it was committed, in seconds. */
  at: number;
  /** Absent for a merge and for a commit without changes. */
  patch_id?: string;
  /** The files it changed with their content's id, without those it deleted. */
  files: [path: string, blob: string][];
}

function patchIds(root: string, shas: string[]): Map<string, string> {
  const patches = git(root, ["diff-tree", "--stdin", "-r", "--root", "-p", ...DIFF], `${shas.join("\n")}\n`);
  const ids = patches && git(root, ["patch-id", "--stable"], patches);
  return new Map(
    lines(ids).map((line) => {
      const [id = "", sha = ""] = line.split(" ");
      return [sha, id];
    }),
  );
}

function filesOf(root: string, shas: string[]): Map<string, Commit["files"]> {
  const args = ["-c", "core.quotePath=false", "diff-tree", "--stdin", "-r", "--root", "--raw"];
  const out = git(root, [...args, "--no-renames", "--no-abbrev"], `${shas.join("\n")}\n`);
  const found = new Map<string, Commit["files"]>();
  let current: Commit["files"] = [];
  for (const line of lines(out)) {
    const change = /^:\d+ \d+ [0-9a-f]+ ([0-9a-f]+) [A-Z]\t(.+)$/.exec(line);
    if (change?.[1] && change[2]) {
      if (!/^0+$/.test(change[1])) current.push([change[2], change[1]]);
    } else found.set(line.trim(), (current = []));
  }
  return found;
}

const COMMIT = "--format=%H %ct %P";

function commitsOf(out: Buffer | undefined): Omit<Commit, "files">[] {
  return lines(out).map((line) => {
    const [sha = "", at = "0", ...parents] = line.split(" ");
    return { sha, at: Number(at), parents: parents.filter(Boolean) };
  });
}

function described(root: string, found: Omit<Commit, "files">[]): Commit[] {
  const shas = found.filter(({ parents }) => parents.length < 2).map(({ sha }) => sha);
  if (!shas.length) return found.map((one) => ({ ...one, files: [] }));
  const [ids, files] = [patchIds(root, shas), filesOf(root, shas)];
  return found.map((one) => {
    const patch_id = ids.get(one.sha);
    return { ...one, files: files.get(one.sha) ?? [], ...(patch_id ? { patch_id } : {}) };
  });
}

/** These commits, as far as the repo still has them. */
export function commits(root: string, shas: string[]): Commit[] {
  if (!shas.length) return [];
  const args = ["log", "--no-walk=unsorted", "--no-show-signature", "--ignore-missing", "--stdin", COMMIT];
  return described(root, commitsOf(git(root, args, `${[...new Set(shas)].join("\n")}\n`)));
}

/** The newest `max` commits of `to` that `from` does not have, the oldest first. */
export function between(root: string, from: string, to: string, max: number): Commit[] {
  const args = ["log", "--no-show-signature", "--topo-order", `-n${max}`, COMMIT, `${from}..${to}`, "--"];
  return described(root, commitsOf(git(root, args)).reverse());
}

/** The patch id of everything that changed from one commit to another, as a squash merge makes it. */
export function patchIdOf(root: string, from: string, to: string): string | undefined {
  const patch = git(root, ["diff-tree", "-r", "-p", ...DIFF, from, to]);
  return patch?.length ? lines(git(root, ["patch-id", "--stable"], patch))[0]?.split(" ")[0] : undefined;
}

/** The commits that refs point to, by the refs' full names. */
export function tips(root: string, refs: string[]): Record<string, string> {
  const format = "--format=%(refname) %(objectname)";
  return Object.fromEntries(
    lines(git(root, ["for-each-ref", format, ...refs])).map((line) => {
      const at = line.lastIndexOf(" ");
      return [line.slice(0, at), line.slice(at + 1)];
    }),
  );
}

export const mergeBase = (root: string, a: string, b: string) => lines(git(root, ["merge-base", a, b]))[0];

/** Whether HEAD has this commit. */
export const inHead = (root: string, sha: string) =>
  git(root, ["merge-base", "--is-ancestor", sha, "HEAD"]) !== undefined;

/** The branch a remote calls its default, where this clone knows it. */
export function defaultBranch(root: string, remote: string): string | undefined {
  const head = lines(git(root, ["symbolic-ref", "--quiet", `refs/remotes/${remote}/HEAD`]))[0];
  if (head) return head.slice(`refs/remotes/${remote}/`.length);
  const known = tips(root, [`refs/remotes/${remote}/main`, `refs/remotes/${remote}/master`]);
  return ["main", "master"].find((name) => known[`refs/remotes/${remote}/${name}`]);
}

/** The id git gives a file's content now. */
export const blobOf = (root: string, path: string) => lines(git(root, ["hash-object", "--", path]))[0];
