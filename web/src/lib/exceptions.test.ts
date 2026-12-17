import { describe, expect, it } from "vitest";
import type { RoleBinding } from "./api-types";
import { approvableNodes, commandProblem, draftLabel } from "./exceptions";

const node = (id: string, path: string) => ({ id, name: id, kind: "team", path });
const NODES = [
  node("devleaps", "devleaps"),
  node("opco-nl", "devleaps.opco-nl"),
  node("team-platform", "devleaps.opco-nl.team-platform"),
  node("opco-sr", "devleaps.opco-sr"),
];

describe("exception requests (TEMPA-278)", () => {
  it("accepts one plain command, exact or with :*", () => {
    for (const ok of ["", "terraform plan", "terraform plan:*", "make deploy-dev ENV=dev"]) {
      expect(commandProblem(ok), ok).toBeNull();
    }
  });

  it("refuses shell metacharacters, an empty prefix and a long command", () => {
    expect(commandProblem("terraform plan; rm -rf /")).toContain('";"');
    expect(commandProblem("echo $(id)")).toMatch(/remove/);
    expect(commandProblem("a | b")).toMatch(/One plain command/);
    expect(commandProblem(":*")).toMatch(/Name a command/);
    expect(commandProblem("x".repeat(201))).toMatch(/under 200/);
  });

  it("offers the nodes where the viewer approves config, and only those", () => {
    const lead: RoleBinding[] = [
      { role: "team_lead", path: "devleaps.opco-nl.team-platform", node: "team-platform" },
    ];
    expect(approvableNodes(NODES, lead).map((n) => n.id)).toEqual(["team-platform"]);
    const admin: RoleBinding[] = [{ role: "node_admin", path: "devleaps.opco-nl", node: "opco-nl" }];
    expect(approvableNodes(NODES, admin).map((n) => n.id)).toEqual(["opco-nl", "team-platform"]);
    const dev: RoleBinding[] = [{ role: "developer", path: "devleaps.opco-sr", node: "opco-sr" }];
    expect(approvableNodes(NODES, dev)).toEqual([]);
  });

  it("says what the draft's status means for the requester", () => {
    expect(draftLabel("published")).toMatch(/live/);
    expect(draftLabel("open")).toMatch(/approval/);
    expect(draftLabel("discarded")).toBe("discarded");
  });
});
