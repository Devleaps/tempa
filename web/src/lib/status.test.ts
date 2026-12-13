import { describe, expect, it } from "vitest";
import type { PublicIncident } from "./api-types";
import { checkedComponents, componentTone, HEADLINES, splitIncidents, unreachable } from "./status";

function incident(id: string, status: PublicIncident["status"]): PublicIncident {
  return {
    id,
    title: id,
    severity: "sev2",
    status,
    components: ["api"],
    started_at: "2026-11-02T10:00:00Z",
    resolved_at: status === "resolved" ? "2026-11-02T11:00:00Z" : null,
    updates: [],
  };
}

describe("status page (TEMPA-131)", () => {
  it("says the API is out when tempa-api cannot be reached, and vouches for nothing else", () => {
    const status = unreachable(new Date("2026-11-02T10:00:00Z"));
    expect(status.status).toBe("outage");
    expect(status.components.map((c) => [c.id, c.status])).toEqual([
      ["api", "outage"],
      ["web", "operational"],
    ]);
    expect(HEADLINES[status.status]).toBe("Tempa has an outage");
  });

  it("maps statuses to tones", () => {
    expect(componentTone("operational")).toBe("ok");
    expect(componentTone("degraded")).toBe("warn");
    expect(componentTone("outage")).toBe("err");
  });

  it("puts open incidents apart from resolved ones, keeping the order", () => {
    const split = splitIncidents([
      incident("a", "monitoring"),
      incident("b", "resolved"),
      incident("c", "investigating"),
    ]);
    expect(split.open.map((i) => i.id)).toEqual(["a", "c"]);
    expect(split.resolved.map((i) => i.id)).toEqual(["b"]);
  });

  it("needs at least one component on an incident", () => {
    const catalogue = { api: "API", web: "Console", mcp: "MCP" };
    expect(checkedComponents(catalogue, { mcp: true, api: true })).toEqual({
      components: ["api", "mcp"],
      problem: null,
    });
    expect(checkedComponents(catalogue, {}).problem).toMatch(/at least one/);
  });
});
