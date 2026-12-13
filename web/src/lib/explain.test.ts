import { describe, expect, it } from "vitest";
import type { LiveExplain, ViewAsPerson } from "./api-types";
import {
  asSampleDecision,
  explainRequest,
  groupPeople,
  notDefaultTeamNote,
  type ExplainForm,
} from "./explain";

const FORM: ExplainForm = { shell: true, command: "", tool: "", type: "tool.pre", input: "{}", user: "" };

const person = (email: string, via: string | null, home: string | null): ViewAsPerson => ({
  user_id: email,
  email,
  name: null,
  via,
  default_node: home,
});

describe("explainRequest", () => {
  it("sends a command, as a person when one is chosen", () => {
    expect(explainRequest({ ...FORM, command: " git push " })).toEqual({
      body: { command: "git push", user: null },
    });
    expect(explainRequest({ ...FORM, command: "ls", user: "dev@example.com" })).toEqual({
      body: { command: "ls", user: "dev@example.com" },
    });
  });

  it("sends a tool with its input and when", () => {
    const form = { ...FORM, shell: false, tool: "Edit", type: "tool.post" as const };
    expect(explainRequest({ ...form, input: '{"file_path": "/w/a.py"}' })).toEqual({
      body: { tool: "Edit", input: { file_path: "/w/a.py" }, type: "tool.post", user: null },
    });
  });

  it("says what is missing or wrong", () => {
    expect(explainRequest(FORM)).toHaveProperty("problem");
    expect(explainRequest({ ...FORM, shell: false })).toHaveProperty("problem");
    for (const input of ["[1]", "nope", "3"]) {
      expect(explainRequest({ ...FORM, shell: false, tool: "Edit", input })).toHaveProperty("problem");
    }
  });
});

describe("asSampleDecision", () => {
  it("keeps the decision and the trace for the trace view", () => {
    const result: LiveExplain = {
      node: "team-a",
      user: null,
      version: "abc",
      bundles: [{ name: "universal", why: { node: "devleaps", mode: "locked", version: "abc" } }],
      default_decision: "ask",
      decision: { decision: "deny", reason: "no", policy_ids: ["universal"], bundle_version: "abc" },
      trace: { kind: "shell", path: "shell_rules", bundles: [], segments: null },
    };
    expect(asSampleDecision(result)).toMatchObject({
      decision: "deny",
      node: "team-a",
      bundles: ["universal"],
      added: null,
      trace: { path: "shell_rules" },
    });
  });
});

describe("view as", () => {
  it("notes when the node is not the person's default team", () => {
    expect(notDefaultTeamNote(person("a@example.com", "team-a", "team-a"), "team-a")).toBeNull();
    expect(notDefaultTeamNote(undefined, "team-a")).toBeNull();
    expect(notDefaultTeamNote(person("b@example.com", "opco", "team-b"), "team-a")).toMatch(
      /not b@example\.com's default team \(team-b\)/,
    );
    expect(notDefaultTeamNote(person("c@example.com", "opco", null), "team-a")).toMatch(/no default team/);
  });

  it("groups people by the level of their role, this node first and the nearest level next", () => {
    const groups = groupPeople(
      [
        person("owner@example.com", "devleaps", null),
        person("dev@example.com", null, "team-a"),
        person("admin@example.com", "opco", "opco"),
        person("lead@example.com", "team-a", "team-a"),
      ],
      ["devleaps", "opco", "team-a"],
    );
    expect(groups.map((g) => [g.label, g.people.map((p) => p.email)])).toEqual([
      ["On this node", ["dev@example.com", "lead@example.com"]],
      ["Inherited from opco", ["admin@example.com"]],
      ["Inherited from devleaps", ["owner@example.com"]],
    ]);
  });
});
