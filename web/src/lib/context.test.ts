import { describe, expect, it } from "vitest";
import type { ContextNode } from "./api-types";
import { AUTH_LABEL, nodesWith, noneReason, signInsLabel, signInsOf, toolsLabel } from "./context";

const node = (id: string, endpoints: string[], via: ContextNode["via"] = "live"): ContextNode => ({
  node: id,
  name: id,
  kind: "team",
  path: `acme.${id}`,
  repos: [],
  via,
  endpoints: endpoints.map((name) => ({ name, auth: "per-user", tools: null, from: "acme" })),
});

describe("the Context page's wording (gap audit step 8)", () => {
  it("says which tools an endpoint exposes", () => {
    expect(toolsLabel(null)).toBe("every tool");
    expect(toolsLabel([])).toBe("no tools");
    expect(toolsLabel(["search", "fetch"])).toBe("search, fetch");
  });

  it("names every way the proxy signs in", () => {
    expect(Object.keys(AUTH_LABEL).sort()).toEqual(["none", "per-user", "tempa-device"]);
  });

  it("finds the nodes in view that get an endpoint", () => {
    const nodes = [node("data", ["atlas"]), node("web", []), node("ops", ["atlas", "jira"])];
    expect(nodesWith("atlas", nodes).map((n) => n.node)).toEqual(["data", "ops"]);
    expect(nodesWith("nothing", nodes)).toEqual([]);
  });

  it("says why a node has no endpoint: a minimal kill switch, or none set", () => {
    expect(noneReason(node("data", [], "minimal"))).toMatch(/kill switch/);
    expect(noneReason(node("data", []))).toBe("No MCP endpoint reaches this node.");
  });

  it("counts sign-ins only for endpoints people sign in to, and only when the API gave counts", () => {
    const counts = { endpoints: { atlas: { connected: 3, needs_reconnect: 1 } } };
    expect(signInsOf(counts, { name: "atlas", auth: "per-user" })).toEqual({
      connected: 3,
      needs_reconnect: 1,
    });
    // An endpoint nobody signed in to yet is zero, not missing.
    expect(signInsOf(counts, { name: "jira", auth: "per-user" })).toEqual({
      connected: 0,
      needs_reconnect: 0,
    });
    expect(signInsOf(counts, { name: "atlas", auth: "tempa-device" })).toBeNull();
    expect(signInsOf(null, { name: "atlas", auth: "per-user" })).toBeNull();
  });

  it("words the counts without naming anyone", () => {
    expect(signInsLabel({ connected: 1, needs_reconnect: 0 })).toBe("1 person signed in");
    expect(signInsLabel({ connected: 3, needs_reconnect: 1 })).toBe(
      "3 people signed in, 1 needs to reconnect",
    );
    expect(signInsLabel({ connected: 0, needs_reconnect: 2 })).toBe(
      "0 people signed in, 2 need to reconnect",
    );
  });
});
