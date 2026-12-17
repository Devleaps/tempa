/**
 * A small Markdown reader for the asset editors' live preview (TEMPA-086) and the public docs (TEMPA-104):
 * headings, paragraphs, lists (with task boxes, and wrapped lines, nested lists or code inside an item),
 * tables, fenced code, block quotes, rules, and inline code, bold, italics and links. It returns data, not
 * HTML: the views render it as React elements, so nothing in a file is ever injected as markup, and a link
 * keeps only an http(s), mailto or relative target. It is not CommonMark: the harness reads the file itself.
 */

export type Inline =
  | { type: "text"; text: string }
  | { type: "code"; text: string }
  | { type: "strong"; children: Inline[] }
  | { type: "em"; children: Inline[] }
  | { type: "link"; href: string | null; children: Inline[] };

export interface ListItem {
  task: boolean | null;
  children: Inline[];
  /** What follows the item's first paragraph: a nested list, code, more paragraphs. */
  blocks?: Block[];
}

export type Block =
  | { type: "heading"; level: number; children: Inline[] }
  | { type: "paragraph"; children: Inline[] }
  | { type: "list"; ordered: boolean; items: ListItem[] }
  | { type: "table"; head: Inline[][]; rows: Inline[][][] }
  | { type: "code"; lang: string; text: string }
  | { type: "quote"; children: Inline[] }
  | { type: "rule" };

const SAFE_HREF = /^(https?:\/\/|mailto:|#|\/|\.{0,2}\/|[\w.-]+(\/|$|#))/i;

/** A link target the preview may follow; anything else (javascript:, data:) is dropped. */
export function safeHref(href: string): string | null {
  const target = href.trim();
  if (/^[a-z][a-z0-9+.-]*:/i.test(target) && !/^(https?|mailto):/i.test(target)) return null;
  return SAFE_HREF.test(target) ? target : null;
}

// Underscores only emphasise at word boundaries, so snake_case and TEMPA_WEB_URL stay text.
const INLINE =
  /(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)|\*\*([^*]+?)\*\*|(?<!\w)__([^_]+?)__(?!\w)|\*([^*\s][^*]*?)\*|(?<!\w)_([^_\s][^_]*?)_(?!\w)|\[([^\]]+)\]\(([^)\s]+)\)/;

export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  let rest = text;
  while (rest) {
    const match = INLINE.exec(rest);
    if (!match) {
      out.push({ type: "text", text: rest });
      break;
    }
    if (match.index) out.push({ type: "text", text: rest.slice(0, match.index) });
    const [whole, , code, strong, strong2, em, em2, label, href] = match;
    if (code !== undefined) out.push({ type: "code", text: code.trim() || code });
    else if (strong !== undefined || strong2 !== undefined)
      out.push({ type: "strong", children: parseInline((strong ?? strong2)!) });
    else if (em !== undefined || em2 !== undefined)
      out.push({ type: "em", children: parseInline((em ?? em2)!) });
    else out.push({ type: "link", href: safeHref(href!), children: parseInline(label!) });
    rest = rest.slice(match.index + whole.length);
  }
  return out;
}

/** The text of inline content, without its markup. */
export function plainText(items: Inline[]): string {
  return items.map((item) => ("text" in item ? item.text : plainText(item.children))).join("");
}

/** A heading's anchor as GitHub makes it, so `file.md#anchor` links keep working. */
export function headingSlug(items: Inline[]): string {
  return plainText(items)
    .toLowerCase()
    .replace(/[^\p{L}\p{N} _-]/gu, "")
    .replace(/ /g, "-");
}

const HEADING = /^(#{1,6})\s+(.*?)\s*#*\s*$/;
const ITEM = /^(\s{0,3})([-*+]|\d{1,9}[.)])(\s+)(.*)$/;
const TASK = /^\[([ xX])\]\s+(.*)$/;
const FENCE = /^\s{0,3}(`{3,}|~{3,})\s*([\w+-]*)/;
const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const TABLE_SEPARATOR = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

function indentOf(line: string): number {
  return line.length - line.trimStart().length;
}

function isTableStart(lines: string[], i: number): boolean {
  const next = lines[i + 1];
  return (
    lines[i]!.trimStart().startsWith("|") &&
    next !== undefined &&
    next.includes("|") &&
    TABLE_SEPARATOR.test(next)
  );
}

/** A table row's cells; `\|` is a pipe inside a cell. */
function tableCells(line: string): string[] {
  const inner = line
    .trim()
    .replace(/^\|/, "")
    .replace(/(?<!\\)\|$/, "");
  return inner.split(/(?<!\\)\|/).map((cell) => cell.trim().replace(/\\\|/g, "|"));
}

function parseTable(lines: string[], start: number): { block: Block; next: number } {
  const head = tableCells(lines[start]!).map(parseInline);
  const rows: Inline[][][] = [];
  let i = start + 2;
  while (i < lines.length && lines[i]!.trimStart().startsWith("|")) {
    const cells = tableCells(lines[i++]!).slice(0, head.length).map(parseInline);
    while (cells.length < head.length) cells.push([]);
    rows.push(cells);
  }
  return { block: { type: "table", head, rows }, next: i };
}

/**
 * A list from `start`: each item takes the lines indented deeper than its marker (also after a blank line),
 * read as Markdown of their own, so wrapped text, nested lists and code stay inside the item.
 */
function parseList(lines: string[], start: number): { block: Block; next: number } {
  const first = ITEM.exec(lines[start]!)!;
  const base = first[1]!.length;
  const ordered = /\d/.test(first[2]!);
  const items: ListItem[] = [];
  let i = start;
  while (i < lines.length) {
    const marker = ITEM.exec(lines[i]!);
    if (!marker || marker[1]!.length !== base || /\d/.test(marker[2]!) !== ordered) break;
    const contentIndent = base + marker[2]!.length + Math.min(marker[3]!.length, 4);
    const body = [marker[4]!];
    i += 1;
    while (i < lines.length) {
      const line = lines[i]!;
      if (!line.trim()) {
        let j = i;
        while (j < lines.length && !lines[j]!.trim()) j += 1;
        if (j >= lines.length || indentOf(lines[j]!) <= base) break;
        while (i < j) body.push(lines[i++]!.trim());
        continue;
      }
      const indent = indentOf(line);
      if (indent <= base) break;
      body.push(line.slice(Math.min(indent, contentIndent)));
      i += 1;
    }
    const task = TASK.exec(body[0]!);
    if (task) body[0] = task[2]!;
    const inner = parseMarkdown(body.join("\n"));
    const lead = inner[0]?.type === "paragraph" ? inner.shift() : undefined;
    items.push({
      task: task ? task[1] !== " " : null,
      children: lead?.type === "paragraph" ? lead.children : [],
      ...(inner.length ? { blocks: inner } : {}),
    });
  }
  return { block: { type: "list", ordered, items }, next: i };
}

function startsBlock(lines: string[], i: number): boolean {
  const line = lines[i]!;
  return (
    HEADING.test(line) ||
    FENCE.test(line) ||
    ITEM.test(line) ||
    line.trimStart().startsWith(">") ||
    isTableStart(lines, i)
  );
}

export function parseMarkdown(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i]!;
    const fence = FENCE.exec(line);
    if (fence) {
      const close = fence[1]!;
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i]!.trimStart().startsWith(close)) body.push(lines[i++]!);
      i += 1; // the closing fence (or the end)
      blocks.push({ type: "code", lang: fence[2] ?? "", text: body.join("\n") });
      continue;
    }
    if (!line.trim()) {
      i += 1;
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({ type: "heading", level: heading[1]!.length, children: parseInline(heading[2]!) });
      i += 1;
      continue;
    }
    if (RULE.test(line)) {
      blocks.push({ type: "rule" });
      i += 1;
      continue;
    }
    if (line.trimStart().startsWith(">")) {
      const quoted: string[] = [];
      while (i < lines.length && lines[i]!.trimStart().startsWith(">"))
        quoted.push(lines[i++]!.trimStart().replace(/^>\s?/, ""));
      blocks.push({ type: "quote", children: parseInline(quoted.join(" ")) });
      continue;
    }
    const nested = isTableStart(lines, i)
      ? parseTable(lines, i)
      : ITEM.test(line)
        ? parseList(lines, i)
        : null;
    if (nested) {
      blocks.push(nested.block);
      i = nested.next;
      continue;
    }
    const paragraph: string[] = [line.trim()];
    i += 1;
    while (i < lines.length && lines[i]!.trim() && !startsBlock(lines, i)) paragraph.push(lines[i++]!.trim());
    blocks.push({ type: "paragraph", children: parseInline(paragraph.join(" ")) });
  }
  return blocks;
}
