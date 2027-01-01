/**
 * The decision trail (#678): the agent's complete history for a pull request, as tempa-api keeps it. Types for
 * its endpoints, and the readable timeline the pages show of a transcript's records. Pure.
 *
 * The records are what the coding harness wrote (Claude Code's JSONL first), redacted. They are data, never
 * markup: the pages render every value as text.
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

export interface DecisionTrailContent extends DecisionTrail {
  verification: TrailVerification;
  segment_list: (DecisionTrailSegment & { records: unknown[] })[];
}

export type EntryKind =
  "prompt" | "answer" | "thinking" | "tool_call" | "tool_result" | "decision" | "missing" | "other";

/** What the timeline needs of a segment, or of a session's part (session-trail.ts). */
export interface TimelineSegment {
  seq: number;
  records: unknown[];
  /** The subagent whose work it is. */
  agent?: string;
  /** What is missing here. */
  missing?: string;
}

export interface TrailEntry {
  kind: EntryKind;
  at: string | null;
  /** The segment the record is in. */
  seq: number;
  text: string;
  /** A tool call's or result's tool name. */
  tool?: string;
  /** A tool call's input, as JSON text. */
  input?: string;
  /** A tool result the harness marked as an error (a denied call too). */
  error?: boolean;
  /** The subagent that did it. */
  agent?: string;
}

type Json = Record<string, unknown>;

function isObject(value: unknown): value is Json {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

/** A tool result's content as text: a string, or the text blocks of a list. */
export function resultText(content: unknown): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    return content
      .map((block) =>
        isObject(block) && typeof block.text === "string" ? block.text : JSON.stringify(block),
      )
      .join("\n");
  }
  return content === undefined ? "" : JSON.stringify(content, null, 2);
}

/** Tempa's own word on a tool call: its hook's deny, ask or guidance reasons start with "Tempa". */
export function isTempaDecision(text: string): boolean {
  return /(^|\n)\s*Tempa( \([^)]*\))?:/.test(text);
}

function blockEntries(
  record: Json,
  seq: number,
  at: string | null,
  tools: Map<string, string>,
): TrailEntry[] {
  const message = isObject(record.message) ? record.message : undefined;
  const role = typeof message?.role === "string" ? message.role : record.type;
  const content = message?.content;
  if (typeof content === "string") {
    return [{ kind: role === "assistant" ? "answer" : "prompt", at, seq, text: content }];
  }
  if (!Array.isArray(content)) return [];
  const out: TrailEntry[] = [];
  for (const block of content) {
    if (!isObject(block)) continue;
    if (block.type === "text" && typeof block.text === "string") {
      out.push({ kind: role === "assistant" ? "answer" : "prompt", at, seq, text: block.text });
    } else if (block.type === "thinking" && typeof block.thinking === "string") {
      out.push({ kind: "thinking", at, seq, text: block.thinking });
    } else if (block.type === "tool_use") {
      const name = String(block.name ?? "tool");
      tools.set(String(block.id), name);
      out.push({
        kind: "tool_call",
        at,
        seq,
        text: name,
        tool: name,
        input: JSON.stringify(block.input ?? {}, null, 2),
      });
    } else if (block.type === "tool_result") {
      const text = resultText(block.content);
      const tool = tools.get(String(block.tool_use_id));
      out.push({
        kind: isTempaDecision(text) ? "decision" : "tool_result",
        at,
        seq,
        text,
        ...(tool ? { tool } : {}),
        ...(block.is_error === true ? { error: true } : {}),
      });
    }
  }
  return out;
}

/**
 * The timeline of a trail: per record its prompts, answers, reasoning, tool calls with their full input, tool
 * results in full, and Tempa's decisions (a hook's reason in a result or a system message), oldest first.
 * Records the page cannot read (the harness's own bookkeeping) are left out; the JSON export has everything.
 */
export function timeline(content: { segment_list: TimelineSegment[] }): TrailEntry[] {
  const tools = new Map<string, string>();
  return content.segment_list.flatMap((segment) => {
    const entries = segmentEntries(segment, tools);
    return segment.agent ? entries.map((entry) => ({ ...entry, agent: segment.agent })) : entries;
  });
}

function segmentEntries(segment: TimelineSegment, tools: Map<string, string>): TrailEntry[] {
  const out: TrailEntry[] = [];
  if (segment.missing) out.push({ kind: "missing", at: null, seq: segment.seq, text: segment.missing });
  for (const record of segment.records) {
    if (!isObject(record)) continue;
    const at = typeof record.timestamp === "string" ? record.timestamp : null;
    if (record.type === "user" || record.type === "assistant") {
      out.push(...blockEntries(record, segment.seq, at, tools));
    } else if (record.type === "system" && typeof record.content === "string") {
      const text = record.content;
      out.push({ kind: isTempaDecision(text) ? "decision" : "other", at, seq: segment.seq, text });
    } else if (record.type === "tempa.omitted") {
      const bytes = typeof record.bytes === "number" ? record.bytes : 0;
      out.push({
        kind: "other",
        at,
        seq: segment.seq,
        text: `A line of ${bytes} bytes, over the upload cap`,
      });
    }
  }
  return out;
}

export const ENTRY_LABELS: Record<EntryKind, string> = {
  prompt: "Prompt",
  answer: "Agent",
  thinking: "Reasoning",
  tool_call: "Tool call",
  tool_result: "Result",
  decision: "Tempa decision",
  missing: "Missing",
  other: "Note",
};

/** Bytes as a short size: 812 B, 14.2 KB, 3.1 MB. */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Where a trail is read: the trail page, with the work item to go back to. */
export function trailHref(trail: Pick<DecisionTrail, "id">, workItem?: string | null): string {
  const query = new URLSearchParams({ id: trail.id, ...(workItem ? { key: workItem } : {}) });
  return `/evidence/decision-trails/trail?${query}`;
}

/** A 403 that is about the plan, not the role: the API's message names the plan that has it. */
export function needsPlan(detail: string): boolean {
  return /decision trail is part of the/i.test(detail);
}
