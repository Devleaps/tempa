import { describe, expect, it } from "vitest";
import {
  type NodePrivacy,
  accountPolicyLabel,
  depth,
  kept,
  purgeLabel,
  retentionLabel,
  summary,
} from "./privacy";

const DEFAULT_POLICY = {
  allowed_kinds: ["api_key", "cloud", "team_or_enterprise", "personal", "unknown"],
  on_violation: "inform",
  require_training_attestation: false,
};

function node(id: string, path: string, over: Partial<NodePrivacy> = {}): NodePrivacy {
  return {
    node: id,
    path,
    kind: "team",
    telemetry: true,
    prompts: false,
    tool_details: false,
    work_board: "team",
    approved_ref: null,
    account_policy: DEFAULT_POLICY,
    ...over,
  };
}

describe("the tenant's Privacy page (TEMPA-292)", () => {
  const nodes = [
    node("acme", "acme", { kind: "tenant" }),
    node("team-data", "acme.team-data", { prompts: true, tool_details: true }),
    node("team-web", "acme.team-web", { work_board: "named", approved_ref: "https://example.com/dpia" }),
    node("lab", "acme.lab", { telemetry: false, prompts: true }),
  ];

  it("says per node whether prompt text and tool details are kept, dropped, or not sent at all", () => {
    expect(kept(nodes[1]!, "prompts")).toBe("kept");
    expect(kept(nodes[0]!, "tool_details")).toBe("dropped");
    expect(kept(nodes[3]!, "prompts")).toBe("off");
    expect(depth(nodes[1]!)).toBe(1);
  });

  it("sums up where content is kept and where people are named", () => {
    expect(summary(nodes)).toEqual({
      prompts: ["team-data"],
      tools: ["team-data"],
      named: ["team-web"],
      off: ["lab"],
    });
  });

  it("names the account policy in words", () => {
    expect(accountPolicyLabel(DEFAULT_POLICY)).toBe(
      "Allowed: api_key, cloud, team_or_enterprise, personal, unknown · otherwise inform",
    );
    expect(
      accountPolicyLabel({
        allowed_kinds: ["api_key", "team_or_enterprise"],
        on_violation: "block",
        require_training_attestation: true,
      }),
    ).toBe("Allowed: api_key, team_or_enterprise · otherwise block · training attestation required");
  });

  it("says why the retention is what it is", () => {
    const base = { events_days: 14, aggregates_days: 14, plan: "Free" };
    expect(retentionLabel({ ...base, plan_days: 14, exempt: false })).toContain(
      "The Free plan keeps at most 14 days.",
    );
    expect(retentionLabel({ ...base, plan_days: null, exempt: false, plan: "Enterprise" })).toContain(
      "sets no cap",
    );
    expect(retentionLabel({ ...base, plan_days: null, exempt: true })).toContain("no plan caps it");
  });

  it("says whether rows under a longer retention are deleted early", () => {
    expect(purgeLabel({ every_hours: 24, deletes: true })).toContain("deleted every 24 hours");
    expect(purgeLabel({ every_hours: 24, deletes: false })).toContain("keep their original time for now");
  });
});
