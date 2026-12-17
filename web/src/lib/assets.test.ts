import { describe, expect, it } from "vitest";
import type { AssetKindInfo, DraftTreeNode, SettingSpec } from "./api-types";
import {
  CONTENT_KINDS,
  addToNodeOperation,
  assetActions,
  endpointForm,
  endpointOf,
  endpointProblem,
  frontmatterForm,
  frontmatterOf,
  frontmatterProblem,
  nodesWithout,
  skillFileProblem,
  usedByText,
  validAssetName,
} from "./assets";

const base = {
  kind: "team" as const,
  name: "Web",
  parent: "acme",
  repos: [],
  groups: [],
  children: [],
  issues: [],
};
const WEB: DraftTreeNode = {
  ...base,
  id: "team-web",
  path: ["acme", "team-web"],
  file: "nodes/team-web/node.yaml",
  settings: { skills: { mode: "open", add: ["lint"], remove: ["tdd"] } },
};
const DATA: DraftTreeNode = {
  ...base,
  id: "team-data",
  path: ["acme", "team-data"],
  file: "x",
  settings: {},
};
const SKILLS = { key: "skills", default_mode: "extendable" } as SettingSpec;
const SKILL: AssetKindInfo = {
  kind: "skill",
  label: "skill",
  layout: "skills/<name>/SKILL.md",
  setting: "skills",
  format: "markdown",
  required: ["name", "description"],
  files: true,
};

describe("names and references", () => {
  it("checks asset names as tempa_config does", () => {
    expect(validAssetName("tdd-workflow")).toBe(true);
    expect(validAssetName("Tdd")).toBe(false);
    expect(validAssetName("-x")).toBe(false);
    expect(validAssetName("a".repeat(65))).toBe(false);
  });

  it("says which nodes use an asset", () => {
    expect(
      usedByText([
        { node: "acme", list: "add" },
        { node: "team-web", list: "remove" },
      ]),
    ).toBe("acme adds it, team-web removes it");
    expect(usedByText([])).toBeNull();
  });
});

describe("frontmatter form", () => {
  it("splits description, text fields and fields kept as they are; the name of a skill is Tempa's", () => {
    const form = frontmatterForm("skill", {
      name: "tdd",
      description: "Test first",
      license: "MIT",
      "allowed-tools": ["Bash"],
    });
    expect(form).toEqual({
      description: "Test first",
      fields: [{ key: "license", value: "MIT" }],
      kept: { "allowed-tools": ["Bash"] },
    });
    expect(frontmatterOf({ ...form, fields: [...form.fields, { key: " ", value: "x" }] })).toEqual({
      description: "Test first",
      license: "MIT",
      "allowed-tools": ["Bash"],
    });
  });

  it("keeps a standard's name field as an ordinary field", () => {
    expect(frontmatterForm("standard", { name: "x" }).fields).toEqual([{ key: "name", value: "x" }]);
  });

  it("refuses a missing required description and a field twice", () => {
    expect(frontmatterProblem(SKILL, { description: " ", fields: [], kept: {} })).toBe(
      "A skill needs a description.",
    );
    const twice = [
      { key: "a", value: "1" },
      { key: "a", value: "2" },
    ];
    expect(frontmatterProblem(SKILL, { description: "d", fields: twice, kept: {} })).toMatch(/twice/);
  });
});

describe("MCP endpoint form", () => {
  it("round trips, with every tool as null", () => {
    const endpoint = {
      url: "https://x.example/mcp",
      auth: "none" as const,
      tools: ["a", "b"],
      description: null,
    };
    expect(endpointOf(endpointForm(endpoint))).toEqual(endpoint);
    const every = endpointForm({ ...endpoint, tools: null });
    expect(every.everyTool).toBe(true);
    expect(endpointOf(every).tools).toBeNull();
    expect(endpointOf({ ...every, everyTool: false, tools: "a\n\n a \nb" }).tools).toEqual(["a", "b"]);
  });

  it("wants an http(s) URL", () => {
    expect(endpointProblem(endpointForm(null))).toMatch(/https/);
    expect(endpointProblem({ ...endpointForm(null), url: "https://x.example" })).toBeNull();
  });

  it("keeps a per-user endpoint's scope, and wants https for it (TEMPA-283)", () => {
    const endpoint = {
      url: "https://atlas.example/mcp",
      auth: "per-user" as const,
      scope: "read",
      tools: null,
      description: "Atlas",
    };
    expect(endpointOf(endpointForm(endpoint))).toEqual(endpoint);
    expect(endpointOf({ ...endpointForm(endpoint), scope: "  read   write " }).scope).toBe("read write");
    expect(endpointOf({ ...endpointForm(endpoint), scope: "" })).not.toHaveProperty("scope");
    expect(endpointOf({ ...endpointForm(endpoint), auth: "tempa-device" })).not.toHaveProperty("scope");
    expect(endpointProblem({ ...endpointForm(endpoint), url: "http://atlas.example/mcp" })).toMatch(/https/);
  });
});

describe("add to node", () => {
  it("adds the asset to the node's setting, keeping its mode, and stops removing it", () => {
    expect(addToNodeOperation(WEB, SKILLS, "tdd")).toEqual({
      op: "set_setting",
      node: "team-web",
      key: "skills",
      mode: "open",
      add: ["lint", "tdd"],
    });
    expect(addToNodeOperation(DATA, SKILLS, "tdd")).toEqual({
      op: "set_setting",
      node: "team-data",
      key: "skills",
      mode: "extendable",
      add: ["tdd"],
    });
  });

  it("offers only the nodes that do not add it yet", () => {
    expect(nodesWithout([WEB, DATA], "skills", "lint").map((n) => n.id)).toEqual(["team-data"]);
  });
});

describe("skill files", () => {
  it("wants a new relative path in the folder", () => {
    expect(skillFileProblem("reference/a.md", [])).toBeNull();
    expect(skillFileProblem("../a.md", [])).toMatch(/path in the skill's folder/);
    expect(skillFileProblem("SKILL.md", [])).toMatch(/the skill itself/);
    expect(skillFileProblem("a.md", ["a.md"])).toBe("a.md exists already.");
  });
});

describe("assetActions (TEMPA-280)", () => {
  it("offers everything with config.edit", () => {
    for (const kind of ["standard", "mcp"] as const) {
      expect(assetActions(kind, 2, false)).toEqual({ edit: true, addToNode: true, renameDelete: true });
    }
  });

  it("offers a standards owner the content kinds, never a node's settings", () => {
    for (const kind of CONTENT_KINDS) {
      expect(assetActions(kind, 0, true)).toEqual({ edit: true, addToNode: false, renameDelete: true });
      // Renaming or deleting an asset a node names rewrites that node's setting: the API refuses it.
      expect(assetActions(kind, 1, true)).toEqual({ edit: true, addToNode: false, renameDelete: false });
    }
    expect(assetActions("mcp", 0, true)).toEqual({ edit: false, addToNode: false, renameDelete: false });
  });
});
