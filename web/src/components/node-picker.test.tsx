import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { PickerNode } from "@/lib/node-picker";
import { ConfirmDialog } from "./dialog";
import { NodePicker } from "./node-picker";

const noop = (): void => {};

const NODES: PickerNode[] = [
  { id: "acme", name: "Acme", kind: "tenant", parent: null, path: "acme" },
  { id: "opco-nl", name: "Acme NL", kind: "opco", parent: "acme", path: "acme.opco-nl" },
  { id: "team-web", name: "Web", kind: "team", parent: "opco-nl", path: "acme.opco-nl.team-web" },
];

function options(html: string): string[] {
  return [...html.matchAll(/<li[^>]*role="option"[^>]*>/g)].map((m) => m[0]);
}

describe("the node picker, closed", () => {
  it("is a combobox showing the chosen node's name, labelled by the page's label", () => {
    const html = renderToStaticMarkup(
      <NodePicker id="k-node" nodes={NODES} value="team-web" onChange={noop} />,
    );
    expect(html).toContain('id="k-node"');
    expect(html).toContain('role="combobox"');
    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain('aria-autocomplete="list"');
    expect(html).toContain('value="Web"');
    expect(html).not.toContain('role="listbox"');
    expect(html).not.toContain("<select");
  });

  it("posts the choice under its name in a plain form", () => {
    const html = renderToStaticMarkup(<NodePicker name="node" nodes={NODES} defaultValue="opco-nl" />);
    expect(html).toContain('<input type="hidden" name="node" value="opco-nl"/>');
    expect(html).toContain('value="Acme NL"');
  });

  it("shows the empty option's label when it is the choice", () => {
    const html = renderToStaticMarkup(
      <NodePicker name="node" nodes={NODES} defaultValue="" emptyOption={{ label: "All of my scope" }} />,
    );
    expect(html).toContain('value="All of my scope"');
    expect(html).toContain('<input type="hidden" name="node" value=""/>');
  });

  it("shows the placeholder while nothing is chosen", () => {
    const html = renderToStaticMarkup(
      <NodePicker nodes={NODES} value="" onChange={noop} placeholder="Choose a node" />,
    );
    expect(html).toContain('placeholder="Choose a node"');
    expect(html).toContain('value=""');
  });
});

describe("the node picker, open", () => {
  it("lists the tree with visible depth: indented by padding, a kind icon, name and id", () => {
    const html = renderToStaticMarkup(
      <NodePicker label="Node" nodes={[...NODES].reverse()} value="opco-nl" onChange={noop} defaultOpen />,
    );
    expect(html).toContain('aria-expanded="true"');
    expect(html).toContain('role="listbox"');
    const rows = options(html);
    expect(rows).toHaveLength(3);
    expect(rows[0]).toContain("padding-left:0.5rem");
    expect(rows[1]).toContain("padding-left:1.75rem");
    expect(rows[2]).toContain("padding-left:3rem");
    expect(rows[1]).toContain('aria-selected="true"');
    expect(rows[0]).toContain('aria-selected="false"');
    expect(html.indexOf("Acme NL")).toBeLessThan(html.indexOf(">Web<"));
    expect(html.match(/<svg/g)!.length).toBeGreaterThanOrEqual(4); // a kind icon per row, plus the chevron
    expect(html).toContain(">team-web</span>");
    // No spaces or dots for depth: those collapse or read as noise.
    expect(html).not.toMatch(/>(\u00a0|· )/);
  });

  it("offers the empty option first, outside the tree", () => {
    const html = renderToStaticMarkup(
      <NodePicker
        nodes={NODES}
        value=""
        onChange={noop}
        emptyOption={{ label: "The bundle's node (the first that adds it)" }}
        defaultOpen
      />,
    );
    const rows = options(html);
    expect(rows).toHaveLength(4);
    expect(rows[0]).toContain('aria-selected="true"');
    expect(html.indexOf("the first that adds it")).toBeLessThan(html.indexOf("Acme"));
  });

  it("only shows a scope's subtree", () => {
    const html = renderToStaticMarkup(
      <NodePicker nodes={NODES} value="" onChange={noop} scope="opco-nl" defaultOpen />,
    );
    expect(options(html)).toHaveLength(2);
    expect(html).not.toContain(">Acme<");
  });

  it("says so when there is nothing to choose", () => {
    const html = renderToStaticMarkup(<NodePicker nodes={[]} value="" onChange={noop} defaultOpen />);
    expect(html).toContain("No nodes to choose from.");
  });
});

describe("the node picker, multiple choice", () => {
  it("marks the listbox multi-select, shows the chosen nodes as chips and posts each", () => {
    const html = renderToStaticMarkup(
      <NodePicker
        multiple
        name="canary"
        nodes={NODES}
        value={["team-web", "opco-nl"]}
        onChange={noop}
        defaultOpen
      />,
    );
    expect(html).toContain('aria-multiselectable="true"');
    expect(html.match(/aria-selected="true"/g)).toHaveLength(2);
    expect(html).toContain('aria-label="Unselect Web"');
    expect(html).toContain('aria-label="Unselect Acme NL"');
    expect(html).toContain('<input type="hidden" name="canary" value="team-web"/>');
    expect(html).toContain('<input type="hidden" name="canary" value="opco-nl"/>');
  });
});

describe("the confirmation for a destructive action", () => {
  it("is a dialog that names what goes, with Cancel and the action as a danger button", () => {
    const html = renderToStaticMarkup(
      <ConfirmDialog
        open
        title="Remove reference/checklist.md?"
        confirmLabel="Remove"
        onConfirm={noop}
        onCancel={noop}
      >
        <p>The file is removed from the skill in this draft.</p>
      </ConfirmDialog>,
    );
    expect(html).toContain("<dialog");
    expect(html).toContain("Remove reference/checklist.md?");
    expect(html).toContain("The file is removed from the skill in this draft.");
    expect(html).toContain(">Cancel</button>");
    expect(html).toMatch(/<button type="button" class="[^"]*text-err[^"]*">Remove<\/button>/);
  });

  it("renders nothing inside the dialog until it is opened", () => {
    const html = renderToStaticMarkup(
      <ConfirmDialog open={false} title="Remove x?" confirmLabel="Remove" onConfirm={noop} onCancel={noop} />,
    );
    expect(html).not.toContain("Remove x?");
  });

  it("disables the action while it runs", () => {
    const html = renderToStaticMarkup(
      <ConfirmDialog open busy title="Remove x?" confirmLabel="Remove" onConfirm={noop} onCancel={noop} />,
    );
    expect(html).toMatch(/disabled="">Remove<\/button>/);
  });
});
