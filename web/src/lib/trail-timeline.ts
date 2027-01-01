/**
 * The timeline of a pull request or a session, as tempa-api reads it from the stored trails (docs/telemetry.md "The
 * timeline"). Types for its endpoints, the filters in the address, and what the pages say about an entry. Pure.
 *
 * Every text is what a developer, an agent or a tool wrote: data, never markup. The pages render it as text.
 */
import type { TrailVerification } from "./decision-trail";
import { harnessLabel } from "./harness";

export const ENTRY_KINDS = [
  "prompt",
  "answer",
  "reasoning",
  "question",
  "reply",
  "edit",
  "command",
  "tool",
  "decision",
  "commit",
  "push",
  "check",
  "declaration",
  "merge",
  "missing",
  "note",
] as const;
export type EntryKind = (typeof ENTRY_KINDS)[number];

export const KIND_LABELS: Record<EntryKind, string> = {
  prompt: "Prompt",
  answer: "Message",
  reasoning: "Reasoning",
  question: "Question",
  reply: "Answer",
  edit: "Edit",
  command: "Command",
  tool: "Tool call",
  decision: "Tempa decision",
  commit: "Commit",
  push: "Push",
  check: "Check",
  declaration: "Declaration",
  merge: "Merge",
  missing: "Missing",
  note: "Note",
};

export interface EntryResult {
  id: string;
  text: string;
  /** The full length, where the text was cut. */
  length: number | null;
  error: boolean;
  at: string | null;
}

export interface TimelineEntry {
  id: string;
  kind: EntryKind;
  at: string | null;
  /** Whose clock `at` is from. */
  clock: "computer" | "tempa" | "host" | null;
  actor: "person" | "agent" | "subagent" | "harness" | "tempa" | "host" | "unknown";
  name: string | null;
  /** The `key` of its session. */
  session: string | null;
  text: string;
  length: number | null;
  tool: string | null;
  refused: boolean;
  reasoning: "recorded" | "summary" | "withheld" | null;
  commits: string[];
  facts: Record<string, unknown>;
  result: EntryResult | null;
}

export interface TimelineSession {
  key: string;
  /** Null: only the pull request's trail has it. */
  trail_id: string | null;
  session_id: string;
  harness: string;
  captured_by: string | null;
  status: "complete" | "incomplete" | "in_progress" | "pull_request_only";
  entries: number;
  reasoning: Partial<Record<"recorded" | "summary" | "withheld", number>>;
  /** Records of the harness's own that are not in the timeline. */
  not_shown: number;
}

export interface Timeline {
  sessions: TimelineSession[];
  verification: { ok: boolean; chains: (TrailVerification & { chain: string; session: string | null })[] };
  kinds: Partial<Record<EntryKind, number>>;
  commits: string[];
  commits_reported: boolean;
  total: number;
  entries: TimelineEntry[];
  next_after: number | null;
}

export interface OpenedEntry {
  entry: TimelineEntry;
  sessions: TimelineSession[];
  originals: {
    chain: "session" | "pull_request";
    part: { seq: number; hash: string; prev_hash: string; content_sha256: string | null };
    line: number | null;
    record: unknown;
  }[];
}

export type TimelineQuery = {
  kind?: string[];
  session?: string;
  commit?: string;
  after?: number;
  limit?: number;
};

type Param = string | string[] | undefined;
/** The address of a page with a timeline. */
export type TimelineParams = {
  id?: string;
  kind?: Param;
  session?: Param;
  commit?: Param;
  after?: Param;
};

export const PAGE = 100;

const first = (value: Param): string | undefined => (Array.isArray(value) ? value[0] : value) || undefined;

/** The filters in an address; what is no filter is left out, so an edited address shows everything. */
export function timelineQuery(params: TimelineParams): TimelineQuery {
  const asked = [params.kind ?? []].flat();
  const kind = ENTRY_KINDS.filter((one) => asked.includes(one));
  const session = first(params.session);
  const commit = first(params.commit);
  const after = first(params.after);
  return {
    ...(kind.length ? { kind } : {}),
    ...(session && session.length <= 100 ? { session } : {}),
    ...(commit && /^[0-9a-f]{7,64}$/i.test(commit) ? { commit } : {}),
    ...(after && /^\d{1,8}$/.test(after) ? { after: Number(after) } : {}),
    limit: PAGE,
  };
}

/** What the timeline is of. */
export type Subject = { pullRequest: string } | { session: string };

export function subjectPath(of: Subject): { path: string; id: string } {
  return "session" in of
    ? { path: "/evidence/decision-trails/session", id: of.session }
    : { path: "/evidence/decision-trails/trail", id: of.pullRequest };
}

/** The same page from the entry after `after`, with the filters kept. */
export function timelineHref(of: Subject, query: TimelineQuery, after: number): string {
  const { path, id } = subjectPath(of);
  const search = new URLSearchParams({ id });
  for (const kind of query.kind ?? []) search.append("kind", kind);
  if (query.session) search.set("session", query.session);
  if (query.commit) search.set("commit", query.commit);
  if (after > 0) search.set("after", String(after));
  return `${path}?${search}#timeline`;
}

/** Where one entry is read in full, with its original record. */
export function entryHref(of: Subject, entry: string): string {
  const search = new URLSearchParams("session" in of ? { session: of.session } : { trail: of.pullRequest });
  search.set("entry", entry);
  return `/evidence/decision-trails/entry?${search}`;
}

const ACTORS: Record<TimelineEntry["actor"], string> = {
  person: "Person",
  agent: "Agent",
  subagent: "Subagent",
  harness: "Added by",
  tempa: "Tempa",
  host: "Git host",
  unknown: "Not known who or what",
};

/** Who or what an entry came from. */
export function actorLabel(entry: Pick<TimelineEntry, "actor" | "name">): string {
  const named = entry.actor === "agent" || entry.actor === "harness";
  const name = entry.name && named ? harnessLabel(entry.name) : entry.name;
  return name ? `${ACTORS[entry.actor]} ${name}` : ACTORS[entry.actor];
}

const REASONING = {
  recorded: "As the harness recorded it, which can be a summary.",
  summary: "The harness recorded a summary.",
  withheld: "The harness recorded that there was reasoning, not what it said.",
};

const DECISIONS: Record<string, string> = {
  deny: "Refused the call",
  ask: "Asked the developer",
  allow: "Allowed the call",
  guidance: "Gave guidance",
};

const LINKS: Record<string, string> = {
  tool_call: "a tool call of the session made it",
  content: "its files are as the session left them",
  same_change: "it has the same change as a commit of the session",
};

function commitNotes(facts: Record<string, unknown>): string[] {
  const links = Array.isArray(facts.links) ? (facts.links as { how?: string }[]) : [];
  const ways = [...new Set(links.map((link) => LINKS[link.how ?? ""] ?? String(link.how)))];
  return [
    ...(ways.length ? [`Linked because ${ways.join("; ")}`] : []),
    ...(facts.declared === true ? ["Declared by a person"] : []),
  ];
}

/** What is worth saying about an entry next to its text. */
export function entryNotes(entry: TimelineEntry): string[] {
  const { facts } = entry;
  const notes: string[] = [];
  if (entry.reasoning) notes.push(REASONING[entry.reasoning]);
  if (entry.refused) notes.push("Not carried out");
  if (entry.kind === "decision") notes.push(DECISIONS[String(facts.decision)] ?? String(facts.decision));
  if (entry.kind === "commit") notes.push(...commitNotes(facts));
  if (entry.kind === "check") notes.push(`${String(facts.state)}, with the setting ${String(facts.value)}`);
  if (entry.kind === "declaration")
    notes.push(facts.kind === "no_agent" ? "Made without an agent" : "Made with an agent, trail missing");
  if (typeof facts.reported_by === "string") notes.push(`Reported by the computer of ${facts.reported_by}`);
  if (!entry.at) notes.push("No time recorded; shown where it belongs");
  return notes;
}

/** What a session's harness gave of its reasoning. */
export function reasoningLabel(session: Pick<TimelineSession, "reasoning">): string {
  const { recorded = 0, summary = 0, withheld = 0 } = session.reasoning;
  if (!recorded && !summary && !withheld) return "none recorded";
  return [
    recorded ? `${recorded} recorded` : null,
    summary ? `${summary} as a summary` : null,
    withheld ? `${withheld} without the text` : null,
  ]
    .filter(Boolean)
    .join(", ");
}

const CHAINS: Record<string, string> = {
  session: "a session's transcript",
  session_commits: "a session's commits",
  pull_request: "the pull request's transcript",
  pull_request_commits: "the pull request's commits",
};

/** The hash chains that do not hold, in words. */
export function brokenChains({
  verification,
  sessions,
}: Pick<Timeline, "verification" | "sessions">): string[] {
  return verification.chains
    .filter((chain) => !chain.ok)
    .map((chain) => {
      const session = sessions.find((one) => one.key === chain.session);
      const where = session ? ` (session ${session.session_id.slice(0, 12)})` : "";
      return `${CHAINS[chain.chain] ?? chain.chain}${where} breaks at ${chain.broken_at}: ${chain.reason}`;
    });
}
