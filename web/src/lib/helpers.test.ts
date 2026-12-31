import { describe, expect, it } from "vitest";
import type { AccountKindRow, ActiveUseRow, EnrolmentRow, PolicyDecisionRow, TreeNode } from "./api-types";
import { auditHref, auditQuery, hasFilters, parseAuditFilters } from "./audit";
import { dayRange, formatPercent, plural, relativeTime } from "./format";
import { commitUrl, fileUrl, nodeSearchUrl, nodeUrl, overlayCommitUrl } from "./github";
import {
  accountKindTotals,
  activeUseByWeek,
  decisionSlot,
  decisionsByPolicy,
  decisionsPresent,
  enrolmentTotals,
} from "./kpi";
import { buildTree, countTree, filterTree } from "./tree";

const repo = { url: "https://github.com/Devleaps/tempa-config-example", branch: "main" };

describe("config repo links", () => {
  it("links files as blobs and folders as trees", () => {
    expect(fileUrl(repo, "nodes/opco-nl/node.yaml")).toBe(
      "https://github.com/Devleaps/tempa-config-example/blob/main/nodes/opco-nl/node.yaml",
    );
    expect(fileUrl(repo, "policies/python_uv")).toBe(
      "https://github.com/Devleaps/tempa-config-example/tree/main/policies/python_uv",
    );
    expect(fileUrl({ ...repo, branch: "release/1" }, "/tenant.yaml")).toBe(
      "https://github.com/Devleaps/tempa-config-example/blob/release%2F1/tenant.yaml",
    );
  });

  it("uses the node's source, the tenant file, or a search", () => {
    expect(nodeUrl(repo, { id: "team-a", source: "nodes/x/team-a/node.yaml" })).toMatch(
      /blob\/main\/nodes\/x\/team-a\/node\.yaml$/,
    );
    expect(nodeUrl(repo, { id: "devleaps", kind: "tenant" })).toMatch(/blob\/main\/tenant\.yaml$/);
    expect(nodeUrl(repo, { id: "team-a", kind: "team", source: null })).toBe(nodeSearchUrl(repo, "team-a"));
    expect(decodeURIComponent(nodeSearchUrl(repo, "team-a"))).toContain(
      'repo:Devleaps/tempa-config-example path:nodes "id: team-a"',
    );
    expect(commitUrl(repo, "abc")).toBe("https://github.com/Devleaps/tempa-config-example/commit/abc");
  });

  it("links overlay nodes and commits to the overlay repo", () => {
    const source = "https://github.com/Devleaps/tempa-config-example-demo/blob/main/nodes/demo/node.yaml";
    expect(nodeUrl(repo, { id: "demo", kind: "opco", source })).toBe(source);
    expect(overlayCommitUrl("Devleaps/tempa-config-example-demo", "0f0f0f0f0f0f")).toBe(
      "https://github.com/Devleaps/tempa-config-example-demo/commit/0f0f0f0f0f0f",
    );
  });
});

const node = (
  id: string,
  parent: string | null,
  path: string,
  kind: TreeNode["kind"],
  repos: string[] = [],
): TreeNode => ({
  id,
  parent,
  path,
  kind,
  name: id,
  repos,
});

describe("tree", () => {
  const nodes = [
    node("devleaps", null, "devleaps", "tenant"),
    node("opco-sr", "devleaps", "devleaps.opco-sr", "opco"),
    node("opco-nl", "devleaps", "devleaps.opco-nl", "opco"),
    node("team-data", "opco-nl", "devleaps.opco-nl.team-data", "team"),
    node("dept-delivery", "opco-nl", "devleaps.opco-nl.dept-delivery", "dept"),
    node("team-platform", "dept-delivery", "devleaps.opco-nl.dept-delivery.team-platform", "team", [
      "github.com/devleaps/shop",
    ]),
  ];

  it("nests by parent, sorted by kind then name", () => {
    const [root] = buildTree(nodes);
    expect(root!.node.id).toBe("devleaps");
    expect(root!.children.map((c) => c.node.id)).toEqual(["opco-nl", "opco-sr"]);
    expect(root!.children[0]!.children.map((c) => c.node.id)).toEqual(["dept-delivery", "team-data"]);
    expect(countTree(buildTree(nodes))).toEqual({ nodes: 6, repos: 1 });
  });

  it("starts at the viewer's scopes when the parent is not visible", () => {
    const roots = buildTree(nodes.slice(3));
    expect(roots.map((r) => r.node.id)).toEqual(["dept-delivery", "team-data"]);
  });

  it("filters by node or repo and keeps the ancestors", () => {
    const shown = filterTree(buildTree(nodes), "shop");
    expect(shown[0]!.node.id).toBe("devleaps");
    expect(shown[0]!.children.map((c) => c.node.id)).toEqual(["opco-nl"]);
    expect(filterTree(buildTree(nodes), "nothing")).toEqual([]);
    expect(filterTree(buildTree(nodes), " ")).toHaveLength(1);
  });
});

describe("KPI shaping", () => {
  it("totals enrolment across teams", () => {
    const rows: EnrolmentRow[] = [
      { team: "a", developers: 3, enrolled: 2, in_sync: 1, enrolment_rate: 0.67, compliance_rate: 0.5 },
      { team: "b", developers: 1, enrolled: 1, in_sync: 1, enrolment_rate: 1, compliance_rate: 1 },
    ];
    expect(enrolmentTotals(rows)).toMatchObject({
      developers: 4,
      enrolled: 3,
      in_sync: 2,
      enrolment_rate: 0.75,
    });
    expect(enrolmentTotals([]).enrolment_rate).toBeNull();
  });

  it("sums active use per week against the known developers of the teams in view", () => {
    const rows: ActiveUseRow[] = [
      { team: "a", week: "2026-10-12", active_developers: 2, developers: 3, active_rate: 0.67, sessions: 9 },
      { team: "b", week: "2026-10-05", active_developers: 1, developers: 1, active_rate: 1, sessions: 2 },
      { team: "a", week: "2026-10-05", active_developers: 1, developers: 3, active_rate: 0.33, sessions: 3 },
    ];
    expect(activeUseByWeek(rows)).toEqual([
      { week: "2026-10-05", active_developers: 2, sessions: 5, developers: 4, active_rate: 0.5 },
      { week: "2026-10-12", active_developers: 2, sessions: 9, developers: 4, active_rate: 0.5 },
    ]);
  });

  it("pivots policy decisions per policy with a fixed colour per decision", () => {
    const rows: PolicyDecisionRow[] = [
      { team: "a", policy: "python_uv", decision: "deny", decisions: 4 },
      { team: "b", policy: "python_uv", decision: "deny", decisions: 1 },
      { team: "a", policy: "python_uv", decision: "allow", decisions: 2 },
      { team: "a", policy: "universal", decision: "ask", decisions: 1 },
      { team: "a", policy: "universal", decision: "weird", decisions: 1 },
    ];
    const byPolicy = decisionsByPolicy(rows);
    expect(byPolicy.map((p) => [p.policy, p.total])).toEqual([
      ["python_uv", 7],
      ["universal", 2],
    ]);
    expect(byPolicy[0]!.byDecision).toEqual([
      { decision: "allow", count: 2 },
      { decision: "deny", count: 5 },
    ]);
    expect(decisionsPresent(rows)).toEqual(["allow", "ask", "deny", "weird"]);
    expect([
      decisionSlot("allow"),
      decisionSlot("deny"),
      decisionSlot("defer"),
      decisionSlot("weird"),
    ]).toEqual([1, 3, 5, 6]);
  });

  it("totals devices per Claude account kind in a fixed order", () => {
    const rows: AccountKindRow[] = [
      { team: "a", account_kind: "unknown", devices: 2, attested: 1 },
      { team: "a", account_kind: "team_or_enterprise", devices: 3, attested: 0 },
      { team: "b", account_kind: "unknown", devices: 1, attested: 1 },
      { team: "b", account_kind: "unreported", devices: 4, attested: 0 },
    ];
    expect(accountKindTotals(rows)).toEqual([
      { kind: "team_or_enterprise", devices: 3, attested: 0 },
      { kind: "unknown", devices: 3, attested: 2 },
      { kind: "unreported", devices: 4, attested: 0 },
    ]);
    expect(accountKindTotals([])).toEqual([]);
  });
});

describe("audit filters", () => {
  it("parses search params and builds the API query", () => {
    const f = parseAuditFilters({
      action: "auth.login",
      actor: " a@example.com ",
      from: "2026-10-01",
      to: "2026-10-07",
      before: "120",
    });
    expect(f).toMatchObject({ actions: ["auth.login"], actor: "a@example.com", before: 120 });
    expect(auditQuery(f)).toEqual({
      action: ["auth.login"],
      actor: "a@example.com",
      target: undefined,
      node: undefined,
      from: "2026-10-01T00:00:00Z",
      to: "2026-10-08T00:00:00.000Z",
      before: 120,
      limit: 50,
    });
    expect(hasFilters(f)).toBe(true);
  });

  it("ignores a bad before and keeps filters when paging", () => {
    const f = parseAuditFilters({ node: "opco-nl", before: "-3" });
    expect(f.before).toBeNull();
    expect(hasFilters(parseAuditFilters({}))).toBe(false);
    expect(auditHref(f, 40)).toBe("/evidence/audit?node=opco-nl&before=40");
    expect(auditHref(parseAuditFilters({}))).toBe("/evidence/audit");
  });
});

describe("format", () => {
  it("turns date inputs into an inclusive range", () => {
    expect(dayRange("2026-10-01", "2026-10-31")).toEqual({
      from: "2026-10-01T00:00:00Z",
      to: "2026-11-01T00:00:00.000Z",
    });
    expect(dayRange("yesterday", "")).toEqual({});
  });

  it("formats rates and relative times", () => {
    expect(formatPercent(0.6667)).toBe("67%");
    expect(formatPercent(null)).toBe("—");
    expect(plural(1, "pull request")).toBe("1 pull request");
    expect(plural(1200, "session")).toBe("1,200 sessions");
    const now = new Date("2026-10-17T12:00:00Z");
    expect(relativeTime("2026-10-17T09:00:00Z", now)).toBe("3 hours ago");
    expect(relativeTime(null, now)).toBe("never");
    expect(relativeTime("2026-10-17T11:59:50Z", now)).toBe("just now");
  });
});
