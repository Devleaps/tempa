/**
 * Links into the config repo on GitHub. Editing happens there (by pull request), not in tempa-web; every
 * node and asset view links to its file.
 */
import type { ConfigRepo } from "./env";

function encodePath(path: string): string {
  return path
    .replace(/^\/+/, "")
    .split("/")
    .map((p) => encodeURIComponent(p))
    .join("/");
}

/**
 * A file (`blob`) or, for a path without a file extension such as a policy bundle folder, a `tree`. A path that
 * is already a GitHub URL is a node from the config overlay (docs/config.md), which lives in another repo.
 */
export function fileUrl(repo: ConfigRepo, path: string): string {
  if (path.startsWith("https://github.com/")) return path;
  const last = path.replace(/\/+$/, "").split("/").pop() ?? "";
  const kind = last.includes(".") ? "blob" : "tree";
  return `${repo.url}/${kind}/${encodeURIComponent(repo.branch)}/${encodePath(path.replace(/\/+$/, ""))}`;
}

/** Fallback when the API gave no path: GitHub code search for the node id in the repo's node files. */
export function nodeSearchUrl(repo: ConfigRepo, nodeId: string): string {
  const slug = repo.url.replace(/^https?:\/\/github\.com\//, "");
  const q = `repo:${slug} path:nodes "id: ${nodeId}"`;
  return `https://github.com/search?type=code&q=${encodeURIComponent(q)}`;
}

/** Where a node is defined: its exact file when known, else a search. */
export function nodeUrl(
  repo: ConfigRepo,
  node: { id: string; kind?: string; source?: string | null },
): string {
  if (node.source) return fileUrl(repo, node.source);
  if (node.kind === "tenant") return fileUrl(repo, "tenant.yaml");
  return nodeSearchUrl(repo, node.id);
}

export function commitUrl(repo: ConfigRepo, sha: string): string {
  return `${repo.url}/commit/${encodeURIComponent(sha)}`;
}

/** A commit in the overlay repo, named `owner/name` by the API. */
export function overlayCommitUrl(overlayRepo: string, sha: string): string {
  return `https://github.com/${overlayRepo}/commit/${encodeURIComponent(sha)}`;
}
