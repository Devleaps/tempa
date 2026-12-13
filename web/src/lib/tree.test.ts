import { describe, expect, it } from "vitest";
import type { RoleBinding } from "./api-types";
import { countsText, nodePageLinks } from "./tree";

const node = { id: "team-a", path: "devleaps.opco.team-a" };
const role = (r: RoleBinding["role"], path: string): RoleBinding => ({
  role: r,
  path,
  node: path.split(".").pop()!,
});

describe("a tree row's facts (TEMPA-273)", () => {
  it("links to People, Devices and Insights filtered to the node, where the viewer may open them", () => {
    expect(nodePageLinks(node, [role("node_admin", "devleaps.opco")])).toEqual([
      { label: "People", href: "/people?node=team-a" },
      { label: "Devices", href: "/devices?node=team-a" },
      { label: "Insights", href: "/insights?node=team-a" },
    ]);
    expect(nodePageLinks(node, [role("auditor", "devleaps")]).map((l) => l.label)).toEqual([
      "People",
      "Insights",
    ]);
    expect(nodePageLinks(node, [role("standards_owner", "devleaps")])).toEqual([]);
    expect(nodePageLinks(node, [role("node_admin", "devleaps.other")])).toEqual([]);
  });

  it("says the counts in a few words", () => {
    expect(countsText({ people: 4, devices: 5, enrolled: 3, enrolment_rate: 0.75 })).toBe(
      "4 people · 5 devices · 75% enrolled",
    );
    expect(countsText({ people: 1, devices: 1, enrolled: 1, enrolment_rate: 1 })).toBe(
      "1 person · 1 device · 100% enrolled",
    );
    expect(countsText({ people: 0, devices: 0, enrolled: 0, enrolment_rate: null })).toBe(
      "0 people · 0 devices · — enrolled",
    );
  });
});
