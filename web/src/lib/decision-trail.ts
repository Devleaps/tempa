/**
 * The decision trail (#678): the agent's complete history for a pull request, as tempa-api keeps it. Types for
 * its endpoints, and helpers for the pages. What happened in it is the timeline's (trail-timeline.ts). Pure.
 */

import type { PullRequestCommits } from "./trail-commits";

export interface DecisionTrail {
  id: string;
  repo: string;
  pr_number: number;
  pr_url: string;
  branch: string | null;
  work_item: string | null;
  node: string | null;
  harness: string;
  captured_by: string | null;
  segments: number;
  size_bytes: number;
  has_content: boolean;
  created_at: string;
  updated_at: string;
  retain_until: string;
}

export interface DecisionTrailSegment {
  seq: number;
  trigger: "pull_request" | "push";
  session_id: string;
  harness: string;
  profile_version: string | null;
  head_sha: string | null;
  entries: number;
  size_bytes: number;
  redactions: number;
  content_sha256: string;
  prev_hash: string;
  hash: string;
  has_content: boolean;
  created_by: string;
  created_at: string;
}

export interface TrailVerification {
  ok: boolean;
  checked: number;
  broken_at: number | null;
  reason: string | null;
}

export interface DecisionTrailList {
  trails: DecisionTrail[];
  total: number;
  next_before: string | null;
  retention_days: number;
}

export interface DecisionTrailDetail extends DecisionTrail {
  verification: TrailVerification;
  segment_list: DecisionTrailSegment[];
  /** Absent from an API that does not link sessions to commits yet. */
  commits?: PullRequestCommits;
}

/** Bytes as a short size: 812 B, 14.2 KB, 3.1 MB. */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Where a trail is read: the trail page, with the work item to go back to, and the commit to narrow it to. */
export function trailHref(
  trail: Pick<DecisionTrail, "id">,
  workItem?: string | null,
  commit?: string,
): string {
  const query = new URLSearchParams({
    id: trail.id,
    ...(workItem ? { key: workItem } : {}),
    ...(commit ? { commit } : {}),
  });
  return `/evidence/decision-trails/trail?${query}`;
}

/** A 403 that is about the plan, not the role: the API's message names the plan that has it. */
export function needsPlan(detail: string): boolean {
  return /decision trail is part of the/i.test(detail);
}
