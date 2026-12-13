/**
 * My profile (TEMPA-258): how a repo picked the viewer's profile, in words, and the repos to choose from. Pure,
 * so it is tested without React.
 */
import type { MatchedBy, MyDecision } from "./api-types";

/** Why the viewer gets this node's profile in this repo (`matched_by` from `GET /v1/me/profile`). */
export function matchedByNote(matchedBy: MatchedBy, repo: string | null, node: string): string {
  const where = repo ? `In ${repo}` : "Outside a repo";
  switch (matchedBy) {
    case "repo":
      return `${repo ?? "This repo"} belongs to ${node}, so your agent gets that team's profile here.`;
    case "default_team":
      return repo
        ? `${repo} does not belong to a team of yours, so your agent gets your default team's profile (${node}).`
        : `Outside a repo your agent gets your default team's profile (${node}).`;
    case "tenant_default":
      return `${where} you have no team of your own, so your agent gets the organisation's default team (${node}).`;
    case "tenant":
      return `${where} you have no team of your own, so your agent gets the organisation's profile (${node}).`;
    default:
      return `Your agent gets the profile of ${node}.`;
  }
}

/** The repos to offer: the one shown first when it is not among the recent ones, then the recent ones. */
export function repoChoices(recent: readonly string[], current: string | null): string[] {
  return current && !recent.includes(current) ? [current, ...recent] : [...recent];
}

/** The newest few of the viewer's decisions, for My profile; the rest are on My decisions. */
export function latestDecisions(decisions: readonly MyDecision[], count = 5): MyDecision[] {
  return [...decisions].sort((a, b) => b.at.localeCompare(a.at)).slice(0, count);
}
