import { describe, expect, it } from "vitest";
import { CONTENT_CLI_SUMMARY } from "./collected";
import { SUPPORTED_HARNESSES, WHY_HUB, WHY_PAGES, whyPage, whyPaths, type WhyPage } from "./positioning";
import { HARNESSES } from "./product";

/** Every string a page shows. */
function texts(page: WhyPage): string[] {
  return [
    page.label,
    page.title,
    page.lead,
    ...page.sections.flatMap((s) => [
      s.heading,
      ...(s.paragraphs ?? []),
      ...(s.points ?? []).flatMap((p) => [p.title, p.body]),
    ]),
    ...(page.comparison ? [page.comparison.caption, ...page.comparison.rows.flat()] : []),
  ];
}

const ALL = [WHY_HUB, ...WHY_PAGES];

describe("the positioning pages (TEMPA-103)", () => {
  it("has the vendor-settings and persona pages, each with its own slug and title", () => {
    expect(WHY_PAGES.map((p) => p.slug)).toEqual([
      "vendor-settings",
      "engineering-leads",
      "platform-teams",
      "security",
    ]);
    expect(new Set(ALL.map((p) => p.title)).size).toBe(ALL.length);
    expect(whyPage("security")?.title).toContain("security");
    expect(whyPage("nope")).toBeUndefined();
    expect(whyPaths()).toEqual(["/why", ...WHY_PAGES.map((p) => `/why/${p.slug}`)]);
  });

  it("finds a module's page in the pages it is given", () => {
    const hosted: WhyPage = {
      slug: "hosted",
      label: "Hosted",
      title: "Hosted by us",
      lead: "Where.",
      sections: [],
    };
    expect(whyPage("hosted")).toBeUndefined();
    expect(whyPage("hosted", [...WHY_PAGES, hosted])).toBe(hosted);
    expect(whyPaths([hosted])).toEqual(["/why", "/why/hosted"]);
  });

  it("holds for any installation: no hosting provider or operator named", () => {
    // A hosted service's own page (where it runs, who runs it) comes from its module, the slot `whyPages`. The
    // makers may be named (early-access plugins need their grant); who hosts or runs it may not.
    for (const page of ALL) {
      for (const text of texts(page)) {
        expect(text, page.slug).not.toMatch(/Scaleway|EU-hosted|(run|hosted|operated) by Devleaps/i);
      }
    }
  });

  it("names the supported harnesses from the capability list", () => {
    expect(SUPPORTED_HARNESSES).toBe("Claude Code, Codex, GitHub Copilot, Gemini CLI and Antigravity");
    expect(WHY_HUB.lead).toContain(SUPPORTED_HARNESSES);
  });

  it("never calls a planned harness supported", () => {
    const plannedNames = HARNESSES.filter((h) => !h.supported).map((h) => h.name);
    for (const page of ALL) {
      for (const text of texts(page)) {
        for (const name of plannedNames) {
          if (text.includes(name)) expect(text, page.slug).toContain(`${name} (planned)`);
        }
      }
    }
  });

  it("says prompt capture is per repo since the CLI with #631, with no known issue left", () => {
    const all = ALL.flatMap(texts).join(" ");
    expect(all).toContain(CONTENT_CLI_SUMMARY);
    expect(all).not.toMatch(/known issue/i);
  });

  it("never promises compliance and writes no prices", () => {
    for (const page of ALL) {
      for (const text of texts(page)) {
        // "does not make you compliant" is the one way the word may appear.
        expect(text.replace(/does not make you compliant/g, ""), page.slug).not.toMatch(
          /AI Act compliance|compliant|certified/i,
        );
        expect(text, page.slug).not.toMatch(/[€$]\s?\d/);
      }
    }
  });

  it("compares with the vendors' own settings in rows of equal width", () => {
    const comparison = whyPage("vendor-settings")!.comparison!;
    expect(comparison.columns).toHaveLength(3);
    for (const row of comparison.rows) expect(row).toHaveLength(comparison.columns.length);
  });
});
