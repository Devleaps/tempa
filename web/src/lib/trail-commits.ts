/**
 * From a commit to the agent sessions that made it, as tempa-api answers (docs/telemetry.md "From a commit to its
 * sessions"). Types for its endpoints, and the words the pages use. Pure.
 */
import type { TrailVerification } from "./decision-trail";
import type { SessionStatus } from "./session-trail";
import type { Declaration } from "./trail-checks";

export type LinkWay = "tool_call" | "content" | "same_change";
export type MergeWay = "merge" | "squash" | "rebase";

/** A session a commit is linked to, and what the link rests on. */
export interface CommitSession {
  trail_id: string;
  session_id: string;
  harness: string;
  captured_by: string | null;
  work_item: string | null;
  status: SessionStatus;
  how: LinkWay;
  /** `same_change`: the linked commit with that change. */
  source_sha: string | null;
  files_matched: number | null;
  files_changed: number | null;
}

/** A commit a session is linked to, on that session's page. */
export interface SessionCommit {
  repo: string;
  sha: string;
  branch: string | null;
  how: LinkWay;
  source_sha: string | null;
  files_matched: number | null;
  files_changed: number | null;
  committed_at: string | null;
  hash: string;
}

export interface PullRequestCommit {
  sha: string;
  patch_id: string | null;
  merge: boolean;
  committed_at: string | null;
  sessions: CommitSession[];
  /** Who accounted for it without a trail, and why. */
  declaration?: Declaration | null;
}

export interface PullRequestCommits {
  /** False: no machine told which commits the pull request has. */
  reported: boolean;
  head_sha: string | null;
  base: string | null;
  truncated: boolean;
  reported_at: string | null;
  commits: PullRequestCommit[];
  unlinked: number;
  merged_as: { how: MergeWay; sha: string; source_sha: string | null }[];
  verification: TrailVerification;
}

export interface FoundCommit {
  repo: string;
  sha: string;
  linked: boolean;
  sessions: CommitSession[];
  pull_requests: {
    trail_id: string;
    repo: string;
    pr_number: number;
    pr_url: string;
    role: "commit" | MergeWay;
  }[];
}

export const shortSha = (sha: string): string => sha.slice(0, 10);

type Link = Pick<CommitSession, "how" | "source_sha" | "files_matched" | "files_changed">;

/** What a link rests on, in words. */
export function linkReason(link: Link): string {
  if (link.how === "tool_call") return "made by a tool call of the session";
  if (link.how === "same_change")
    return `the same change as ${link.source_sha ? shortSha(link.source_sha) : "a linked commit"}`;
  return `${link.files_matched} of ${link.files_changed} ${link.files_changed === 1 ? "file" : "files"} exactly as the session left ${link.files_matched === 1 ? "it" : "them"}`;
}

export const ROLES: Record<FoundCommit["pull_requests"][number]["role"], string> = {
  commit: "one of its commits",
  merge: "its merge commit",
  squash: "its squash commit",
  rebase: "one of its commits, rebased on merge",
};

/** What someone typed as a commit id; undefined when it cannot be one. */
export function commitQuery(value: string | undefined): string | undefined {
  const sha = value?.trim().toLowerCase();
  return sha && /^[0-9a-f]{7,64}$/.test(sha) ? sha : undefined;
}
