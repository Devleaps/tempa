import { describe, expect, it } from "vitest";
import type { Role, RoleBinding } from "./api-types";
import {
  bundleSource,
  decisionsNode,
  failModeSummary,
  failsOpen,
  focusNode,
  guardrailsAccess,
  guardrailsTabs,
  hookFailure,
  type GuardrailHarness,
  type GuardrailNode,
} from "./guardrails";

function bind(role: Role, path: string): RoleBinding {
  return { role, path, node: path.split(".").pop()! };
}

const owner = [bind("platform_owner", "devleaps")];
const nodeAdmin = [bind("node_admin", "devleaps.opco-nl")];
const lead = [bind("team_lead", "devleaps.opco-nl.team-platform")];
const standards = [bind("standards_owner", "devleaps")];
const auditor = [bind("auditor", "devleaps")];
const dev = [bind("developer", "devleaps.opco-nl.team-data")];

const PLATFORM = "devleaps.opco-nl.dept-delivery.team-platform";

function node(fail: GuardrailNode["fail_mode"], path = PLATFORM): GuardrailNode {
  return {
    node: path.split(".").pop()!,
    name: "Platform",
    kind: "team",
    path,
    via: "live",
    version: "abc",
    policies: [],
    default_decision: "ask",
    fail_mode: fail,
    exceptions: 0,
  };
}

function harness(id: string, fail_mode: GuardrailHarness["fail_mode"]): GuardrailHarness {
  const cell = {
    level: "enforced" as const,
    capability: "deny",
    rule: null,
    how: "hook",
    rule_summary: null,
  };
  return {
    id,
    name: id,
    support: "supported",
    fail_mode,
    capabilities: { deny: cell, ask: cell, lock_down: cell },
  };
}

describe("who gets which part of the Guardrails page", () => {
  it("gives a platform owner everything, editing included", () => {
    expect(guardrailsAccess(owner)).toEqual({
      read: true,
      decisions: true,
      exceptions: true,
      edit: true,
      killSwitch: true,
    });
  });

  it("gives a node admin decisions, exceptions and kill switches, but no draft", () => {
    expect(guardrailsAccess(nodeAdmin)).toEqual({
      read: true,
      decisions: true,
      exceptions: true,
      edit: false,
      killSwitch: true,
    });
  });

  it("gives a team lead decisions and exceptions, no kill switch and no draft", () => {
    expect(guardrailsAccess(lead)).toEqual({
      read: true,
      decisions: true,
      exceptions: true,
      edit: false,
      killSwitch: false,
    });
  });

  it("gives an auditor a read-only page: decisions, no exceptions, no edit, no kill switch", () => {
    expect(guardrailsAccess(auditor)).toEqual({
      read: true,
      decisions: true,
      exceptions: false,
      edit: false,
      killSwitch: false,
    });
  });

  it("lets a standards owner change policies in a draft, without the KPIs", () => {
    expect(guardrailsAccess(standards)).toMatchObject({ read: true, decisions: false, edit: true });
  });

  it("refuses a developer", () => {
    expect(guardrailsAccess(dev).read).toBe(false);
    expect(guardrailsAccess([]).read).toBe(false);
  });

  it("shows the exception requests tab to approvers only, the asks to whoever reads the decisions", () => {
    expect(guardrailsTabs(guardrailsAccess(lead)).map((t) => t.href)).toEqual([
      "/guardrails",
      "/guardrails/asks",
      "/guardrails/exceptions",
    ]);
    expect(guardrailsTabs(guardrailsAccess(auditor)).map((t) => t.href)).toEqual([
      "/guardrails",
      "/guardrails/asks",
    ]);
    expect(guardrailsTabs(guardrailsAccess(standards)).map((t) => t.href)).not.toContain("/guardrails/asks");
  });

  it("reads ?node= as one node, or none for the whole part of the tree", () => {
    expect(focusNode("team-platform")).toBe("team-platform");
    expect(focusNode(["team-data", "x"])).toBe("team-data");
    expect(focusNode(" ")).toBeUndefined();
    expect(focusNode(undefined)).toBeUndefined();
  });

  it("counts decisions on a team lead's own team, and on the tenant for the whole tree", () => {
    expect(decisionsNode(lead, "devleaps")).toBe("team-platform");
    expect(decisionsNode(owner, "devleaps")).toBe("devleaps");
    expect(decisionsNode(owner, "devleaps", "opco-nl")).toBe("opco-nl");
    expect(decisionsNode([...lead, bind("team_lead", "devleaps.opco-sr")], "devleaps")).toBe("devleaps");
  });
});

describe("wording", () => {
  it("says where a bundle comes from", () => {
    const own = { name: "python_uv", set_at: PLATFORM, mode: "locked" as const, pack: null };
    expect(bundleSource(own, PLATFORM)).toBe("set here");
    expect(bundleSource({ ...own, set_at: "devleaps" }, PLATFORM)).toBe("from devleaps");
    expect(bundleSource({ ...own, set_at: "devleaps", pack: "web-basics" }, PLATFORM)).toBe(
      "pack web-basics, from devleaps",
    );
  });

  it("sums up one fail mode with its lock, or says the nodes differ", () => {
    const closed = node({ value: "closed", set_at: "devleaps", mode: "locked" });
    expect(failModeSummary([closed])).toBe(
      "Fail mode closed, locked at devleaps. Tempa denies a tool call it cannot decide; read-only tools stay allowed.",
    );
    const ask = node({ value: "ask", set_at: "devleaps", mode: "open" });
    expect(failModeSummary([ask])).toBe(
      "Fail mode ask, set at devleaps. Tempa asks about a tool call it cannot decide.",
    );
    expect(failModeSummary([closed, ask])).toContain("differs per node");
    expect(failModeSummary([])).toBeNull();
  });

  it("names the harnesses that run a call the hook did not answer", () => {
    const harnesses = [harness("claude-code", "closed"), harness("codex", "open-on-timeout")];
    expect(failsOpen(harnesses).map((h) => h.id)).toEqual(["codex"]);
    expect(hookFailure(harnesses[0]!)).toBe("blocks the call");
    expect(hookFailure(harnesses[1]!)).toBe("runs the call on a timeout");
  });
});
