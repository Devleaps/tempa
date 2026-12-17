import { describe, expect, it } from "vitest";
import {
  AUDIT_ACTION_GROUPS,
  AUDIT_ACTIONS,
  AUDIT_EXPORT_ROWS,
  actionLabel,
  auditEntriesHref,
  auditEntriesQuery,
  auditExportHref,
  auditExportQuery,
  auditHref,
  auditQuery,
  chainStatus,
  detailFields,
  parseAuditFilters,
  showValue,
} from "./audit";

describe("audit export download (TEMPA-133)", () => {
  it("links the filters, never the node, to the download route", () => {
    const filters = parseAuditFilters({ action: "auth.login", node: "team-data", from: "2026-11-01" });
    expect(auditExportHref(filters, "csv")).toBe(
      "/api/audit/export?format=csv&action=auth.login&from=2026-11-01",
    );
  });

  it("asks tempa-api for one file of a known format, the days as a UTC range", () => {
    const query = auditExportQuery(
      new URLSearchParams({ format: "xml", actor: "a@example.com", from: "2026-11-01", to: "2026-11-02" }),
    );
    expect(query).toEqual({
      format: "jsonl",
      action: undefined,
      actor: "a@example.com",
      target: undefined,
      from: "2026-11-01T00:00:00Z",
      to: "2026-11-03T00:00:00.000Z",
      limit: String(AUDIT_EXPORT_ROWS),
    });
    expect(auditExportQuery(new URLSearchParams({ format: "csv" })).format).toBe("csv");
  });
});

describe("actions grouped by area (TEMPA-275)", () => {
  it("has the six areas, every action once, each with a readable name", () => {
    expect(AUDIT_ACTION_GROUPS.map((g) => g.id)).toEqual([
      "config",
      "people",
      "devices",
      "tenant",
      "partner",
      "operator",
    ]);
    const codes = AUDIT_ACTIONS.map((a) => a.action);
    expect(new Set(codes).size).toBe(codes.length);
    for (const a of AUDIT_ACTIONS) expect(a.label).not.toBe(a.action);
    expect(actionLabel("device.revoke")).toBe("Device revoked");
    expect(actionLabel("something.new")).toBe("something.new");
  });

  it("filters on two actions from different groups and keeps both in links and queries", () => {
    const f = parseAuditFilters({ action: ["device.revoke", "config.rollback", "device.revoke", " "] });
    expect(f.actions).toEqual(["device.revoke", "config.rollback"]);
    expect(auditQuery(f).action).toEqual(["device.revoke", "config.rollback"]);
    expect(auditHref(f, 9)).toBe("/evidence/audit?action=device.revoke&action=config.rollback&before=9");
    const search = new URLSearchParams("format=jsonl&action=device.revoke&action=config.rollback");
    expect(auditExportQuery(search).action).toEqual(["device.revoke", "config.rollback"]);
  });
});

describe("the entries' download (TEMPA-275)", () => {
  it("links every filter, the node included, never the page", () => {
    const f = parseAuditFilters({
      action: ["auth.login", "member.grant"],
      node: "team-data",
      to: "2026-11-02",
      before: "40",
    });
    expect(auditEntriesHref(f, "json")).toBe(
      "/api/audit/entries?format=json&action=auth.login&action=member.grant&node=team-data&to=2026-11-02",
    );
  });

  it("asks tempa-api for all matching entries in a known format", () => {
    const query = auditEntriesQuery(
      new URLSearchParams("format=xml&action=auth.login&action=member.grant&node=opco-nl&from=2026-11-01"),
    );
    expect(query).toEqual({
      format: "csv",
      action: ["auth.login", "member.grant"],
      actor: undefined,
      target: undefined,
      node: "opco-nl",
      from: "2026-11-01T00:00:00Z",
      to: undefined,
    });
    expect(auditEntriesQuery(new URLSearchParams("format=json")).format).toBe("json");
  });
});

describe("details as labelled fields (TEMPA-275)", () => {
  it("labels an action's own keys first, in its order, and leaves the node to its column", () => {
    const fields = detailFields("audit.export", {
      after: 0,
      node: "devleaps.opco-nl",
      rows: 3,
      kind: "entries",
      filters: ["action", "node"],
      signed_in_to: "acme",
    });
    expect(fields.map((f) => [f.label, f.value])).toEqual([
      ["Export of", "entries"],
      ["Filters used", "action, node"],
      ["Entries", "3"],
      ["After entry", "0"],
      ["Signed in to", "acme"],
    ]);
  });

  it("shows changes, lists, yes and no, and nothing as text", () => {
    expect(showValue({ from: "starter", to: "team" })).toBe("starter → team");
    expect(showValue([])).toBe("none");
    expect(showValue(null)).toBe("none");
    expect(showValue(true)).toBe("yes");
    expect(showValue([{ a: 1 }])).toBe('[{"a":1}]');
    expect(detailFields("member.grant", { role: "auditor", by_signup: false })).toEqual([
      { key: "role", label: "Role", value: "auditor" },
      { key: "by_signup", label: "Through signup", value: "no" },
    ]);
  });
});

describe("the chain check of the entries shown (TEMPA-275)", () => {
  const base = { first: 3, last: 9, checked: 7, broken_at: null, outside_scope: false, reason: null };

  it("says verified, or where it broke", () => {
    expect(chainStatus({ ...base, ok: true })).toEqual({
      ok: true,
      text: "Chain verified from #3 to #9 (7 entries)",
    });
    const reason = "row content does not match its hash";
    expect(chainStatus({ ...base, ok: false, broken_at: 5, reason }).text).toBe(
      "Chain broken at #5: row content does not match its hash",
    );
    expect(chainStatus({ ...base, ok: false, outside_scope: true, reason }).text).toBe(
      "Chain broken at an entry outside your part of the tree: row content does not match its hash",
    );
  });
});
