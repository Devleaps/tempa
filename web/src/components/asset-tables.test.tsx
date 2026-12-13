import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { AssetKindInfo, AssetSummary } from "@/lib/api-types";
import { AssetGroups, MarkdownPreview } from "./asset-tables";

const SKILL: AssetKindInfo = {
  kind: "skill",
  label: "skill",
  layout: "skills/<name>/SKILL.md",
  setting: "skills",
  format: "markdown",
  required: ["name", "description"],
  files: true,
};
const base = { folder: null, pack: null, read_only: false, files: [], used_by: [], issues: [] };
const ASSETS: AssetSummary[] = [
  {
    ...base,
    kind: "skill",
    name: "tdd",
    path: "skills/tdd/SKILL.md",
    folder: "skills/tdd",
    description: "Test first",
    files: [{ path: "checklist.md", size: 10 }],
    used_by: [{ node: "acme", list: "add" }],
    issues: [{ file: "skills/tdd/SKILL.md", line: 2, message: "needs a description", level: "error" }],
  },
  {
    ...base,
    kind: "skill",
    name: "ui-review",
    path: "packs/web/skills/ui-review/SKILL.md",
    pack: "web",
    read_only: true,
    description: null,
  },
];
const noop = () => undefined;

describe("AssetGroups", () => {
  it("lists each kind's assets with who uses them, files, packs and errors", () => {
    const html = renderToStaticMarkup(
      <AssetGroups
        groups={[{ info: SKILL, assets: ASSETS }]}
        selected={null}
        onOpen={noop}
        onCreate={noop}
      />,
    );
    expect(html).toContain('aria-label="Open skill tdd"');
    expect(html).toContain("acme adds it");
    expect(html).toContain("+1 files");
    expect(html).toContain("1 errors");
    expect(html).toContain("pack web");
    expect(html).toContain("not used by any node");
    expect(html).toContain('aria-label="New skill"');
  });

  it("offers no New for a reader and says when a kind has none", () => {
    const html = renderToStaticMarkup(
      <AssetGroups groups={[{ info: SKILL, assets: [] }]} selected={null} onOpen={noop} />,
    );
    expect(html).toContain("None in this draft.");
    expect(html).not.toContain("New skill");
  });

  it("offers a standards owner New only for the kinds they may write (TEMPA-280)", () => {
    const MCP: AssetKindInfo = { ...SKILL, kind: "mcp", label: "MCP endpoint", layout: "mcp/<name>.yaml" };
    const html = renderToStaticMarkup(
      <AssetGroups
        groups={[
          { info: SKILL, assets: [] },
          { info: MCP, assets: [] },
        ]}
        selected={null}
        onOpen={noop}
        onCreate={noop}
        canCreate={(kind) => kind !== "mcp"}
      />,
    );
    expect(html).toContain('aria-label="New skill"');
    expect(html).not.toContain('aria-label="New MCP endpoint"');
  });
});

describe("MarkdownPreview", () => {
  it("renders the body as elements, never as raw HTML", () => {
    const html = renderToStaticMarkup(
      <MarkdownPreview source={"# Title\n\n<script>alert(1)</script> and **bold**\n\n- [x] done"} />,
    );
    expect(html).toContain("<h3");
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).toContain("<strong><span>bold</span></strong>");
    expect(html).toContain('type="checkbox"');
  });

  it("says when there is nothing to preview", () => {
    expect(renderToStaticMarkup(<MarkdownPreview source="" />)).toContain("Nothing to preview yet.");
  });
});
