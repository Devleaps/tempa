// Degrade rule `standards-within-size-cap`: pack the profile's standards into one instructions document
// (AGENTS.md for Codex) under a byte cap. Locked standards go first; standards go in full in that order until
// one no longer fits, and from there each is a one-line summary with a pointer to its full text, which the
// renderer writes as its own file. Text is never cut mid-file; when even the summaries do not fit, the result
// says so (`fits: false`) and the renderer reports it. Pure.
import type { Asset } from "../generated/index.js";
import { splitFrontmatter } from "./markdown.js";

export interface SizeCapOptions {
  /** Byte budget for the whole document (UTF-8), preamble included. */
  capBytes: number;
  /** Where the renderer writes a standard's full text, as the document should name it. */
  fullTextPath: (standard: Asset) => string;
  /** Text before the standards, for example the Tempa header and a title. Counts toward the cap. */
  preamble?: string;
  /** Longest summary line before the pointer, in characters. */
  summaryChars?: number;
}

export interface PackedStandards {
  content: string;
  bytes: number;
  /** Standards in full, in document order. */
  full: string[];
  /** Standards as a summary with a pointer, in document order. */
  summarised: string[];
  /** False when even the summaries exceed the cap; the renderer must report it, not cut the text. */
  fits: boolean;
}

const bytes = (text: string) => Buffer.byteLength(text, "utf8");
const isLocked = (s: Asset) => s.why?.mode === "locked";

/** Locked standards first, otherwise the profile's order. */
export function orderStandards(standards: Asset[]): Asset[] {
  return [...standards.filter(isLocked), ...standards.filter((s) => !isLocked(s))];
}

function fullSection(s: Asset): string {
  const body = splitFrontmatter(s.content).body.replace(/\s+$/, "");
  return `## ${s.name}${isLocked(s) ? " (locked)" : ""}\n\n${body}\n`;
}

function firstLine(s: Asset): string {
  if (s.description?.trim()) return s.description.trim().split("\n")[0] as string;
  const line = splitFrontmatter(s.content)
    .body.split("\n")
    .map((l) => l.replace(/^#+\s*/, "").trim())
    .find(Boolean);
  return line ?? s.name;
}

function summaryLine(s: Asset, options: SizeCapOptions): string {
  const max = options.summaryChars ?? 160;
  const text = firstLine(s);
  const short = text.length > max ? `${text.slice(0, max - 1).trimEnd()}…` : text;
  const locked = isLocked(s) ? " (locked)" : "";
  return `- \`${s.name}\`${locked}: ${short} Full text: \`${options.fullTextPath(s)}\``;
}

function assemble(full: Asset[], summarised: Asset[], options: SizeCapOptions): string {
  const parts: string[] = [];
  if (options.preamble) parts.push(options.preamble.replace(/\s+$/, ""));
  for (const s of full) parts.push(fullSection(s).replace(/\n$/, ""));
  if (summarised.length) {
    parts.push(
      [
        "## More standards",
        "",
        "These standards are summarised to stay within this file's size limit. Read the full text before " +
          "working on anything they cover.",
        "",
        ...summarised.map((s) => summaryLine(s, options)),
      ].join("\n"),
    );
  }
  return parts.length ? `${parts.join("\n\n")}\n` : "";
}

export function standardsWithinSizeCap(standards: Asset[], options: SizeCapOptions): PackedStandards {
  const ordered = orderStandards(standards);
  // The first standard whose full text no longer fits (with the rest summarised) ends the full text.
  let cut = ordered.findIndex(
    (_, i) => bytes(assemble(ordered.slice(0, i + 1), ordered.slice(i + 1), options)) > options.capBytes,
  );
  if (cut === -1) cut = ordered.length;
  const full = ordered.slice(0, cut);
  const summarised = ordered.slice(cut);
  const content = assemble(full, summarised, options);
  const size = bytes(content);
  return {
    content,
    bytes: size,
    full: full.map((s) => s.name),
    summarised: summarised.map((s) => s.name),
    fits: size <= options.capBytes,
  };
}
