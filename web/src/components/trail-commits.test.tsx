import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { type CommitSession, type PullRequestCommits, commitQuery, linkReason } from "@/lib/trail-commits";
import { CommitSearch, FoundCommits, PullRequestCommitTable, commitsSummary } from "./trail-commits";

const A = "a".repeat(40);
const B = "b".repeat(40);

const session: CommitSession = {
  trail_id: "t1",
  session_id: "sess-1",
  harness: "claude-code",
  captured_by: "robin@example.com",
  work_item: null,
  status: "complete",
  how: "tool_call",
  source_sha: null,
  files_matched: null,
  files_changed: null,
};

const commit = (sha: string, sessions: CommitSession[]) => ({
  sha,
  patch_id: null,
  merge: false,
  committed_at: "2026-12-01T10:00:00Z",
  sessions,
});

const commits = (more: Partial<PullRequestCommits> = {}): PullRequestCommits => ({
  reported: true,
  head_sha: B,
  base: "main",
  truncated: false,
  reported_at: null,
  commits: [commit(A, [session]), commit(B, [])],
  unlinked: 1,
  merged_as: [],
  verification: { ok: true, checked: 1, broken_at: null, reason: null },
  ...more,
});

describe("a pull request's commits", () => {
  it("name their sessions and say which commit has none", () => {
    const html = renderToStaticMarkup(<PullRequestCommitTable trailId="p1" commits={commits()} />);
    expect(html).toContain("/evidence/decision-trails/session?id=t1");
    expect(html.match(/no session/g)).toHaveLength(1);
    expect(html).toContain(`/evidence/decision-trails/trail?id=p1&amp;commit=${B}#timeline`);
    expect(commitsSummary(commits())).toBe("2 commits on top of main · 1 without a session");
  });

  it("are not called complete when nobody reported them", () => {
    const none = commits({ reported: false, commits: [], unlinked: 0 });
    expect(commitsSummary(none)).toBe("Not reported");
    expect(renderToStaticMarkup(<PullRequestCommitTable trailId="p1" commits={none} />)).toContain(
      "Commits not known",
    );
  });

  it("show a broken hash chain", () => {
    const verification = { ok: false, checked: 1, broken_at: 2, reason: "changed" };
    const html = renderToStaticMarkup(
      <PullRequestCommitTable trailId="p1" commits={commits({ verification })} />,
    );
    expect(html).toContain("broken at record 2");
  });
});

describe("what a link rests on", () => {
  it("is said in words", () => {
    expect(linkReason(session)).toBe("made by a tool call of the session");
    expect(linkReason({ ...session, how: "same_change", source_sha: A })).toBe(
      "the same change as aaaaaaaaaa",
    );
    expect(linkReason({ ...session, how: "content", files_matched: 1, files_changed: 3 })).toBe(
      "1 of 3 files exactly as the session left it",
    );
  });
});

describe("looking a commit up", () => {
  it("takes an id of 7 characters or more, and nothing else", () => {
    expect(commitQuery(" ABCDEF1 ")).toBe("abcdef1");
    for (const wrong of [undefined, "", "abc123", "main", "../../etc"])
      expect(commitQuery(wrong)).toBe(undefined);
  });

  it("says what is wrong with something else, as text", () => {
    const html = renderToStaticMarkup(<CommitSearch value={'"><script>'} invalid />);
    expect(html).toContain('aria-describedby="commit-error"');
    expect(html).not.toContain("<script>");
  });

  it("shows the sessions and the pull request's role, and says so when nothing names the commit", () => {
    const pr = {
      trail_id: "p1",
      repo: "github.com/devleaps/shop",
      pr_number: 12,
      pr_url: "https://example.com",
    };
    const found = { repo: pr.repo, sha: A, linked: true, sessions: [session] };
    const html = renderToStaticMarkup(
      <FoundCommits commits={[{ ...found, pull_requests: [{ ...pr, role: "squash" }] }]} />,
    );
    expect(html).toContain("its squash commit");
    expect(html).toContain("sess-1");
    expect(renderToStaticMarkup(<FoundCommits commits={[]} />)).toContain("Nothing names this commit");
  });
});
