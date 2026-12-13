import { describe, expect, it } from "vitest";
import type { HarnessUseRow } from "./api-types";
import {
  deliveredCost,
  harnessCost,
  harnessFilter,
  harnessLabel,
  harnessesLabel,
  harnessVersionLabel,
  harnessTotals,
} from "./harness";

describe("a device's harness on the Fleet page", () => {
  it("shows the label and the version, not the id", () => {
    expect(harnessVersionLabel("claude-code", "2.1.3")).toBe("Claude Code 2.1.3");
    expect(harnessVersionLabel("copilot", null)).toBe("GitHub Copilot");
    expect(harnessVersionLabel(null, null)).toBe("—");
    expect(harnessVersionLabel("new-harness", "1.0")).toBe("new-harness 1.0");
  });
});

function row(overrides: Partial<HarnessUseRow> = {}): HarnessUseRow {
  return {
    team: "team-platform",
    harness: "claude-code",
    active_developers: 2,
    sessions: 4,
    prompts: 9,
    tokens: 1500,
    cost_usd: 1.25,
    ai_units: null,
    policy_denials: 1,
    decisions: { allow: 7, ask: 1, deny: 1 },
    ...overrides,
  };
}

describe("harnesses", () => {
  it("labels harnesses by their product name, and anything else as it came", () => {
    const ids = ["claude-code", "codex", "gemini-cli", "copilot", "antigravity", "unknown", "cursor"];
    expect(ids.map(harnessLabel)).toEqual([
      "Claude Code",
      "Codex",
      "Gemini CLI",
      "GitHub Copilot",
      "Antigravity",
      "Unknown",
      "cursor",
    ]);
    expect(harnessesLabel(["copilot", "claude-code"])).toBe("GitHub Copilot, Claude Code");
    expect(harnessesLabel([])).toBe("—");
  });

  it("only takes a harness the API knows from the URL", () => {
    expect(harnessFilter("copilot")).toBe("copilot");
    expect(harnessFilter("unknown")).toBe("unknown");
    expect(harnessFilter("")).toBeUndefined();
    expect(harnessFilter(undefined)).toBeUndefined();
    expect(harnessFilter("emacs")).toBeUndefined();
  });

  it("shows cost in the unit a harness reports, and never 0 for one that reports none", () => {
    expect(harnessCost({ cost_usd: 1.234, ai_units: null })).toEqual({ text: "US$1.23", reported: true });
    expect(harnessCost({ cost_usd: 0, ai_units: null })).toEqual({ text: "US$0.00", reported: true });
    expect(harnessCost({ cost_usd: null, ai_units: 7.5 })).toEqual({ text: "7.5 AIU", reported: true });
    expect(harnessCost({ cost_usd: null, ai_units: null })).toEqual({
      text: "not reported",
      reported: false,
    });
  });

  it("shows a delivered item's cost only when one of its harnesses reports cost", () => {
    expect(deliveredCost({ cost_usd: 1.5, harnesses: ["claude-code", "copilot"] })).toEqual({
      text: "US$1.50",
      reported: true,
    });
    expect(deliveredCost({ cost_usd: 0, harnesses: ["codex"] })).toEqual({
      text: "not reported",
      reported: false,
    });
    // An older API without harnesses: as before.
    expect(deliveredCost({ cost_usd: 0.25, harnesses: [] }).text).toBe("US$0.25");
  });

  it("totals the teams per harness in a fixed order, keeping a gap a gap", () => {
    const totals = harnessTotals([
      row({ team: "team-data", harness: "copilot", cost_usd: null, ai_units: 2.5 }),
      row({ team: "team-platform", harness: "copilot", cost_usd: null, ai_units: null }),
      row({ team: "team-data", harness: "codex", cost_usd: null }),
      row({ team: "team-data" }),
      row({ cost_usd: 0.75, decisions: { allow: 1, ask: 0, deny: 3 } }),
      // Antigravity's telemetry is Tempa's hook only (TEMPA-182): no tokens, no cost.
      row({ team: "team-data", harness: "antigravity", tokens: null, cost_usd: null }),
    ]);
    expect(totals.map((t) => t.harness)).toEqual(["claude-code", "codex", "copilot", "antigravity"]);
    const [claude, codex, copilot, antigravity] = totals;
    expect(claude).toMatchObject({
      teams: 2,
      active_developers: 4,
      sessions: 8,
      tokens: 3000,
      cost_usd: 2,
      ai_units: null,
      decisions: { allow: 8, ask: 1, deny: 4 },
    });
    expect(codex).toMatchObject({ cost_usd: null, ai_units: null });
    // One team's turns were exported, the other's not: the total is what was reported.
    expect(copilot).toMatchObject({ cost_usd: null, ai_units: 2.5, teams: 2 });
    expect(antigravity).toMatchObject({ sessions: 4, tokens: null, cost_usd: null, ai_units: null });
  });
});
