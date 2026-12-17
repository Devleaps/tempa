import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { DOC_PAGES, docPage, parseDoc } from "@/lib/docs";
import { readDoc } from "@/lib/docs-source";
import { DocContent, DocsIndex, DocsNav, DocsToc } from "./docs-view";

const SAMPLE = [
  "# Install",
  "",
  "Read [the CLI](cli.md#tempa-setup), [operations](operations.md) and [the web](https://example.com).",
  "",
  "<!-- TODO(human): an internal note -->",
  "",
  "## Steps",
  "",
  "| Step | What |",
  "|------|------|",
  "| 1 | `tempa login` |",
  "",
  "- one",
  "  - nested",
  "",
  "```sh",
  "tempa sync <repo>",
  "```",
  "",
  "<script>alert(1)</script>",
].join("\n");

describe("the docs view (TEMPA-104)", () => {
  it("renders a doc as elements with anchors, tables, nested lists and code", () => {
    const html = renderToStaticMarkup(<DocContent doc={parseDoc(SAMPLE)} />);
    expect(html).toContain('<h1 id="install"');
    expect(html).toContain('<h2 id="steps"');
    expect(html).toContain('<th scope="col"');
    expect(html).toMatch(/<li[^>]*>.*nested.*<\/li>/);
    expect(html).toContain("tempa sync &lt;repo&gt;");
    expect(html).not.toContain("<script>");
    expect(html).not.toContain("TODO(human)");
  });

  it("links public pages on the site, shows internal ones as text, opens web links apart", () => {
    const html = renderToStaticMarkup(<DocContent doc={parseDoc(SAMPLE)} />);
    expect(html).toContain('href="/docs/cli#tempa-setup"');
    expect(html).not.toContain("operations.md");
    expect(html).toContain(">operations<");
    expect(html).toMatch(/href="https:\/\/example.com"[^>]*target="_blank"[^>]*rel="noopener noreferrer"/);
  });

  it("marks the current page in the docs navigation and lists the page's sections", () => {
    const nav = renderToStaticMarkup(<DocsNav current="policies" />);
    expect(nav).toMatch(/<a aria-current="page"[^>]*href="\/docs\/policies"/);
    expect(nav.match(/aria-current="page"/g)).toHaveLength(2); // the menu and the sidebar
    expect(nav).toContain('aria-label="Docs"');
    const toc = renderToStaticMarkup(<DocsToc headings={parseDoc(SAMPLE).headings} />);
    expect(toc).toContain('href="#steps"');
    expect(toc).not.toContain('href="#install"');
  });

  it("lists every group and page on the start page, with one h1", () => {
    const html = renderToStaticMarkup(<DocsIndex />);
    expect(html.match(/<h1/g)).toHaveLength(1);
    for (const slug of ["install", "config", "policies", "mcp-server"])
      expect(html).toContain(`href="/docs/${slug}"`);
  });

  it("renders every public page with one h1 and no link to an internal doc", async () => {
    for (const page of DOC_PAGES) {
      const doc = parseDoc((await readDoc(page))!);
      const html = renderToStaticMarkup(<DocContent doc={doc} />);
      expect(html.match(/<h1/g), page.file).toHaveLength(1);
      for (const href of html.matchAll(/href="([^"]+)"/g)) {
        expect(href[1], `${page.file}: ${href[1]}`).toMatch(/^(https?:|mailto:|#|\/docs\/)/);
      }
      // An anchor on the page points at a heading that is there.
      const ids = new Set(doc.headings.map((h) => h.id));
      for (const anchor of html.matchAll(/href="#([^"]+)"/g))
        expect(ids.has(anchor[1]!), `${page.file}#${anchor[1]}`).toBe(true);
    }
    const install = renderToStaticMarkup(
      <DocContent doc={parseDoc((await readDoc(docPage("install")!))!)} />,
    );
    expect(install).toContain('id="github-copilot"');
  });
});
