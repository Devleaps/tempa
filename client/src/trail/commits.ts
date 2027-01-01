// Which commits a session made (docs/telemetry.md "From a commit to its sessions"). Worked out by the background
// worker after a turn, from the transcript and git's own records; nothing is written to the repo or to a commit.
//
// A commit is linked to a session when a tool call of it made the commit (`tool_call`), when the commit holds a file
// exactly as the session left it (`content`), or when it is the same change as a commit that is linked
// (`same_change`: rebased, cherry-picked). Anything else stays unlinked: nothing here guesses.
import { realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";

import type { Context } from "../context.js";
import { currentBranch, gitInfo } from "../git.js";
import type { EndedCall, OpenCall } from "./calls.js";
import { readCalls } from "./calls.js";
import type { Commit, Step } from "./history.js";
import { blobOf, commits, inHead, madeCommit, steps } from "./history.js";
import type { SessionFile, Track, WorkerLock } from "./store.js";
import { LockLost, MAX_PART_AGE_MS, sessions, writeSessionFile, queueReport } from "./store.js";

/** The most commits one request carries, as tempa-api takes them. */
export const MAX_COMMITS = 250;
const MAX_ENDED = 200;
const MAX_EDITS = 1000;
const MAX_FILES = 3000;
const MAX_LINKS = 1000;
const MAX_FILE_BYTES = 10 * 1024 * 1024;
/** How much later than the turn's end a file may say it was written and still be the agent's. */
const CLOCK_SLACK_MS = 1000;

export type How = "tool_call" | "content" | "same_change";

/** A file the agent edited, and the end of the turn it did that in. */
interface EditedFile {
  path: string;
  at: number;
  turn: number;
}

/** A file as a turn of the session left it. */
interface LeftFile {
  root: string;
  path: string;
  blob: string;
  at: number;
}

/** A commit this session is linked to. */
interface Linked {
  root: string;
  repo: string;
  sha: string;
  how: How;
  patch_id?: string;
  at: number;
}

/** What a session did that commits can be linked to. */
export interface SessionWork {
  open: Record<string, OpenCall>;
  ended: EndedCall[];
  edited: EditedFile[];
  files: LeftFile[];
  links: Linked[];
  /** Per checkout what was compared last, so nothing is compared twice. */
  compared: Record<string, string>;
}

export const noWork = (): SessionWork => ({
  open: {},
  ended: [],
  edited: [],
  files: [],
  links: [],
  compared: {},
});

const expand = (dir: string) => (/^~(?=[\\/]|$)/.test(dir) ? join(homedir(), dir.slice(1)) : dir);

/** Add what new transcript lines say, read at the end of the turn `turn`. */
export function noteLines(before: SessionWork | undefined, lines: string[], root: string, turn: number) {
  const work = before ?? noWork();
  const seen = readCalls(lines, work.open);
  const edited = new Map(work.edited.map((one) => [one.path, one]));
  for (const { path, dir, at } of seen.edits) {
    const full = resolve(dir ?? root, expand(path));
    edited.set(full, { path: full, at, turn });
  }
  return {
    ...work,
    open: seen.open,
    ended: [...work.ended, ...seen.ended].slice(-MAX_ENDED),
    edited: [...edited.values()].slice(-MAX_EDITS),
  };
}

interface Checkout {
  root: string;
  /** The remote's URL: without one there is no repo to name. */
  remote: string;
}

/** What git says, asked once per worker run. */
class Git {
  private readonly checkouts = new Map<string, Checkout | undefined>();
  private readonly reflogs = new Map<string, Step[]>();

  checkout(dir: string): Checkout | undefined {
    if (!this.checkouts.has(dir)) {
      const info = gitInfo(dir);
      this.checkouts.set(dir, info?.remote ? { root: info.root, remote: info.remote } : undefined);
    }
    return this.checkouts.get(dir);
  }

  steps(root: string): Step[] {
    const known = this.reflogs.get(root) ?? steps(root);
    this.reflogs.set(root, known);
    return known;
  }
}

/** One session under one login, and the links found for it in this run. */
class Linker {
  private readonly found: { link: Linked; body: Record<string, unknown> }[] = [];

  constructor(
    private readonly ctx: Context,
    private readonly git: Git,
    private readonly track: Track,
    private readonly work: SessionWork,
  ) {}

  run(): { repo: string; commits: Record<string, unknown>[] }[] {
    const { work } = this;
    for (const call of work.ended) this.linkCall(call);
    work.ended = [];
    for (const file of work.edited) this.keepFile(file);
    work.edited = [];
    this.forgetOld();
    const roots = new Set([...work.files, ...work.links].map(({ root }) => root));
    for (const root of roots) this.compare(root);
    const repos = new Map<string, Record<string, unknown>[]>();
    for (const { link, body } of this.found) repos.set(link.repo, [...(repos.get(link.repo) ?? []), body]);
    return [...repos].map(([repo, list]) => ({ repo, commits: list }));
  }

  private forgetOld(): void {
    const { work } = this;
    const recent = ({ at }: { at: number }) => this.ctx.now() - at < MAX_PART_AGE_MS;
    work.files = work.files.filter(recent).slice(-MAX_FILES);
    work.links = work.links.filter(recent).slice(-MAX_LINKS);
  }

  private add(checkout: Checkout, commit: Commit, how: How, more: Record<string, unknown> = {}): void {
    const { root, remote: repo } = checkout;
    const { sha, patch_id } = commit;
    if (this.work.links.some((link) => link.repo === repo && link.sha === sha && link.how === how)) return;
    const link = { root, repo, sha, how, ...(patch_id ? { patch_id } : {}), at: this.ctx.now() };
    const branch = inHead(root, sha) ? currentBranch(root) : undefined;
    const body = {
      ...{ sha, how },
      ...(branch ? { branch } : {}),
      ...(patch_id ? { patch_id } : {}),
      committed_at: new Date(commit.at * 1000).toISOString(),
      // what the session did up to here is there once this part and the ones before it arrived
      ...(this.track.next_seq > 1 ? { part_seq: this.track.next_seq - 1 } : {}),
      ...more,
    };
    this.work.links.push(link);
    this.found.push({ link, body });
  }

  /** The commits a shell call made: in one of its folders, while it ran, and named in its output if it names any. */
  private linkCall(call: EndedCall): void {
    const base = resolve(this.track.place.root, expand(call.dirs[0] ?? "."));
    const dirs = [
      this.track.place.root,
      base,
      ...call.dirs.slice(1).map((dir) => resolve(base, expand(dir))),
    ];
    const checkouts = new Map(
      dirs.flatMap((dir) => {
        const checkout = this.git.checkout(dir);
        return checkout ? [[checkout.root, checkout] as const] : [];
      }),
    );
    for (const checkout of checkouts.values()) {
      const made = this.git.steps(checkout.root).filter((step) => during(step, call) && madeCommit(step));
      const named = made.filter(({ sha }) => call.ids.some((id) => sha.startsWith(id)));
      const ownWord = named.length ? named : made.filter((step) => quietly(step, call));
      for (const commit of commits(
        checkout.root,
        ownWord.map(({ sha }) => sha),
      ))
        this.add(checkout, commit, "tool_call");
    }
  }

  /** Remember a file as the turn left it, unless it was written again since: then nobody knows how it was. */
  private keepFile({ path, at, turn }: EditedFile): void {
    try {
      const { mtimeMs, size } = statSync(path);
      if (mtimeMs > turn + CLOCK_SLACK_MS || size > MAX_FILE_BYTES) return;
      const real = join(realpathSync(dirname(path)), basename(path));
      const root = this.git.checkout(dirname(path))?.root;
      if (!root) return;
      const inRepo = relative(root, real).split(sep).join("/");
      const blob = isAbsolute(inRepo) || inRepo.startsWith("../") ? undefined : blobOf(root, inRepo);
      const { files } = this.work;
      if (!blob || files.some((f) => f.root === root && f.path === inRepo && f.blob === blob)) return;
      files.push({ root, path: inRepo, blob, at });
    } catch {
      // the file is gone
    }
  }

  /** Compare the commits this checkout saw since with what the session left and with the commits it is linked to. */
  private compare(root: string): void {
    const { work } = this;
    const checkout = this.git.checkout(root);
    if (!checkout) return;
    const [files, links] = [work.files, work.links].map((all) => all.filter((one) => one.root === root)) as [
      LeftFile[],
      Linked[],
    ];
    const since = Math.floor(Math.min(...[...files, ...links].map(({ at }) => at)) / 1000);
    const recent = this.git.steps(root).filter(({ at }) => at >= since);
    const state = [recent[0]?.sha, recent[0]?.at, recent.length, files.length, links.length].join(" ");
    if (work.compared[root] === state) return;
    for (const commit of commits(
      root,
      recent.map(({ sha }) => sha),
    ))
      this.match(checkout, commit, files);
    work.compared[root] = state;
  }

  private match(checkout: Checkout, commit: Commit, files: LeftFile[]): void {
    const same = this.work.links.filter((link) => link.repo === checkout.remote);
    if (same.some((link) => link.sha === commit.sha)) return;
    const source = same.find(
      (link) =>
        link.how !== "same_change" && link.patch_id !== undefined && link.patch_id === commit.patch_id,
    );
    if (source) return this.add(checkout, commit, "same_change", { source_sha: source.sha });
    const matched = commit.files.filter(([path, blob]) =>
      files.some((f) => f.path === path && f.blob === blob && Math.floor(f.at / 1000) <= commit.at),
    ).length;
    const counts = { files_matched: matched, files_changed: commit.files.length };
    if (matched) this.add(checkout, commit, "content", counts);
  }
}

const during = (step: Step, call: EndedCall) =>
  step.at >= Math.floor(call.from / 1000) && step.at <= Math.ceil(call.to / 1000);

/** A call that makes commits, worked, and names none: `git commit --quiet`, or a merge, which never names it. */
const quietly = (step: Step, call: EndedCall) =>
  call.commits && !call.failed && (!call.ids.length || /: Merge made\b/.test(step.what));

function linkTrack(ctx: Context, git: Git, session: SessionFile, track: Track): void {
  if (!track.work) return;
  for (const { repo, commits: list } of new Linker(ctx, git, track, track.work).run())
    for (let at = 0; at < list.length; at += MAX_COMMITS)
      queueReport(ctx, {
        path: "/session-trails/commits",
        session: session.session_id,
        login: track.login,
        ...(track.user ? { user: track.user } : {}),
        body: {
          session_id: session.session_id,
          harness: session.harness,
          repo,
          commits: list.slice(at, at + MAX_COMMITS),
        },
      });
}

/** Link every session to the commits it can be linked to now, and queue what is new. */
export function linkCommits(ctx: Context, lock: WorkerLock): void {
  const git = new Git();
  for (const session of sessions(ctx)) {
    const tracks = Object.values(session.tracks).filter(({ work }) => work);
    if (!tracks.length) continue;
    const before = JSON.stringify(session);
    for (const track of tracks) linkTrack(ctx, git, session, track);
    if (!lock.held()) throw new LockLost();
    if (JSON.stringify(session) !== before) writeSessionFile(ctx, session);
  }
}
