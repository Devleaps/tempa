import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { DraftTreeNode, SettingSpec } from "@/lib/api-types";
import { nestTree } from "@/lib/tree-editor";
import { IssueList, SettingRow, TreeRows } from "./tree-tables";

const base = { repos: [], groups: [], settings: {}, children: [], issues: [] };
const NODES: DraftTreeNode[] = [
  { ...base, id: "acme", kind: "tenant", name: "Acme", parent: null, path: ["acme"], file: "tenant.yaml" },
  {
    ...base,
    id: "team-web",
    kind: "team",
    name: "Web",
    parent: "acme",
    path: ["acme", "team-web"],
    file: "nodes/team-web/node.yaml",
    repos: ["github.com/acme/web"],
    issues: [{ file: "nodes/team-web/node.yaml", line: 4, message: "telemetry is locked", level: "error" }],
  },
];
const noop = () => undefined;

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
    open: "anything",
  },
  docs: "docs/config.md#settings-and-modes",
};

describe("TreeRows", () => {
  it("shows each node with its kind, id, repos and issues, and accessible controls", () => {
    const html = renderToStaticMarkup(
      <TreeRows items={nestTree(NODES)} expanded={new Set(["acme"])} onToggle={noop} onOpen={noop} />,
    );
    expect(html).toContain('aria-expanded="true"');
    expect(html).toContain('aria-label="Collapse Acme"');
    expect(html).toContain('aria-label="Details of Team Web (team-web)"');
    expect(html).toContain("1 repo<");
    expect(html).toContain("1 errors");
  });

  it("hides the children of a collapsed node", () => {
    const html = renderToStaticMarkup(
      <TreeRows items={nestTree(NODES)} expanded={new Set()} onToggle={noop} onOpen={noop} />,
    );
    expect(html).toContain('aria-label="Expand Acme"');
    expect(html).not.toContain("team-web");
  });
});

describe("SettingRow", () => {
  it("shows the node's own setting, the levels above, what they allow and the effective value's why", () => {
    const html = renderToStaticMarkup(
      <SettingRow
        spec={SKILLS}
        setting={{ mode: "open", add: ["lint"] }}
        levels={[{ node: "acme", mode: "extendable", setting: { mode: "extendable", add: ["tdd"] } }]}
        effective={{
          text: "tdd, lint",
          why: [
            { label: "tdd", why: { node: "acme", mode: "extendable", version: "draft:1" } },
            { label: "lint", why: { node: "acme.team-web", mode: "open", version: "draft:1" } },
          ],
        }}
      />,
    );
    expect(html).toContain("open · +lint");
    expect(html).toContain("extendable · +tdd");
    expect(html).toContain("this node may add skills; not remove the ones added above.");
    expect(html).toContain("tdd set at acme (extendable); lint set at acme.team-web (open)");
  });

  it("says when nothing is set here and nothing above", () => {
    const html = renderToStaticMarkup(
      <SettingRow spec={SKILLS} setting={undefined} levels={[]} effective={null} />,
    );
    expect(html).toContain("not set on this node");
    expect(html).not.toContain("Above:");
  });
});

describe("IssueList", () => {
  it("lists issues with file and line", () => {
    const html = renderToStaticMarkup(<IssueList issues={NODES[1]!.issues} />);
    expect(html).toContain("nodes/team-web/node.yaml:4: telemetry is locked");
    expect(renderToStaticMarkup(<IssueList issues={[]} />)).toBe("");
  });
});
