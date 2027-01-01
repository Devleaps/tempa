import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import {
  type Timeline,
  type TimelineEntry,
  type TimelineSession,
  actorLabel,
  entryHref,
  entryNotes,
  reasoningLabel,
  timelineHref,
  timelineQuery,
} from "@/lib/trail-timeline";
import { TimelineCard } from "./trail-timeline";

const A = "a".repeat(40);
const MARKUP = `<script>alert(1)</script><img src="https://example.com/x.png">`;

const entry = (more: Partial<TimelineEntry> = {}): TimelineEntry => ({
  id: "s.t1.1.1.0",
  kind: "prompt",
  at: "2026-12-01T10:00:00Z",
  clock: "computer",
  actor: "person",
  name: "robin@example.com",
  session: "t1",
  text: "Fix the invoice total",
  length: null,
  tool: null,
  refused: false,
  reasoning: null,
  commits: [],
  facts: {},
  result: null,
  ...more,
});

const session = (more: Partial<TimelineSession> = {}): TimelineSession => ({
  key: "t1",
  trail_id: "t1",
  session_id: "sess-1",
  harness: "claude-code",
  captured_by: "robin@example.com",
  status: "incomplete",
  entries: 1,
  reasoning: { withheld: 2 },
  not_shown: 7,
  ...more,
});

const timeline = (more: Partial<Timeline> = {}): Timeline => ({
  sessions: [session()],
  verification: { ok: true, chains: [] },
  kinds: { prompt: 1, command: 2 },
  commits: [A],
  commits_reported: true,
  total: 1,
  entries: [entry()],
  next_after: null,
  ...more,
});

const render = (more: Partial<Timeline> = {}, params = {}) =>
  renderToStaticMarkup(
    <TimelineCard of={{ pullRequest: "p1" }} timeline={timeline(more)} params={{ id: "p1", ...params }} />,
  );

describe("the timeline", () => {
  it("shows markup and scripts as plain text and loads no image", () => {
    const result = { id: "r", text: MARKUP, length: null, error: true, at: null };
    const html = render({ entries: [entry({ text: MARKUP }), entry({ id: "b", kind: "command", result })] });
    expect(html).not.toContain("<script");
    expect(html).not.toContain("<img");
    expect(html.match(/&lt;script&gt;alert\(1\)/g)).toHaveLength(2);
    expect(html).toContain("failed");
  });

  it("says who it came from and leads to the original record", () => {
    const html = render();
    expect(html).toContain("Person robin@example.com");
    expect(html).toContain("/evidence/decision-trails/entry?trail=p1&amp;entry=s.t1.1.1.0");
    expect(html).toContain("record of this prompt");
  });

  it("folds long output, and links to all of a text that was cut", () => {
    const html = render({ entries: [entry({ text: "line\n".repeat(50), length: 90_000 })] });
    expect(html).toContain("<details>");
    expect(html).toContain("Open all 90,000 characters");
    expect(render()).not.toContain("<details>");
  });

  it("is honest about sessions, reasoning and the hash chains", () => {
    const html = render();
    expect(html).toContain("incomplete · reasoning 2 without the text · 7 records");
    expect(html).toContain("hash chains intact");
    const chain = { chain: "session", session: "t1", ok: false, checked: 1, broken_at: 2, reason: "changed" };
    const broken = render({ verification: { ok: false, chains: [chain] }, commits_reported: false });
    expect(broken).toContain("session&#x27;s transcript (session sess-1) breaks at 2: changed");
    expect(broken).toContain("commits not known");
  });

  it("has filters with labels that keep the address, and pages that keep the filters", () => {
    const html = render(
      { total: 300, next_after: 200 },
      { kind: "command", commit: A, after: "100", key: "example/shop#1" },
    );
    expect(html).toMatch(/<input type="checkbox" name="kind"[^>]*checked=""[^>]*value="command"/);
    expect(html).toContain('<label for="timeline-commit"');
    expect(html).toContain('name="key" value="example/shop#1"');
    expect(html).toContain(`id=p1&amp;kind=command&amp;commit=${A}&amp;after=200#timeline`);
    expect(html).toContain(`id=p1&amp;kind=command&amp;commit=${A}#timeline`);
  });

  it("says when nothing matches", () => {
    expect(render({ entries: [], total: 0 })).toContain("No entry matches");
  });
});

describe("the address of a timeline", () => {
  it("leaves out what is no filter", () => {
    expect(timelineQuery({ kind: ["prompt", "x"], commit: "zz", after: "-1", session: "" })).toEqual({
      kind: ["prompt"],
      limit: 100,
    });
    expect(timelineQuery({ kind: "edit", commit: "A1B2C3D", after: "20" })).toEqual({
      kind: ["edit"],
      commit: "A1B2C3D",
      after: 20,
      limit: 100,
    });
  });

  it("is a session's for a session", () => {
    expect(timelineHref({ session: "t1" }, {}, 0)).toBe("/evidence/decision-trails/session?id=t1#timeline");
    expect(entryHref({ session: "t1" }, "e")).toBe("/evidence/decision-trails/entry?session=t1&entry=e");
  });
});

describe("what is said about an entry", () => {
  it("names the actor", () => {
    expect(actorLabel({ actor: "agent", name: "claude-code" })).toBe("Agent Claude Code");
    expect(actorLabel({ actor: "subagent", name: "Explore" })).toBe("Subagent Explore");
    expect(actorLabel({ actor: "unknown", name: null })).toBe("Not known who or what");
  });

  it("says what reasoning is, what was refused and what a commit rests on", () => {
    expect(entryNotes(entry({ kind: "reasoning", reasoning: "withheld" }))[0]).toContain("not what it said");
    expect(entryNotes(entry({ kind: "command", refused: true }))).toEqual(["Not carried out"]);
    expect(entryNotes(entry({ kind: "decision", facts: { decision: "deny" } }))).toEqual([
      "Refused the call",
    ]);
    const facts = { linked: true, declared: true, links: [{ how: "tool_call" }, { how: "tool_call" }] };
    expect(entryNotes(entry({ kind: "commit", facts, at: null }))).toEqual([
      "Linked because a tool call of the session made it",
      "Declared by a person",
      "No time recorded; shown where it belongs",
    ]);
    expect(reasoningLabel({ reasoning: {} })).toBe("none recorded");
  });
});
