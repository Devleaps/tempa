/**
 * Switching the source of truth (TEMPA-090): pure helpers for the panel on the Config page. tempa-api reads the
 * config repo, diffs it against live and does the export, import or switch; these only word its answers.
 */
import type { ConfigMode, DraftPullRequest, FileChangeSummary } from "./api-types";

/** "2 added, 1 changed" or "no differences". */
export function summaryText(summary: FileChangeSummary | undefined): string {
  if (!summary) return "";
  const parts = (["added", "removed", "changed"] as const)
    .filter((key) => summary[key] > 0)
    .map((key) => `${summary[key]} ${key}`);
  return parts.length ? parts.join(", ") : "no differences";
}

export const MODE_TEXT: Record<ConfigMode, string> = {
  git: "Git: the config repo is the truth; changes are pull requests and every push syncs",
  managed: "Managed: Tempa is the truth; drafts publish here and the Git sync is off",
};

/** Where a draft's pull request is (TEMPA-089): the pull request itself, else the host's page to open it,
 * else nothing to link (a host Tempa does not know). */
export function pullRequestLink(
  pr: DraftPullRequest | null | undefined,
): { href: string; label: string } | null {
  if (!pr) return null;
  if (pr.url) return { href: pr.url, label: `Pull request #${pr.number ?? ""}`.trim() };
  if (pr.compare_url) return { href: pr.compare_url, label: "Open the pull request" };
  return null;
}

/** The mode to offer switching to. */
export function otherMode(mode: ConfigMode): ConfigMode {
  return mode === "git" ? "managed" : "git";
}
