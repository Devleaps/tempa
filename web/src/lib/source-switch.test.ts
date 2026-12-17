import { describe, expect, it } from "vitest";
import { MODE_TEXT, otherMode, pullRequestLink, summaryText } from "./source-switch";

describe("switching the source of truth (TEMPA-090)", () => {
  it("words a diff summary", () => {
    expect(summaryText({ added: 2, removed: 0, changed: 1 })).toBe("2 added, 1 changed");
    expect(summaryText({ added: 0, removed: 0, changed: 0 })).toBe("no differences");
    expect(summaryText(undefined)).toBe("");
  });

  it("links a draft's pull request, else the page to open it (TEMPA-089)", () => {
    const pr = {
      branch: "tempa/draft-1-r2",
      sha: "abc",
      url: null,
      number: null,
      compare_url: null,
      revision: 2,
      base: "def",
      error: null,
      at: "2026-11-04T10:00:00Z",
      by: "owner@example.com",
    };
    expect(pullRequestLink(null)).toBeNull();
    expect(pullRequestLink(pr)).toBeNull();
    expect(pullRequestLink({ ...pr, compare_url: "https://gitlab.com/x" })).toEqual({
      href: "https://gitlab.com/x",
      label: "Open the pull request",
    });
    expect(pullRequestLink({ ...pr, url: "https://github.com/a/b/pull/3", number: 3 })?.label).toBe(
      "Pull request #3",
    );
  });

  it("offers the other mode", () => {
    expect(otherMode("git")).toBe("managed");
    expect(otherMode("managed")).toBe("git");
    expect(MODE_TEXT.managed).toMatch(/Git sync is off/);
  });
});
