import { describe, expect, it } from "vitest";
import type { RoleBinding, RolloutNode } from "./api-types";
import { canaryChoices, depth, switchEffect, switchTarget, switchableNodes, VIA_LABELS } from "./rollout";

function node(id: string, path: string): RolloutNode {
  return {
    node: id,
    name: id,
    kind: "team",
    path,
    via: "live",
    version: "v1",
    version_id: "1",
    switch: null,
  };
}

const NODES = [
  node("devleaps", "devleaps"),
  node("opco-nl", "devleaps.opco-nl"),
  node("team-data", "devleaps.opco-nl.team-data"),
  node("opco-sr", "devleaps.opco-sr"),
];

describe("the rollout page", () => {
  it("indents nodes by their depth", () => {
    expect(NODES.map(depth)).toEqual([0, 1, 2, 1]);
  });

  it("words what a kill switch covers and serves", () => {
    expect(switchTarget({ node: null })).toBe("the whole tenant");
    expect(switchTarget({ node: "team-data" })).toBe("team-data and its subtree");
    expect(switchEffect({ mode: "minimal", fallback: null })).toMatch(/every tool call asked/);
    expect(
      switchEffect({ mode: "last_good", fallback: { id: "1", ref: "abc", source: "ui", status: "x" } }),
    ).toBe("version abc, the last known good one");
    expect(VIA_LABELS.last_good).toBe("kill switch: last good");
  });

  it("offers a node admin the switches of their subtree only", () => {
    const admin: RoleBinding[] = [{ node: "opco-nl", path: "devleaps.opco-nl", role: "node_admin" }];
    expect(switchableNodes(NODES, admin).map((n) => n.node)).toEqual(["opco-nl", "team-data"]);
    const owner: RoleBinding[] = [{ node: "devleaps", path: "devleaps", role: "platform_owner" }];
    expect(switchableNodes(NODES, owner)).toHaveLength(4);
    const lead: RoleBinding[] = [
      { node: "team-data", path: "devleaps.opco-nl.team-data", role: "team_lead" },
    ];
    expect(switchableNodes(NODES, lead)).toEqual([]);
  });

  it("never offers the tenant as a canary node", () => {
    const nodes = [{ path: "devleaps" }, { path: "devleaps.team-data" }];
    expect(canaryChoices(nodes)).toEqual([{ path: "devleaps.team-data" }]);
  });
});
