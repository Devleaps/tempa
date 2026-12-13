import { describe, expect, it } from "vitest";
import type { MyDecision } from "./api-types";
import { latestDecisions, matchedByNote, repoChoices } from "./my-profile";

describe("why this profile (TEMPA-258)", () => {
  it("names the team a repo belongs to", () => {
    expect(matchedByNote("repo", "github.com/acme/api", "team-a")).toBe(
      "github.com/acme/api belongs to team-a, so your agent gets that team's profile here.",
    );
  });

  it("falls back to the default team for a repo of another team or no repo", () => {
    expect(matchedByNote("default_team", "github.com/acme/other", "team-a")).toBe(
      "github.com/acme/other does not belong to a team of yours, so your agent gets your default team's profile (team-a).",
    );
    expect(matchedByNote("default_team", null, "team-a")).toBe(
      "Outside a repo your agent gets your default team's profile (team-a).",
    );
  });

  it("says when the viewer has no team of their own", () => {
    expect(matchedByNote("tenant_default", null, "general")).toBe(
      "Outside a repo you have no team of your own, so your agent gets the organisation's default team (general).",
    );
    expect(matchedByNote("tenant", "github.com/acme/api", "acme")).toBe(
      "In github.com/acme/api you have no team of your own, so your agent gets the organisation's profile (acme).",
    );
  });
});

describe("repo choices", () => {
  it("puts a repo typed in front of the recent ones, once", () => {
    expect(repoChoices(["a", "b"], "c")).toEqual(["c", "a", "b"]);
    expect(repoChoices(["a", "b"], "b")).toEqual(["a", "b"]);
    expect(repoChoices([], null)).toEqual([]);
  });
});

describe("latest decisions", () => {
  const decision = (at: string): MyDecision => ({
    id: at,
    at,
    tool: "Bash",
    decision: "deny",
    policy_ids: ["python_uv"],
    node: "team-a",
    team: "team-a",
    harness: "claude-code",
    session: "s1",
    exception: true,
    reason: "Your team's python_uv policy denied this call.",
    request: null,
  });

  it("keeps the newest few", () => {
    const all = ["2026-11-01", "2026-11-03", "2026-11-02"].map((d) => decision(`${d}T10:00:00+00:00`));
    expect(latestDecisions(all, 2).map((d) => d.at.slice(0, 10))).toEqual(["2026-11-03", "2026-11-02"]);
  });
});
