import { describe, expect, it } from "vitest";
import type { DraftApprovals, RoleBinding } from "./api-types";
import { approvalText, canApprove } from "./drafts";

const TEAM: DraftApprovals = {
  required: 2,
  given: 1,
  missing: 1,
  level: "team-platform",
  level_path: "devleaps.opco-nl.team-platform",
  level_kind: "team",
  approvals: [{ approver: "lead@example.com", comment: null, at: null }],
  authors: ["owner@example.com"],
};

describe("draft approvals (TEMPA-088)", () => {
  it("words what a draft has and needs", () => {
    expect(approvalText(TEAM)).toBe("1 of 2 approvals from team-platform (team) or above: lead@example.com.");
    expect(approvalText({ ...TEAM, required: 0 })).toBeNull();
    expect(approvalText(undefined)).toBeNull();
  });

  it("offers approving to roles at or above the level, never to an author", () => {
    const admin: RoleBinding[] = [{ node: "opco-nl", path: "devleaps.opco-nl", role: "node_admin" }];
    expect(canApprove(admin, TEAM, "nl@example.com")).toBe(true);
    const owner: RoleBinding[] = [{ node: "devleaps", path: "devleaps", role: "platform_owner" }];
    expect(canApprove(owner, TEAM, "Owner@example.com")).toBe(false);
    const beside: RoleBinding[] = [
      { node: "team-data", path: "devleaps.opco-nl.team-data", role: "team_lead" },
    ];
    expect(canApprove(beside, TEAM, "data@example.com")).toBe(false);
    const auditor: RoleBinding[] = [{ node: "devleaps", path: "devleaps", role: "auditor" }];
    expect(canApprove(auditor, TEAM, "audit@example.com")).toBe(false);
  });
});
