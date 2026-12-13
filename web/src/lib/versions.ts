/**
 * Config versions you can inspect (TEMPA-271): what brought each in, who, how it is named, and the Versions
 * page's query (`?version=<id>` opens one, `&file=<path>` one of its files, `?compare=<id>&against=<id>`
 * compares two). Pure, so every case is tested without React.
 */
import type { ConfigIssue, ConfigVersion } from "./api-types";
import { shortSha } from "./why";

export const VERSIONS_HREF = "/config/versions";

const ORIGIN_LABELS: Record<string, string> = {
  git: "Git sync",
  draft: "Draft",
  pack: "Library pack",
  upload: "Upload",
  import: "Import from Git",
};

type Origin = Pick<ConfigVersion, "origin" | "source">;

/** What brought the version in (`git`, `draft`, `pack`, ...); an api before `origin` is answered from `source`. */
export function versionOrigin(version: Origin): string {
  if (version.origin) return version.origin;
  const source = version.source ?? "github";
  if (source === "github" || source === "git") return "git";
  if (source === "ui" || source === "mcp") return "draft";
  return source;
}

/** The origin for people: "Git sync", "Draft", "Library pack", "Upload", "Import from Git". */
export function originLabel(version: Origin): string {
  const origin = versionOrigin(version);
  return ORIGIN_LABELS[origin] ?? origin;
}

/** Who brought it in: a person's e-mail as is, `github:<login>` as the login, Tempa's own jobs as Tempa. */
export function publishedBy(createdBy: string | null | undefined): string {
  if (!createdBy) return "unknown";
  if (createdBy.startsWith("github:")) return `${createdBy.slice("github:".length)} (GitHub push)`;
  if (createdBy.startsWith("tempa:")) return `Tempa (${createdBy.slice("tempa:".length).replace(/-/g, " ")})`;
  return createdBy;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The version's short name: a commit's short sha, a draft or upload id's first part. */
export function versionName(version: { sha: string; base_sha?: string | null; source_ref?: string }): string {
  const ref = version.source_ref ?? version.sha;
  if (UUID.test(ref)) return ref.slice(0, 8);
  return shortSha(version.base_sha ?? ref);
}

/** A validator issue as one line: `file:line: level: message`. */
export function issueText(issue: ConfigIssue | string): string {
  if (typeof issue === "string") return issue;
  const where = issue.file ? `${issue.file}${issue.line ? `:${issue.line}` : ""}: ` : "";
  return `${where}${issue.level && issue.level !== "error" ? `${issue.level}: ` : ""}${issue.message ?? ""}`;
}

export interface VersionQuery {
  /** The version open in the detail dialog. */
  version: string | null;
  /** One of its files, shown read-only. */
  file: string | null;
  /** The version compared ... */
  compare: string | null;
  /** ... with this one: a version id, `previous` or `live`. */
  against: string | null;
}

type SearchParams = Record<string, string | string[] | undefined>;

function one(value: string | string[] | undefined, max: number): string | null {
  const first = Array.isArray(value) ? value[0] : value;
  const trimmed = first?.trim();
  return trimmed && trimmed.length <= max ? trimmed : null;
}

/** The page's query; anything missing, empty or absurdly long is null. */
export function parseVersionQuery(params: SearchParams): VersionQuery {
  return {
    version: one(params.version, 100),
    file: one(params.file, 1024),
    compare: one(params.compare, 100),
    against: one(params.against, 100),
  };
}

/** The Versions page with a version, a file of it, or a compare open. */
export function versionsHref(query: Partial<VersionQuery> = {}): string {
  const search = new URLSearchParams();
  for (const key of ["version", "file", "compare", "against"] as const) {
    const value = query[key];
    if (value) search.set(key, value);
  }
  const qs = search.toString();
  return qs ? `${VERSIONS_HREF}?${qs}` : VERSIONS_HREF;
}

/** What the compare is against, in words. */
export function againstLabel(against: string | null, name: string | null): string {
  if (name) return name;
  if (against === "live") return "the live version";
  return "the version published before it";
}

/** A file's size for people. */
export function fileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}
