import { describe, expect, it } from "vitest";
import type { EffectiveCoverage, ItemCoverage } from "./api-types";
import {
  coverageGaps,
  coverageLabel,
  coverageTitle,
  failModeLabel,
  failModeNote,
  itemCoverage,
  itemGaps,
  usedRules,
} from "./coverage";

const enforced = (capability: string): ItemCoverage => ({
  level: "enforced",
  capability,
  rule: null,
  how: "native",
});

const coverage: EffectiveCoverage = {
  harnesses: [
    { id: "claude-code", name: "Claude Code", support: "supported", epic: "TEMPA-E1", fail_mode: "closed" },
    { id: "codex", name: "Codex", support: "planned", epic: "TEMPA-E14", fail_mode: "open" },
    {
      id: "copilot",
      name: "GitHub Copilot",
      support: "supported",
      epic: "TEMPA-E16",
      fail_mode: "open-on-timeout",
    },
  ],
  rules: { "ask-as-deny": "An ask becomes a deny." },
  items: [
    {
      section: "skills",
      name: "tdd",
      capabilities: ["skills"],
      harnesses: {
        "claude-code": enforced("skills"),
        codex: enforced("skills"),
        copilot: enforced("skills"),
      },
    },
    {
      section: "policies",
      name: "universal",
      capabilities: ["deny", "ask"],
      harnesses: {
        "claude-code": enforced("ask"),
        codex: { level: "degraded", capability: "ask", rule: "ask-as-deny", how: "hooks have no ask" },
        copilot: { level: "advisory", capability: "ask", rule: null, how: "not possible" },
      },
    },
  ],
  summary: {},
};

describe("coverage per harness", () => {
  it("finds an item's coverage by section and name", () => {
    expect(itemCoverage(coverage, "policies", "universal")?.capabilities).toEqual(["deny", "ask"]);
    expect(itemCoverage(coverage, "skills", "universal")).toBeUndefined();
    expect(itemCoverage(undefined, "skills", "tdd")).toBeUndefined();
  });

  it("keeps only the items some harness does not enforce", () => {
    expect(coverageGaps(coverage).map((i) => i.name)).toEqual(["universal"]);
  });

  it("lists the harnesses an item falls short on, in column order", () => {
    const universal = coverage.items[1]!;
    expect(itemGaps(universal, coverage.harnesses).map((g) => g.harness.id)).toEqual(["codex", "copilot"]);
    expect(itemGaps(coverage.items[0]!, coverage.harnesses)).toEqual([]);
  });

  it("labels a cell with its rule and explains it on hover", () => {
    const cell = coverage.items[1]!.harnesses.codex!;
    expect(coverageLabel(cell)).toBe("degraded: ask-as-deny");
    expect(coverageLabel(enforced("skills"))).toBe("enforced");
    expect(coverageTitle(cell, coverage.rules)).toBe("ask: hooks have no ask. An ask becomes a deny.");
  });

  it("names the degrade rules in use and the fail mode", () => {
    expect(usedRules(coverage)).toEqual([{ id: "ask-as-deny", summary: "An ask becomes a deny." }]);
    expect(failModeLabel(coverage.harnesses[2]!)).toBe("hooks fail open on a timeout");
  });

  it("says what the profile's fail mode does and names the harnesses where closed does not hold (TEMPA-294)", () => {
    const closed = {
      ...coverage,
      fail_mode: { setting: "closed" as const, fails_open: ["codex", "copilot"] },
    };
    expect(failModeNote(closed)).toBe(
      "Fail mode closed: Tempa denies a tool call it cannot decide; read-only tools stay allowed. " +
        "When the hook process itself does not answer, Codex and GitHub Copilot (on a timeout) still run the call.",
    );
    const ask = { ...coverage, fail_mode: { setting: "ask" as const, fails_open: ["codex", "copilot"] } };
    expect(failModeNote(ask)).toBe(
      "Fail mode ask: Tempa asks about a tool call it cannot decide (a harness without ask denies it). " +
        "Set fail_mode to closed to deny it.",
    );
    expect(failModeNote(coverage)).toBeNull();
  });
});
