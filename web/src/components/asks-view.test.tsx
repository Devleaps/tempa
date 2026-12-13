import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { AskRow, AsksReport } from "@/lib/asks";
import { AsksView } from "./asks-view";
import { QueryProvider } from "./query-provider";

const row = (over: Partial<AskRow>): AskRow => ({
  policies: ["tempa/default-decision"],
  rule: "tempa/default-decision",
  command_shape: "gh api",
  tool_name: "Bash",
  asks: 20,
  previous_asks: 10,
  trend: 1,
  approved: 20,
  rejected: 0,
  abandoned: 0,
  pending: 0,
  approval_rate: 1,
  developers: 4,
  approving_developers: 4,
  teams: 2,
  exception_requests: { open: 0, ids: [] },
  suggestions: [],
  ...over,
});

const REPORT: AsksReport = {
  node: "devleaps",
  scopes: ["devleaps"],
  from: "2026-11-01T00:00:00Z",
  to: "2026-11-29T00:00:00Z",
  previous_from: "2026-10-04T00:00:00Z",
  harness: null,
  answer_window_minutes: 15,
  thresholds: {
    min_asks: 10,
    allow_rate: 0.95,
    min_developers: 3,
    deny_rate: 0.5,
    min_exception_requests: 3,
  },
  rows: [
    row({
      suggestions: [
        {
          kind: "allow",
          reason: "approved 100% of 20 times by 4 developers",
          guidance: null,
          change: { setting: "policy_exceptions", command: "gh api:*", waives: ["tempa/default-decision"] },
        },
      ],
    }),
    row({
      command_shape: "git push",
      asks: 12,
      approved: 2,
      rejected: 10,
      approval_rate: 0.1667,
      exception_requests: { open: 3, ids: ["a", "b", "c"] },
      suggestions: [
        {
          kind: "deny",
          reason: "rejected or abandoned 83% of 12 times",
          guidance: "Developers turn down git push: deny it.",
          change: { setting: "permissions", deny: "Bash(git push:*)" },
        },
        { kind: "review", reason: "3 open exception requests for this rule", guidance: null, change: null },
      ],
    }),
  ],
};

function render(canDraft: boolean, canSeeRequests = true): string {
  return renderToStaticMarkup(
    <QueryProvider>
      <AsksView report={REPORT} canDraft={canDraft} canSeeRequests={canSeeRequests} />
    </QueryProvider>,
  );
}

describe("the asks view (#679)", () => {
  it("lists the asks with the approval rate, the trend and the suggestions", () => {
    const html = render(true);
    expect(html).toContain("gh api");
    expect(html).toContain("+100%");
    expect(html).toContain("17%");
    expect(html).toContain("Candidate allow");
    expect(html).toContain("Candidate deny");
    expect(html).toContain("a permission rule that denies Bash(git push:*)");
    expect(html).toContain('href="/guardrails/exceptions"');
  });

  it("offers Draft this change to config editors only, and never for a review", () => {
    expect(render(true).match(/Draft this change/g)).toHaveLength(2);
    expect(render(false)).not.toContain("Draft this change");
  });

  it("links the exception requests only for approvers", () => {
    expect(render(true, false)).not.toContain('href="/guardrails/exceptions"');
  });
});
