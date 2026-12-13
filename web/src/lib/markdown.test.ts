import { describe, expect, it } from "vitest";
import { headingSlug, parseInline, parseMarkdown, safeHref, type Block } from "./markdown";

describe("parseMarkdown", () => {
  it("reads headings, paragraphs, lists with task boxes, code, quotes and rules", () => {
    const blocks = parseMarkdown(
      "# Title\n\nSome *text* that\nwraps.\n\n- [ ] red\n- [x] green\n\n1. one\n2. two\n\n```sh\npnpm test\n```\n\n> quoted\n\n---\n",
    );
    expect(blocks.map((b) => b.type)).toEqual([
      "heading",
      "paragraph",
      "list",
      "list",
      "code",
      "quote",
      "rule",
    ]);
    expect(blocks[0]).toEqual({ type: "heading", level: 1, children: [{ type: "text", text: "Title" }] });
    expect(blocks[1]).toEqual({
      type: "paragraph",
      children: [
        { type: "text", text: "Some " },
        { type: "em", children: [{ type: "text", text: "text" }] },
        { type: "text", text: " that wraps." },
      ],
    });
    expect(blocks[2]).toMatchObject({ ordered: false, items: [{ task: false }, { task: true }] });
    expect(blocks[3]).toMatchObject({ ordered: true });
    expect(blocks[4]).toEqual({ type: "code", lang: "sh", text: "pnpm test" });
  });

  it("keeps an unclosed fence as code to the end", () => {
    expect(parseMarkdown("```\nopen")).toEqual([{ type: "code", lang: "", text: "open" }]);
  });

  it("returns nothing for an empty body", () => {
    expect(parseMarkdown("\n\n")).toEqual([]);
  });

  it("reads a table with escaped pipes (TEMPA-104)", () => {
    const blocks = parseMarkdown(
      "| Path | What |\n|------|:----:|\n| `/a` | one \\| two |\n| `/b` |\n\nafter",
    );
    expect(blocks[0]).toEqual({
      type: "table",
      head: [[{ type: "text", text: "Path" }], [{ type: "text", text: "What" }]],
      rows: [
        [[{ type: "code", text: "/a" }], [{ type: "text", text: "one | two" }]],
        [[{ type: "code", text: "/b" }], []],
      ],
    });
    expect(blocks[1]).toMatchObject({ type: "paragraph" });
  });

  it("keeps wrapped lines, nested lists and code inside a list item (TEMPA-104)", () => {
    const blocks = parseMarkdown(
      "- first item\n  wraps here\n  - nested\n  - also\n- second\n\n  ```sh\n  tempa sync\n  ```\n- third",
    );
    expect(blocks).toHaveLength(1);
    const list = blocks[0] as Extract<Block, { type: "list" }>;
    expect(list.items).toHaveLength(3);
    expect(list.items[0]!.children).toEqual([{ type: "text", text: "first item wraps here" }]);
    expect(list.items[0]!.blocks).toEqual([
      expect.objectContaining({ type: "list", items: [expect.anything(), expect.anything()] }),
    ]);
    expect(list.items[1]!.blocks).toEqual([{ type: "code", lang: "sh", text: "tempa sync" }]);
    expect(list.items[2]!.blocks).toBeUndefined();
  });

  it("does not take snake_case for emphasis", () => {
    expect(parseInline("set TEMPA_WEB_URL and _this_")).toEqual([
      { type: "text", text: "set TEMPA_WEB_URL and " },
      { type: "em", children: [{ type: "text", text: "this" }] },
    ]);
  });
});

describe("headingSlug", () => {
  it("makes GitHub-style anchors", () => {
    expect(headingSlug(parseInline("Writing and testing policies in the UI (TEMPA-087)"))).toBe(
      "writing-and-testing-policies-in-the-ui-tempa-087",
    );
    expect(headingSlug(parseInline("`tempa setup`"))).toBe("tempa-setup");
    expect(headingSlug(parseInline("GET /v1/profile"))).toBe("get-v1profile");
    expect(headingSlug(parseInline("steps.yaml: the SDLC step model"))).toBe("stepsyaml-the-sdlc-step-model");
  });
});

describe("parseInline", () => {
  it("reads code, bold and links", () => {
    expect(parseInline("run `pnpm test` **now**, see [docs](https://example.com/docs)")).toEqual([
      { type: "text", text: "run " },
      { type: "code", text: "pnpm test" },
      { type: "text", text: " " },
      { type: "strong", children: [{ type: "text", text: "now" }] },
      { type: "text", text: ", see " },
      { type: "link", href: "https://example.com/docs", children: [{ type: "text", text: "docs" }] },
    ]);
  });

  it("drops link targets that could run code", () => {
    expect(parseInline("[x](javascript:alert(1))")[0]).toMatchObject({ type: "link", href: null });
  });
});

describe("safeHref", () => {
  it("allows web, mail and relative links only", () => {
    expect(safeHref("https://example.com")).toBe("https://example.com");
    expect(safeHref("mailto:a@example.com")).toBe("mailto:a@example.com");
    expect(safeHref("checklist.md")).toBe("checklist.md");
    expect(safeHref("data:text/html,x")).toBeNull();
    expect(safeHref("JavaScript:x")).toBeNull();
  });
});
