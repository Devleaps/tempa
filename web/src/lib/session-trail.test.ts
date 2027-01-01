import { describe, expect, it } from "vitest";
import {
  type SessionTrailContent,
  gapReason,
  missingLabel,
  sessionHref,
  sessionTimeline,
} from "./session-trail";

type Part = SessionTrailContent["part_list"][number];

const part = (seq: number, more: Partial<Part> = {}): Part => ({
  seq,
  kind: "content",
  reason: null,
  agent_id: null,
  agent_type: null,
  entries: 1,
  size_bytes: 1,
  redactions: 0,
  lost_bytes: 0,
  hash: "1",
  created_at: "2026-12-30T10:00:00Z",
  records: [{ type: "user", message: { role: "user", content: `part ${seq}` } }],
  ...more,
});

describe("the timeline of a session's trail", () => {
  it("shows a gap and a part that never arrived where they are, and names subagents", () => {
    const entries = sessionTimeline({
      part_list: [
        part(1),
        part(2, { kind: "gap", reason: "queue_age", records: [] }),
        part(5, { agent_id: "a1", agent_type: "Explore" }),
        part(6, { kind: "end", reason: "logout", records: [] }),
      ],
    });
    expect(entries.map((e) => [e.kind, e.text, e.agent])).toEqual([
      ["prompt", "part 1", undefined],
      ["missing", "Not here: it waited too long on the developer's computer", undefined],
      ["missing", "Parts 3 to 4 never arrived", undefined],
      ["prompt", "part 5", "Explore"],
    ]);
  });

  it("names a single part that never arrived", () => {
    expect(sessionTimeline({ part_list: [part(2)] })[0]?.text).toBe("Part 1 never arrived");
  });

  it("does not call the parts of an earlier page missing", () => {
    expect(sessionTimeline({ part_list: [part(4)] }, 3)).toHaveLength(1);
    expect(sessionTimeline({ part_list: [part(4)] }, 2)).toHaveLength(2);
  });
});

describe("the words around it", () => {
  it("shows an unknown reason as it came", () => {
    expect(gapReason("some_new_reason")).toBe("some new reason");
    expect(gapReason(null)).toBe("unknown");
  });

  it("lists part numbers and links to a page of the session", () => {
    expect(
      missingLabel([
        [3, 5],
        [9, 9],
      ]),
    ).toBe("3 to 5, 9");
    expect(sessionHref("abc")).toBe("/evidence/decision-trails/session?id=abc");
    expect(sessionHref("abc", 12)).toBe("/evidence/decision-trails/session?id=abc&after=12");
  });
});
