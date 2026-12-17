import { describe, expect, it } from "vitest";
import { filterRows, firstMatch, isUnder, pickerKey, pickerRows, type PickerNode } from "./node-picker";

// The live tree: dotted paths, in no particular order.
const LIVE: PickerNode[] = [
  { id: "team-web", name: "Web", kind: "team", parent: "opco-nl", path: "acme.opco-nl.team-web" },
  { id: "acme", name: "Acme", kind: "tenant", parent: null, path: "acme" },
  { id: "team-api", name: "API", kind: "team", parent: "opco-nl", path: "acme.opco-nl.team-api" },
  { id: "opco-nl", name: "Acme NL", kind: "opco", parent: "acme", path: "acme.opco-nl" },
  { id: "dept-ops", name: "Operations", kind: "dept", parent: "acme", path: "acme.dept-ops" },
];

const order = (rows: { node: PickerNode; depth: number }[]) => rows.map((r) => `${r.depth}:${r.node.id}`);

describe("the picker's rows", () => {
  it("puts the nodes in tree order with their depth, siblings by kind then name", () => {
    expect(order(pickerRows(LIVE))).toEqual([
      "0:acme",
      "1:opco-nl",
      "2:team-api",
      "2:team-web",
      "1:dept-ops",
    ]);
  });

  it("reads a draft's path of ids when there is no parent", () => {
    const draft: PickerNode[] = [
      { id: "team-new", name: "New", kind: "team", path: ["acme", "opco-nl", "team-new"] },
      { id: "acme", name: "Acme", kind: "tenant", path: ["acme"] },
      { id: "opco-nl", name: "Acme NL", kind: "opco", path: ["acme", "opco-nl"] },
    ];
    expect(order(pickerRows(draft))).toEqual(["0:acme", "1:opco-nl", "2:team-new"]);
  });

  it("hangs a node whose parent is not offered under its nearest ancestor that is", () => {
    const withoutOpco = LIVE.filter((n) => n.id !== "opco-nl");
    expect(order(pickerRows(withoutOpco))).toEqual(["0:acme", "1:dept-ops", "1:team-api", "1:team-web"]);
    const teamsOnly = LIVE.filter((n) => n.kind === "team");
    expect(order(pickerRows(teamsOnly))).toEqual(["0:team-api", "0:team-web"]);
  });

  it("narrows to a scope: the node and its subtree", () => {
    expect(order(pickerRows(LIVE, "opco-nl"))).toEqual(["0:opco-nl", "1:team-api", "1:team-web"]);
    expect(isUnder(LIVE[0]!, "acme")).toBe(true);
    expect(isUnder(LIVE[4]!, "opco-nl")).toBe(false);
  });

  it("is empty without nodes", () => {
    expect(pickerRows([])).toEqual([]);
  });
});

describe("typing in the picker", () => {
  const rows = pickerRows(LIVE);

  it("keeps the matches by name or id, any case, with their ancestors", () => {
    expect(order(filterRows(rows, "WEB"))).toEqual(["0:acme", "1:opco-nl", "2:team-web"]);
    expect(order(filterRows(rows, "dept-"))).toEqual(["0:acme", "1:dept-ops"]);
  });

  it("highlights the first real match, not its ancestors", () => {
    expect(firstMatch(filterRows(rows, "web"), "web")).toBe(2);
    expect(firstMatch(rows, "")).toBe(0);
    expect(firstMatch([], "x")).toBe(0);
  });

  it("shows everything for empty text and nothing for no match", () => {
    expect(filterRows(rows, "  ")).toHaveLength(rows.length);
    expect(filterRows(rows, "zz-nothing")).toEqual([]);
  });
});

describe("the picker's keys", () => {
  it("opens the list with the arrows, on the current choice or the first", () => {
    expect(pickerKey("ArrowDown", false, -1, 5)).toEqual({ open: true, move: 0 });
    expect(pickerKey("ArrowDown", false, 3, 5)).toEqual({ open: true, move: 3 });
    expect(pickerKey("ArrowUp", false, -1, 5)).toEqual({ open: true, move: 4 });
    expect(pickerKey("Enter", false, 0, 5)).toBeNull(); // Enter in a closed picker submits the form
  });

  it("moves with the arrows (wrapping), Home and End", () => {
    expect(pickerKey("ArrowDown", true, 4, 5)).toEqual({ move: 0 });
    expect(pickerKey("ArrowUp", true, 0, 5)).toEqual({ move: 4 });
    expect(pickerKey("Home", true, 3, 5)).toEqual({ move: 0 });
    expect(pickerKey("End", true, 0, 5)).toEqual({ move: 4 });
  });

  it("chooses with Enter and closes with Escape or Tab", () => {
    expect(pickerKey("Enter", true, 2, 5)).toEqual({ choose: true });
    expect(pickerKey("Enter", true, -1, 5)).toBeNull();
    expect(pickerKey("Escape", true, 2, 5)).toEqual({ close: true });
    expect(pickerKey("Tab", true, 2, 5)).toEqual({ close: true });
  });

  it("leaves letters to the text field, and does nothing on an empty list", () => {
    expect(pickerKey("a", true, 0, 5)).toBeNull();
    expect(pickerKey("ArrowDown", true, -1, 0)).toBeNull();
    expect(pickerKey("Escape", true, -1, 0)).toEqual({ close: true });
  });
});
