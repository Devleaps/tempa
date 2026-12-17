import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { EffectiveCoverage } from "@/lib/api-types";
import { CoverageLine, CoverageMatrix } from "./coverage";

const COVERAGE: EffectiveCoverage = {
  harnesses: [
    { id: "claude-code", name: "Claude Code", support: "supported", epic: "TEMPA-E1", fail_mode: "closed" },
    { id: "codex", name: "Codex", support: "planned", epic: "TEMPA-E14", fail_mode: "open" },
  ],
  rules: { "ask-as-deny": "The hook cannot ask, so an ask becomes a deny." },
  items: [
    {
      section: "skills",
      name: "tdd",
      capabilities: ["skills"],
      harnesses: {
        "claude-code": { level: "enforced", capability: "skills", rule: null, how: "native" },
        codex: { level: "enforced", capability: "skills", rule: null, how: "native" },
      },
    },
    {
      section: "policies",
      name: "universal",
      capabilities: ["deny", "ask"],
      harnesses: {
        "claude-code": { level: "enforced", capability: "ask", rule: null, how: "PreToolUse ask" },
        codex: { level: "degraded", capability: "ask", rule: "ask-as-deny", how: "hooks have no ask" },
      },
    },
  ],
  summary: {
    "claude-code": { enforced: 2, degraded: 0, advisory: 0 },
    codex: { enforced: 1, degraded: 1, advisory: 0 },
  },
};

describe("CoverageMatrix", () => {
  it("shows a column per harness, the counts and a row per item with a gap", () => {
    const html = renderToStaticMarkup(<CoverageMatrix coverage={COVERAGE} />);
    expect(html).toContain("Claude Code");
    expect(html).toContain("planned (TEMPA-E14) · hooks fail open");
    expect(html).toContain("universal");
    expect(html).toContain("Policies");
    expect(html).toContain("degraded: ask-as-deny");
    expect(html).not.toContain(">tdd<");
    expect(html).toContain("The hook cannot ask, so an ask becomes a deny.");
  });

  it("shows the profile's fail mode and where it does not hold (TEMPA-294)", () => {
    const closed = { ...COVERAGE, fail_mode: { setting: "closed" as const, fails_open: ["codex"] } };
    const html = renderToStaticMarkup(<CoverageMatrix coverage={closed} />);
    expect(html).toContain("Fail mode closed");
    expect(html).toContain("Codex still runs the call");
  });

  it("says so when every harness enforces everything", () => {
    const all = { ...COVERAGE, items: [COVERAGE.items[0]!] };
    expect(renderToStaticMarkup(<CoverageMatrix coverage={all} />)).toContain(
      "Every harness enforces every item of this profile.",
    );
  });
});

describe("CoverageLine", () => {
  it("names the harnesses that do not enforce an item, and nothing otherwise", () => {
    const line = renderToStaticMarkup(
      <CoverageLine item={COVERAGE.items[1]!} harnesses={COVERAGE.harnesses} />,
    );
    expect(line).toContain("Codex: degraded: ask-as-deny");
    expect(line).not.toContain("Claude Code");
    expect(
      renderToStaticMarkup(<CoverageLine item={COVERAGE.items[0]!} harnesses={COVERAGE.harnesses} />),
    ).toBe("");
  });
});
