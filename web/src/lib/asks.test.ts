import { describe, expect, it } from "vitest";
import {
  asksCsv,
  changeText,
  draftKind,
  draftRequest,
  percent,
  shapeText,
  trendText,
  type AskRow,
} from "./asks";

const row = (over: Partial<AskRow> = {}): AskRow => ({
  policies: ["tempa/default-decision"],
  rule: "tempa/default-decision",
  command_shape: "gh api",
  tool_name: "Bash",
  asks: 20,
  previous_asks: 10,
  trend: 1,
  approved: 19,
  rejected: 1,
  abandoned: 0,
  pending: 0,
  approval_rate: 0.95,
  developers: 4,
  approving_developers: 4,
  teams: 2,
  exception_requests: { open: 0, ids: [] },
  suggestions: [
    {
      kind: "allow",
      reason: "approved 95% of 20 times by 4 developers",
      guidance: null,
      change: { setting: "policy_exceptions", command: "gh api:*", waives: ["tempa/default-decision"] },
    },
  ],
  ...over,
});

describe("the asks report (#679)", () => {
  it("drafts an allow or a deny, never a review", () => {
    expect(draftKind("allow")).toBe("allow");
    expect(draftKind("narrow_allow")).toBe("allow");
    expect(draftKind("deny")).toBe("deny");
    expect(draftKind("review")).toBeNull();
  });

  it("sends the row's rule and shape, and a narrower command only for an allow", () => {
    const r = row();
    expect(draftRequest(r, r.suggestions[0]!, "team-platform", " gh api graphql ")).toEqual({
      kind: "allow",
      policy_ids: ["tempa/default-decision"],
      command_shape: "gh api",
      tool_name: "Bash",
      node: "team-platform",
      command: "gh api graphql",
    });
    const deny = {
      kind: "deny" as const,
      reason: "x",
      guidance: null,
      change: { setting: "permissions" as const },
    };
    expect(draftRequest(r, deny, "team-platform", "ignored")).not.toHaveProperty("command");
    expect(draftRequest(r, { ...deny, change: null }, "team-platform")).toBeNull();
  });

  it("words the change, the rate and the trend", () => {
    expect(changeText({ setting: "permissions", deny: "Bash(git push:*)" })).toBe(
      "a permission rule that denies Bash(git push:*)",
    );
    expect(changeText(row().suggestions[0]!.change!)).toBe(
      "a policy exception for gh api:* (waives tempa/default-decision)",
    );
    expect(percent(0.954)).toBe("95%");
    expect(percent(null)).toBe("—");
    expect(trendText(row())).toBe("+100%");
    expect(trendText(row({ trend: -0.25 }))).toBe("−25%");
    expect(trendText(row({ trend: null, previous_asks: 0 }))).toBe("new");
    expect(shapeText("")).toBe("(no shape: older CLI)");
  });

  it("writes the rows as CSV, quoting where needed", () => {
    const csv = asksCsv([row({ rule: "a,b", policies: ["a", "b"] })]);
    const [header, line] = csv.trimEnd().split("\n");
    expect(header).toBe(
      "Rule,Command shape,Asks,Previous period,Approved,Rejected,Abandoned,Pending,Approval rate,Developers,Teams,Open exception requests,Suggestions",
    );
    expect(line).toBe('"a,b",gh api,20,10,19,1,0,0,0.95,4,2,0,allow');
  });
});
