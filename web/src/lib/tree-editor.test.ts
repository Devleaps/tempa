import { describe, expect, it } from "vitest";
import type { Profile } from "@/generated";
import type { DraftTree, DraftTreeNode, SettingSpec } from "./api-types";
import {
  childKinds,
  cleanGroups,
  constraint,
  deleteBlockers,
  effectiveSetting,
  enumChoices,
  itemsAbove,
  levelsAbove,
  moveTargets,
  nestTree,
  parseItems,
  parseRules,
  settingForm,
  settingOperation,
  settingSummary,
  validNodeId,
} from "./tree-editor";

function node(id: string, kind: DraftTreeNode["kind"], path: string[], extra: Partial<DraftTreeNode> = {}) {
  return {
    id,
    kind,
    name: extra.name ?? id,
    parent: path.length > 1 ? path[path.length - 2]! : null,
    path,
    file: kind === "tenant" ? "tenant.yaml" : `nodes/${path.slice(1).join("/")}/node.yaml`,
    repos: [],
    groups: [],
    settings: {},
    children: [],
    issues: [],
    ...extra,
  } satisfies DraftTreeNode;
}

const NODES: DraftTreeNode[] = [
  node("acme", "tenant", ["acme"], {
    settings: { skills: { mode: "open", add: ["tdd"] }, telemetry: { mode: "locked", value: true } },
  }),
  node("opco-nl", "opco", ["acme", "opco-nl"], {
    name: "NL",
    settings: { skills: { mode: "extendable", add: ["review"] } },
  }),
  node("team-b", "team", ["acme", "opco-nl", "team-b"], { name: "Bravo", repos: ["github.com/a/b"] }),
  node("team-a", "team", ["acme", "opco-nl", "team-a"], { name: "Alpha" }),
  node("dept-x", "dept", ["acme", "opco-nl", "dept-x"], { name: "Zulu dept" }),
  node("opco-be", "opco", ["acme", "opco-be"]),
];
const TREE: DraftTree = {
  draft: "d1",
  revision: 3,
  valid: true,
  tenant: "acme",
  default_node: "team-a",
  nodes: NODES,
  broken: [],
  issues: [],
  assets: { skill: ["review", "tdd"] },
};

const SKILLS: SettingSpec = {
  key: "skills",
  label: "Skills",
  shape: "list",
  description: "Agent Skills.",
  modes: ["locked", "extendable", "open"],
  default_mode: "extendable",
  widget: "assets",
  item_kind: "skill",
  fields: ["add", "remove"],
  value_schema: { type: "string" },
  default: [],
  inheritance: {
    locked: "nothing",
    extendable: "add skills; not remove the ones added above",
    open: "add and remove skills",
  },
  docs: "docs/config.md#settings-and-modes",
};
const TELEMETRY: SettingSpec = {
  ...SKILLS,
  key: "telemetry",
  label: "Telemetry",
  shape: "value",
  modes: ["locked", "open"],
  default_mode: "open",
  widget: "toggle",
  item_kind: null,
  fields: ["value"],
  value_schema: { type: "boolean" },
  default: true,
  inheritance: { locked: "not change it", open: "set another value" },
};
const PERMISSIONS: SettingSpec = {
  ...SKILLS,
  key: "permissions",
  label: "Permissions",
  shape: "object",
  widget: "rules",
  item_kind: null,
  fields: ["allow", "ask", "deny"],
  default: { allow: [], ask: [], deny: [] },
};
const DECISION: SettingSpec = {
  ...TELEMETRY,
  key: "default_decision",
  widget: "select",
  value_schema: { enum: ["allow", "ask", "deny"] },
  default: "allow",
};
const WORK_BOARD: SettingSpec = { ...TELEMETRY, key: "work_board", label: "Work board", widget: "json" };
const EXCEPTIONS: SettingSpec = {
  ...PERMISSIONS,
  key: "policy_exceptions",
  label: "Policy exceptions",
  shape: "entries",
  widget: "json",
  fields: ["add"],
  default: [],
};

describe("the tree", () => {
  it("nests the nodes from the tenant down, children by kind then name", () => {
    const [root] = nestTree(NODES);
    expect(root!.node.id).toBe("acme");
    // By name: "NL" before "opco-be".
    expect(root!.children.map((c) => c.node.id)).toEqual(["opco-nl", "opco-be"]);
    const nl = root!.children[0]!;
    expect(nl.children.map((c) => c.node.id)).toEqual(["dept-x", "team-a", "team-b"]);
    expect(nl.children[0]!.depth).toBe(2);
  });

  it("knows the kind order and node ids", () => {
    expect(childKinds("tenant")).toEqual(["opco", "dept", "team", "project"]);
    expect(childKinds("team")).toEqual(["project"]);
    expect(childKinds("project")).toEqual([]);
    expect(validNodeId("team-web")).toBe(true);
    expect(validNodeId("Team Web")).toBe(false);
    expect(validNodeId("-x")).toBe(false);
  });

  it("offers only the places a node may move to", () => {
    // Not itself, not its subtree, not its own parent, only kinds above its own.
    expect(moveTargets(NODES, "team-a").map((n) => n.id)).toEqual(["acme", "dept-x", "opco-be"]);
    expect(moveTargets(NODES, "opco-nl").map((n) => n.id)).toEqual([]);
    expect(moveTargets(NODES, "acme")).toEqual([]);
  });

  it("says why a delete needs force", () => {
    expect(deleteBlockers(NODES, "opco-nl")).toEqual({ below: 3, repos: 0 });
    expect(deleteBlockers(NODES, "team-b")).toEqual({ below: 0, repos: 1 });
    expect(deleteBlockers(NODES, "team-a")).toBeNull();
  });
});

describe("settings and modes", () => {
  it("finds the levels above that set a setting and what they allow", () => {
    const levels = levelsAbove(TREE, "team-a", SKILLS);
    expect(levels.map((l) => [l.node, l.mode])).toEqual([
      ["acme", "open"],
      ["opco-nl", "extendable"],
    ]);
    expect(constraint(SKILLS, levels)).toEqual({
      node: "opco-nl",
      mode: "extendable",
      help: "add skills; not remove the ones added above",
    });
    expect(itemsAbove(levels)).toEqual(["tdd", "review"]);
    // A lock anywhere above wins over a nearer level.
    const locked = levelsAbove(TREE, "team-a", TELEMETRY);
    expect(constraint(TELEMETRY, locked)).toEqual({ node: "acme", mode: "locked", help: "not change it" });
    expect(constraint(SKILLS, [])).toBeNull();
  });

  it("summarises a setting in a line", () => {
    expect(settingSummary(SKILLS, { mode: "open", add: ["a"], remove: ["b"] })).toBe("open · +a −b");
    expect(settingSummary(PERMISSIONS, { ask: ["Bash(git push:*)"] })).toBe(
      "extendable · ask: Bash(git push:*)",
    );
    expect(settingSummary(TELEMETRY, { mode: "locked", value: false })).toBe("locked · off");
  });

  it("turns forms into set_setting operations", () => {
    const skills = settingForm(SKILLS, { mode: "open", add: ["tdd"] });
    expect(settingOperation("team-a", SKILLS, { ...skills, remove: ["review"] })).toEqual({
      op: {
        op: "set_setting",
        node: "team-a",
        key: "skills",
        mode: "open",
        add: ["tdd"],
        remove: ["review"],
      },
    });
    const rules = { ...settingForm(PERMISSIONS, undefined), deny: "Bash(rm -rf:*)\n\nBash(rm -rf:*)\n" };
    expect(settingOperation("team-a", PERMISSIONS, rules)).toEqual({
      op: {
        op: "set_setting",
        node: "team-a",
        key: "permissions",
        mode: "extendable",
        allow: [],
        ask: [],
        deny: ["Bash(rm -rf:*)"],
      },
    });
    const toggle = settingForm(TELEMETRY, undefined);
    expect(toggle.flag).toBe(true); // the default
    expect(settingOperation("t", TELEMETRY, { ...toggle, flag: false })).toEqual({
      op: { op: "set_setting", node: "t", key: "telemetry", mode: "open", value: false },
    });
    expect(enumChoices(DECISION)).toEqual(["allow", "ask", "deny"]);
    expect(settingForm(DECISION, undefined).text).toBe("allow");
    const board = settingForm(WORK_BOARD, { mode: "locked", value: { visibility: "team" } });
    expect(board.text).toBe('{\n  "visibility": "team"\n}');
    expect(settingOperation("t", WORK_BOARD, board)).toEqual({
      op: { op: "set_setting", node: "t", key: "work_board", mode: "locked", value: { visibility: "team" } },
    });
    expect(settingOperation("t", WORK_BOARD, { ...board, text: "{nope" })).toEqual({
      error: "Work board: the value is not valid JSON.",
    });
  });

  it("locks fail mode closed at the tenant from the catalogue's select (TEMPA-294)", () => {
    const FAIL_MODE: SettingSpec = {
      ...DECISION,
      key: "fail_mode",
      label: "Fail mode",
      value_schema: { enum: ["ask", "closed"] },
      default: "ask",
    };
    expect(enumChoices(FAIL_MODE)).toEqual(["ask", "closed"]);
    const form = settingForm(FAIL_MODE, undefined);
    expect(form.text).toBe("ask");
    expect(settingOperation("acme", FAIL_MODE, { ...form, mode: "locked", text: "closed" })).toEqual({
      op: { op: "set_setting", node: "acme", key: "fail_mode", mode: "locked", value: "closed" },
    });
  });

  it("edits policy exceptions as a JSON list of entries (TEMPA-278)", () => {
    const entry = { tool: "Bash", command: "terraform plan:*", waives: ["tf_guardrails"] };
    const raw = { mode: "extendable", add: [entry] } as unknown as Parameters<typeof settingForm>[1];
    expect(settingSummary(EXCEPTIONS, raw!)).toBe("extendable · 1 exception");
    const form = settingForm(EXCEPTIONS, raw);
    expect(form.add).toEqual([]);
    expect(JSON.parse(form.text)).toEqual([entry]);
    expect(settingOperation("team-a", EXCEPTIONS, form)).toEqual({
      op: { op: "set_setting", node: "team-a", key: "policy_exceptions", mode: "extendable", add: [entry] },
    });
    expect(settingOperation("t", EXCEPTIONS, { ...form, text: '{"a": 1}' })).toEqual({
      error: "Policy exceptions: give a JSON list of objects.",
    });
    expect(JSON.parse(settingForm(EXCEPTIONS, undefined).text)).toEqual([]);
  });

  it("parses lists and rules", () => {
    expect(parseItems("github.com/a/b\n github.com/a/c , github.com/a/b\n\n")).toEqual([
      "github.com/a/b",
      "github.com/a/c",
    ]);
    expect(parseRules("Bash(a, b)\nRead")).toEqual(["Bash(a, b)", "Read"]);
    expect(
      cleanGroups([
        { id: " g1 ", role: "developer", default: false },
        { id: " ", role: "auditor" },
      ]),
    ).toEqual([{ id: "g1", role: "developer" }]);
  });

  it("reads the effective value and its why from the draft's preview", () => {
    const why = { node: "acme.opco-nl", mode: "extendable" as const, version: "draft:d1" };
    const profile = {
      skills: [{ name: "review", why }],
      permissions: { allow: [], ask: ["Bash(git push:*)"], deny: [] },
      settings: { telemetry: { value: true, why: { ...why, node: "acme", mode: "locked" as const } } },
    } as unknown as Profile;
    expect(effectiveSetting(SKILLS, profile)).toEqual({ text: "review", why: [{ label: "review", why }] });
    expect(effectiveSetting(PERMISSIONS, profile).text).toBe("ask: Bash(git push:*)");
    expect(effectiveSetting(TELEMETRY, profile)).toEqual({
      text: "on",
      why: [{ label: "telemetry", why: { ...why, node: "acme", mode: "locked" } }],
    });
  });
});
