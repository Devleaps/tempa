import { describe, expect, it } from "vitest";
import {
  type DecisionTrailContent,
  formatBytes,
  isTempaDecision,
  needsPlan,
  resultText,
  timeline,
  trailHref,
} from "./decision-trail";

const at = "2026-11-29T10:00:00Z";

function content(records: unknown[]): Pick<DecisionTrailContent, "segment_list"> {
  return {
    segment_list: [
      {
        seq: 1,
        trigger: "pull_request",
        session_id: "s",
        harness: "claude-code",
        profile_version: "v1",
        head_sha: null,
        entries: records.length,
        size_bytes: 1,
        redactions: 0,
        content_sha256: "0",
        prev_hash: "0",
        hash: "1",
        has_content: true,
        created_by: "dev@example.com",
        created_at: at,
        records,
      },
    ],
  };
}

describe("the timeline of a decision trail (#678)", () => {
  it("reads prompts, answers, reasoning, tool calls in full and their results", () => {
    const big = "line\n".repeat(5000);
    const entries = timeline(
      content([
        { type: "user", timestamp: at, message: { role: "user", content: "Fix the invoice total" } },
        {
          type: "assistant",
          timestamp: at,
          message: {
            role: "assistant",
            content: [
              { type: "thinking", thinking: "Look at the tests first" },
              { type: "text", text: "I'll run the tests." },
              { type: "tool_use", id: "t1", name: "Bash", input: { command: "pytest -q" } },
            ],
          },
        },
        {
          type: "user",
          message: { role: "user", content: [{ type: "tool_result", tool_use_id: "t1", content: big }] },
        },
        { type: "summary", summary: "harness bookkeeping" },
      ]),
    );
    expect(entries.map((e) => e.kind)).toEqual(["prompt", "thinking", "answer", "tool_call", "tool_result"]);
    expect(entries[3]).toMatchObject({
      tool: "Bash",
      input: JSON.stringify({ command: "pytest -q" }, null, 2),
    });
    expect(entries[4]).toMatchObject({ tool: "Bash", text: big });
    expect(entries[0]?.at).toBe(at);
  });

  it("shows Tempa's decisions with their reason", () => {
    const reason = "Tempa (universal): terraform apply needs a person\nAsk for an exception at ...";
    const entries = timeline(
      content([
        {
          type: "assistant",
          message: { content: [{ type: "tool_use", id: "t2", name: "Bash", input: {} }] },
        },
        {
          type: "user",
          message: { content: [{ type: "tool_result", tool_use_id: "t2", content: reason, is_error: true }] },
        },
        { type: "system", content: "Tempa: profile v42 for team-platform" },
      ]),
    );
    expect(entries.slice(1).map((e) => [e.kind, e.error ?? false])).toEqual([
      ["decision", true],
      ["decision", false],
    ]);
  });

  it("says where a line was over the upload cap", () => {
    expect(timeline(content([{ type: "tempa.omitted", bytes: 9_000_000 }]))[0]?.text).toContain(
      "9000000 bytes",
    );
  });

  it("reads a result's text blocks", () => {
    expect(
      resultText([
        { type: "text", text: "a" },
        { type: "text", text: "b" },
      ]),
    ).toBe("a\nb");
    expect(isTempaDecision("all good")).toBe(false);
  });
});

describe("helpers", () => {
  it("formats sizes, links and plan refusals", () => {
    expect(formatBytes(812)).toBe("812 B");
    expect(formatBytes(14_540)).toBe("14.2 KB");
    expect(formatBytes(3_250_000)).toBe("3.1 MB");
    expect(trailHref({ id: "abc" }, "devleaps/shop#45")).toBe(
      "/evidence/decision-trails/trail?id=abc&key=devleaps%2Fshop%2345",
    );
    expect(
      needsPlan("The decision trail is part of the Enterprise plan; the Free plan does not include it."),
    ).toBe(true);
    expect(needsPlan("only auditors and platform owners of the whole tenant read decision trails")).toBe(
      false,
    );
  });
});
