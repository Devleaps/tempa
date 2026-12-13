// Markdown building blocks every renderer shares: frontmatter, the Tempa header, asset names. Pure.
import type { Asset } from "../generated/index.js";
import type { AssetKind, PlannedFile } from "./plan.js";
import { header } from "./plan.js";

/** Asset names that are safe as file and folder names (`tempa-<name>`). */
export const NAME_PATTERN = /^[a-z0-9][a-z0-9-]*$/;

interface Split {
  /** Frontmatter lines between the `---` fences, or null when there is none. */
  frontmatter: string[] | null;
  body: string;
}

export function splitFrontmatter(content: string): Split {
  const text = content.replace(/\r\n/g, "\n");
  if (!text.startsWith("---\n")) return { frontmatter: null, body: text };
  const end = text.indexOf("\n---", 3);
  if (end === -1) return { frontmatter: null, body: text };
  const after = text.slice(end + 4);
  if (after !== "" && !after.startsWith("\n")) return { frontmatter: null, body: text };
  return { frontmatter: text.slice(4, end).split("\n"), body: after.replace(/^\n/, "") };
}

/** Set a top-level `key: value` in frontmatter lines, replacing an existing one. */
export function setFrontmatterKey(lines: string[], key: string, value: string): string[] {
  const line = `${key}: ${value}`;
  const index = lines.findIndex((l) => new RegExp(`^${key}\\s*:`).test(l));
  if (index === -1) return [line, ...lines];
  const next = [...lines];
  next[index] = line;
  // Drop the continuation lines of a multi-line value.
  while (next[index + 1] !== undefined && /^\s+\S/.test(next[index + 1] as string)) next.splice(index + 1, 1);
  return next;
}

/** Drop a top-level key and its continuation lines. */
export function removeFrontmatterKey(lines: string[], key: string): string[] {
  const index = lines.findIndex((l) => new RegExp(`^${key}\\s*:`).test(l));
  if (index === -1) return lines;
  let end = index + 1;
  while (lines[end] !== undefined && /^\s+\S/.test(lines[end] as string)) end++;
  return [...lines.slice(0, index), ...lines.slice(end)];
}

/** A YAML scalar: plain when it is safe, else a JSON string (valid YAML). */
export function yamlString(value: string): string {
  return /^[\w .,()/-]+$/.test(value) && !/^[\s-]/.test(value) ? value : JSON.stringify(value);
}

/**
 * Header after the frontmatter (Claude Code needs frontmatter first). For skills and agents the frontmatter
 * `name` becomes `tempa-<name>` so it matches the file or folder, and a missing frontmatter is created.
 */
export function renderMarkdown(asset: Asset, kind: AssetKind, profileVersion: string): string {
  const top = header(profileVersion, asset.content_hash);
  const split = splitFrontmatter(asset.content);
  const body = split.body;
  let frontmatter = split.frontmatter;
  if (kind === "skill" || kind === "agent") {
    frontmatter = frontmatter ?? [];
    frontmatter = setFrontmatterKey(frontmatter, "name", `tempa-${asset.name}`);
    if (!frontmatter.some((l) => /^description\s*:/.test(l))) {
      frontmatter = [...frontmatter, `description: ${yamlString(asset.description ?? asset.name)}`];
    }
  }
  const text = body.endsWith("\n") || body === "" ? body : `${body}\n`;
  if (!frontmatter) return `${top}\n\n${text}`;
  return `---\n${frontmatter.join("\n")}\n---\n${top}\n\n${text}`;
}

/**
 * A skill as files in `<root>/tempa-<name>/`: SKILL.md and its extra files (Markdown ones with the header).
 * Extra files whose path would leave the folder are reported in `skipped`.
 */
export function skillFiles(
  root: string,
  asset: Asset,
  profileVersion: string,
): { files: PlannedFile[]; skipped: { asset: string; reason: string }[] } {
  const dir = `${root}/tempa-${asset.name}`;
  const files: PlannedFile[] = [
    {
      path: `${dir}/SKILL.md`,
      content: renderMarkdown(asset, "skill", profileVersion),
      kind: "skill",
      asset: asset.name,
    },
  ];
  const skipped: { asset: string; reason: string }[] = [];
  for (const [rel, text] of Object.entries(asset.files ?? {})) {
    const safe = safeRelativePath(rel);
    if (!safe) {
      skipped.push({ asset: asset.name, reason: `unsafe file path ${rel}` });
      continue;
    }
    const content = safe.toLowerCase().endsWith(".md")
      ? `${header(profileVersion, asset.content_hash)}\n\n${text}`
      : text;
    files.push({ path: `${dir}/${safe}`, content, kind: "skill", asset: asset.name });
  }
  return { files, skipped };
}

/** A skill's extra file path, if it stays inside the skill folder. */
export function safeRelativePath(path: string): string | undefined {
  const parts = path.replace(/\\/g, "/").split("/");
  if (!path || path.startsWith("/") || parts.some((p) => p === ".." || p === "." || p === ""))
    return undefined;
  if (parts.length === 1 && parts[0]?.toUpperCase() === "SKILL.MD") return undefined;
  return parts.join("/");
}
