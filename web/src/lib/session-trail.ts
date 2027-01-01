/**
 * The decision trail of a whole session, as tempa-api keeps it (docs/telemetry.md "Decision trail"): the parts the
 * CLI uploaded after each turn, and whether they are all there. Types for its endpoints and what the pages say
 * about them. Pure; the records are data, never markup.
 */
import {
  type DecisionTrail,
  type TimelineSegment,
  type TrailEntry,
  type TrailVerification,
  timeline,
} from "./decision-trail";
import type { SessionCommit } from "./trail-commits";

export type SessionStatus = "complete" | "incomplete" | "in_progress";

export interface SessionTrail {
  id: string;
  session_id: string;
  harness: string;
  repo: string | null;
  branch: string | null;
  work_item: string | null;
  node: string | null;
  captured_by: string | null;
  status: SessionStatus;
  ended: boolean;
  parts: number;
  last_seq: number;
  /** Part numbers up to the last one that never arrived. */
  missing: number;
  /** Gaps the CLI reported: what it could not keep or send. */
  gaps: number;
  size_bytes: number;
  has_content: boolean;
  /** Belongs to a pull request or made a commit, so it is kept as long as a pull request's trail. */
  linked: boolean;
  created_at: string;
  updated_at: string;
  retain_until: string;
}

export interface SessionPart {
  seq: number;
  kind: "content" | "gap" | "end";
  reason: string | null;
  agent_id: string | null;
  agent_type: string | null;
  entries: number;
  size_bytes: number;
  redactions: number;
  lost_bytes: number;
  hash: string;
  created_at: string;
}

export interface SessionTrailList {
  sessions: SessionTrail[];
  total: number;
  next_before: string | null;
  retention_days: number;
  unlinked_retention_days: number;
}

export interface SessionTrailDetail extends SessionTrail {
  part_list: SessionPart[];
  /** Ranges of part numbers that never arrived, first and last. */
  missing_parts: [number, number][];
  pull_requests: (Pick<DecisionTrail, "repo" | "pr_number" | "pr_url"> & { trail_id: string })[];
  verification: TrailVerification;
  /** Absent from an API that does not link sessions to commits yet. */
  commits?: SessionCommit[];
  commits_verification?: TrailVerification;
}

export interface SessionTrailContent extends SessionTrail {
  part_list: (SessionPart & { records: unknown[] })[];
  verification: TrailVerification;
  /** The part to go on after; null: this was the last page. */
  next_after: number | null;
}

export const STATUS: Record<
  SessionStatus,
  { label: string; tone: "ok" | "err" | "neutral"; meaning: string }
> = {
  complete: { label: "complete", tone: "ok", meaning: "The session ended and every part of it arrived." },
  incomplete: { label: "incomplete", tone: "err", meaning: "Something of this session is missing." },
  in_progress: {
    label: "in progress",
    tone: "neutral",
    meaning: "No end was received yet, so it is not known whether everything is here.",
  },
};

const REASONS: Record<string, string> = {
  before_capture: "written before the trail was on",
  turned_off: "written while the trail was off",
  other_login: "written under another Tempa login",
  queue_size: "too much waited on the developer's computer",
  queue_age: "it waited too long on the developer's computer",
  line_too_long: "one line was too long to upload",
  transcript_replaced: "the transcript was cut off or replaced",
  transcript_missing: "the transcript was gone when the session ended",
  refused: "tempa-api refused the part",
};

/** Why something is not there, in words; a reason this page does not know is shown as it came. */
export function gapReason(reason: string | null): string {
  return reason ? (REASONS[reason] ?? reason.replaceAll("_", " ")) : "unknown";
}

/** "3 to 5, 9": the part numbers that never arrived. */
export function missingLabel(ranges: [number, number][]): string {
  return ranges.map(([first, last]) => (first === last ? `${first}` : `${first} to ${last}`)).join(", ");
}

/** The timeline of one page of parts, with every gap in its place and the subagents named. */
export function sessionTimeline(content: Pick<SessionTrailContent, "part_list">, after = 0): TrailEntry[] {
  let expected = after + 1;
  const segments: TimelineSegment[] = [];
  for (const part of content.part_list) {
    if (part.seq > expected) {
      const last = part.seq - 1;
      const parts = `${last > expected ? "Parts" : "Part"} ${missingLabel([[expected, last]])}`;
      segments.push({ seq: expected, records: [], missing: `${parts} never arrived` });
    }
    expected = part.seq + 1;
    segments.push({
      seq: part.seq,
      records: part.records,
      ...(part.agent_id ? { agent: part.agent_type ?? part.agent_id } : {}),
      ...(part.kind === "gap" ? { missing: `Not here: ${gapReason(part.reason)}` } : {}),
    });
  }
  return timeline({ segment_list: segments });
}

/** Where a session's trail is read, from the part after `after`. */
export function sessionHref(id: string, after = 0): string {
  const query = new URLSearchParams({ id, ...(after ? { after: String(after) } : {}) });
  return `/evidence/decision-trails/session?${query}`;
}
