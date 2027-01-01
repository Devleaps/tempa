// What a pull request consists of (docs/telemetry.md "From a commit to its sessions"): the commits on its branch, and
// the commits it was merged as. Read by the background worker from what this clone knows; it never fetches, so a push
// or a merge by someone else is seen after the person's next fetch or pull.
import type { Context } from "../context.js";
import { gitInfo } from "../git.js";
import type { TrailPullRequest } from "./capture.js";
import { trailStates, writeTrailState } from "./capture.js";
import { MAX_COMMITS } from "./commits.js";
import type { Commit } from "./history.js";
import { between, defaultBranch, mergeBase, patchIdOf, tips } from "./history.js";
import { queueReport } from "./reports.js";
import { userOf } from "./send.js";

const MAX_NEW_COMMITS = 500;

interface Merged {
  how: "merge" | "squash" | "rebase";
  commits: { sha: string; source_sha?: string }[];
}

/** How new commits on the base branch contain the pull request; undefined when they do not. Pure. */
export function mergedAs(
  own: Commit[],
  head: string,
  squash: string | undefined,
  news: Commit[],
): Merged | undefined {
  const mergeOf = (sha: string | undefined) =>
    news.find(({ parents }) => parents.slice(1).includes(sha ?? ""));
  const merge = mergeOf(head);
  if (merge) return { how: "merge", commits: [{ sha: merge.sha }] };
  const ids = new Set(own.map(({ sha }) => sha));
  const others = news.filter(({ sha }) => !ids.has(sha));
  const one = squash && others.find(({ patch_id }) => patch_id === squash);
  if (one) return { how: "squash", commits: [{ sha: one.sha }] };
  const changes = own.filter(({ parents }) => parents.length < 2);
  const replayed = changes.flatMap(({ sha, patch_id }) => {
    const copy = patch_id && others.find((other) => other.patch_id === patch_id);
    return copy ? [{ sha: copy.sha, source_sha: sha }] : [];
  });
  return changes.length && replayed.length === changes.length
    ? { how: "rebase", commits: replayed }
    : undefined;
}

class Pull {
  constructor(
    private readonly ctx: Context,
    private readonly session: string,
    private readonly pr: TrailPullRequest,
    private readonly about: NonNullable<TrailPullRequest["about"]>,
  ) {}

  private report(more: Record<string, unknown>): void {
    const { ctx, pr, about } = this;
    const user = userOf(ctx, about.login);
    const body = {
      repo: about.repo,
      pr_number: pr.number,
      harness: about.harness,
      head_sha: pr.head,
      ...more,
    };
    const report = { path: "/decision-trails/commits", session: this.session, login: about.login, body };
    queueReport(ctx, { ...report, ...(user ? { user } : {}) });
  }

  /** The branch as it was pushed; before the first report also as it is here. */
  check(): void {
    const { pr, about } = this;
    const remote = gitInfo(about.root)?.remoteName;
    const base = remote && (about.base ?? defaultBranch(about.root, remote));
    if (!base || !pr.branch) return;
    const [pushed, local, onto] = [
      `refs/remotes/${remote}/${pr.branch}`,
      `refs/heads/${pr.branch}`,
      `refs/remotes/${remote}/${base}`,
    ];
    const now = tips(about.root, [pushed, local, onto]);
    const baseTip = now[onto];
    if (!baseTip) return;
    this.reportCommits(base, baseTip, now[pushed] ?? (pr.head ? undefined : now[local]));
    if (pr.head && pr.start && pr.checked !== baseTip) this.reportMerge(pr.head, pr.start, baseTip);
  }

  private reportCommits(base: string, baseTip: string, head: string | undefined): void {
    const { pr, about } = this;
    if (!head || head === pr.head) return;
    const all = between(about.root, baseTip, head, MAX_COMMITS + 1);
    const start = mergeBase(about.root, baseTip, head);
    if (!all.length || !start) return;
    Object.assign(pr, { head, start });
    delete pr.checked;
    const commits = all.slice(-MAX_COMMITS).map(({ sha, patch_id, parents, at }) => ({
      sha,
      ...(patch_id ? { patch_id } : {}),
      merge: parents.length > 1,
      committed_at: new Date(at * 1000).toISOString(),
    }));
    this.report({ kind: "commits", base, truncated: all.length > MAX_COMMITS, commits });
  }

  private reportMerge(head: string, start: string, baseTip: string): void {
    const { root } = this.about;
    const news = between(root, this.pr.checked ?? start, baseTip, MAX_NEW_COMMITS);
    this.pr.checked = baseTip;
    if (!news.length) return;
    const own = between(root, start, head, MAX_COMMITS);
    const merged = mergedAs(own, head, patchIdOf(root, start, head), news);
    // Fast-forwarded: the base branch has the very commits, so there is nothing else to report.
    if (merged) this.report({ kind: "merged", ...merged });
    if (merged || news.some(({ sha }) => sha === head)) this.pr.merged = true;
  }
}

/** Queue what is new about the pull requests the sessions on this machine created. */
export function reportPulls(ctx: Context): void {
  for (const { session, state } of trailStates(ctx)) {
    const before = JSON.stringify(state);
    for (const pr of state.prs) if (pr.about && !pr.merged) new Pull(ctx, session, pr, pr.about).check();
    if (JSON.stringify(state) !== before) writeTrailState(ctx, session, state);
  }
}
