import { describe, expect, it } from "vitest";
import type { TenantSettings } from "./api-types";
import {
  approvalsEffect,
  approvalsForm,
  approvalsFromForm,
  canChange,
  mcpUrlRows,
  mcpUrlsEffect,
  mcpUrlsFromRows,
  pullRequestsEffect,
  pullRequestsForm,
  pullRequestsFromForm,
  sourceNote,
} from "./publishing-settings";

describe("publish approvals (TEMPA-272)", () => {
  it("round-trips a policy through the form", () => {
    const policy = { required: 1, by_kind: { tenant: 2, team: 0 } };
    const form = approvalsForm(policy);
    expect(form.on).toBe(true);
    expect(form.byKind).toEqual({ tenant: "2", opco: "", dept: "", team: "0", project: "" });
    expect(approvalsFromForm(form)).toEqual({ value: policy });
  });

  it("off is null: no approvals", () => {
    const form = approvalsForm(null);
    expect(form).toMatchObject({ on: false, required: "1" });
    expect(approvalsFromForm(form)).toEqual({ value: null });
    expect(approvalsFromForm({ ...form, on: true })).toEqual({ value: { required: 1, by_kind: {} } });
  });

  it.each(["6", "-1", "1.5", "two", ""])("refuses %j approvals and says what is allowed", (required) => {
    const result = approvalsFromForm({ ...approvalsForm(null), on: true, required });
    expect(result).toEqual({ error: "Approvals per draft: a whole number from 0 to 5." });
  });

  it("names the kind of node a bad count is for", () => {
    const form = approvalsForm({ required: 1, by_kind: {} });
    const result = approvalsFromForm({ ...form, byKind: { ...form.byKind, team: "9" } });
    expect(result).toEqual({ error: "A team: a whole number from 0 to 5." });
  });

  it("says what the change does", () => {
    expect(approvalsEffect(null)).toContain("published without approvals");
    const text = approvalsEffect({ required: 1, by_kind: { tenant: 2 } });
    expect(text).toContain("A draft needs 1 approval before it is published.");
    expect(text).toContain("the whole organisation: 2 approvals");
    expect(text).toContain("nobody approves a draft they changed");
  });
});

describe("pull requests from Tempa", () => {
  it("defaults to off with the tempa/ prefix", () => {
    expect(pullRequestsForm(undefined)).toEqual({ enabled: false, prefix: "tempa/" });
  });

  it.each(["tempa", "/tempa/", "tempa/x/", ""])("refuses the prefix %j", (prefix) => {
    const result = pullRequestsFromForm({ enabled: true, prefix });
    expect("error" in result && result.error).toContain("ending in a slash");
  });

  it("accepts a prefix like the API does, and says what turning it on needs", () => {
    expect(pullRequestsFromForm({ enabled: true, prefix: " bot.tempa/ " })).toEqual({
      value: { enabled: true, branch_prefix: "bot.tempa/" },
    });
    const on = pullRequestsEffect({ enabled: true, branch_prefix: "tempa/" });
    expect(on).toContain("tempa/draft-…");
    expect(on).toContain("write access");
    expect(pullRequestsEffect({ enabled: false, branch_prefix: "tempa/" })).toContain("by hand");
  });
});

describe("MCP endpoint urls", () => {
  it("lists the overrides sorted and turns rows back into them, ignoring empty rows", () => {
    const rows = mcpUrlRows({ zeta: "https://z.example.com/mcp", alpha: "https://a.example.com/mcp" });
    expect(rows.map((r) => r.name)).toEqual(["alpha", "zeta"]);
    expect(mcpUrlsFromRows([...rows, { name: "", url: " " }])).toEqual({
      value: { alpha: "https://a.example.com/mcp", zeta: "https://z.example.com/mcp" },
    });
  });

  it("no rows clears the overrides", () => {
    expect(mcpUrlsFromRows([])).toEqual({ value: null });
    expect(mcpUrlsEffect(null)).toContain("uses the url the config gives it again");
  });

  it.each([
    [{ name: "Second Brain", url: "https://a.example.com" }, "lower-case letters"],
    [{ name: "brain", url: "http://a.example.com" }, "must start with https://"],
    [{ name: "brain", url: "" }, "must start with https://"],
  ])("refuses %j", (row, message) => {
    const result = mcpUrlsFromRows([row]);
    expect("error" in result && result.error).toContain(message);
  });

  it("refuses an endpoint twice, and warns that a stored credential is for the old address", () => {
    const row = { name: "brain", url: "https://a.example.com" };
    expect(mcpUrlsFromRows([row, row])).toEqual({ error: "brain is in the list twice." });
    expect(mcpUrlsEffect({ brain: row.url })).toContain("store it again for the new one");
  });
});

describe("who changes a setting", () => {
  const settings = { editable: ["publish_approvals"] } as Pick<TenantSettings, "editable">;

  it("follows the API's editable keys", () => {
    expect(canChange(settings as TenantSettings, "publish_approvals")).toBe(true);
    expect(canChange(settings as TenantSettings, "mcp_urls")).toBe(false);
  });

  it("says where a value comes from, and that only the operator changes a read-only one", () => {
    expect(sourceNote("tenant", true)).toBe("Set for this organisation.");
    expect(sourceNote("environment", true)).toContain("Set by the installation's operator");
    expect(sourceNote("environment", true)).toContain("A value saved here replaces it");
    expect(sourceNote("default", true)).toBe("Not set: the default applies.");
    expect(sourceNote("environment", false)).toContain("Only the operator changes this.");
  });
});
