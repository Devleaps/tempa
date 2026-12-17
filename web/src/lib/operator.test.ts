import { describe, expect, it } from "vitest";
import {
  adminConsentUrl,
  canDelete,
  deleteConfirmed,
  exportPath,
  formatAge,
  initialSetupNote,
  limitsFromFields,
  parseDirectories,
  refusedTotal,
  statusTone,
  syncLabel,
  tenantIdProblem,
  usageDay,
} from "./operator";

const DIR_A = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
const DIR_B = "11111111-2222-3333-4444-555555555555";

describe("tenant ids", () => {
  it("accepts slugs and refuses the rest like tempa-api", () => {
    expect(tenantIdProblem("acme")).toBeNull();
    expect(tenantIdProblem("acme-2")).toBeNull();
    expect(tenantIdProblem("Acme")).toMatch(/Lower-case/);
    expect(tenantIdProblem("-acme")).toMatch(/Lower-case/);
    expect(tenantIdProblem("a".repeat(64))).toMatch(/63/);
    expect(tenantIdProblem("operator")).toMatch(/reserved/);
  });
});

describe("parseDirectories", () => {
  it("splits, lower-cases, de-duplicates and names what is not a directory id", () => {
    expect(parseDirectories(`${DIR_B.toUpperCase()}\n${DIR_A}, ${DIR_B}  nope`)).toEqual({
      ids: [DIR_B, DIR_A].sort(),
      invalid: ["nope"],
    });
    expect(parseDirectories("  ")).toEqual({ ids: [], invalid: [] });
  });
});

describe("adminConsentUrl", () => {
  const app = { clientId: "cid-1", redirectUri: "https://tempa.devleaps.nl/api/auth/callback" };

  it("builds the directory's admin consent link for the app registration", () => {
    const url = new URL(adminConsentUrl(` ${DIR_A.toUpperCase()} `, app)!);
    expect(url.origin + url.pathname).toBe(`https://login.microsoftonline.com/${DIR_A}/adminconsent`);
    expect(url.searchParams.get("client_id")).toBe("cid-1");
    expect(url.searchParams.get("redirect_uri")).toBe(app.redirectUri);
  });

  it("builds nothing for what is not a directory id, or without a client id", () => {
    expect(adminConsentUrl("common", app)).toBeNull();
    expect(adminConsentUrl("contoso.example/x", app)).toBeNull();
    expect(adminConsentUrl(DIR_A, { ...app, clientId: "" })).toBeNull();
  });
});

describe("limitsFromFields", () => {
  it("keeps whole numbers, skips empty fields and names the rest", () => {
    expect(
      limitsFromFields({ decide_per_minute: " 60000 ", ingest_per_minute: "0", mcp_per_minute: "" }),
    ).toEqual({ limits: { decide_per_minute: 60000, ingest_per_minute: 0 }, invalid: [] });
    expect(limitsFromFields({ decide_per_minute: "-1", profile_per_minute: "1.5" }).invalid).toEqual([
      "decide_per_minute",
      "profile_per_minute",
    ]);
  });

  it("clears the override when no field sets one", () => {
    expect(limitsFromFields({ decide_per_minute: "" })).toEqual({ limits: null, invalid: [] });
  });
});

describe("lifecycle rules", () => {
  it("deletes only suspended tenants other than the home tenant, after typing the id", () => {
    expect(canDelete({ status: "active", home: false })).toBe(false);
    expect(canDelete({ status: "suspended", home: false })).toBe(true);
    expect(canDelete({ status: "deleting", home: false })).toBe(true);
    expect(canDelete({ status: "suspended", home: true })).toBe(false);
    expect(deleteConfirmed(" acme ", "acme")).toBe(true);
    expect(deleteConfirmed("Acme", "acme")).toBe(false);
    expect(deleteConfirmed("", "acme")).toBe(false);
  });

  it("shows status, age and the export route", () => {
    expect(statusTone("active")).toBe("ok");
    expect(statusTone("suspended")).toBe("warn");
    expect(statusTone("deleting")).toBe("err");
    expect(formatAge(null)).toBe("—");
    expect(formatAge(30)).toBe("1 min");
    expect(formatAge(7200)).toBe("2 h");
    expect(formatAge(3 * 86400)).toBe("3 d");
    expect(exportPath("acme")).toBe("/api/operator/tenants/acme/export");
  });
});

describe("replica counters and the sync loop", () => {
  it("adds up refusals and describes a run", () => {
    expect(
      refusedTotal({
        replica: "api-1",
        since: "",
        refusals: [
          { limit: "decide", refused: 2 },
          { limit: "mcp", refused: 3 },
        ],
      }),
    ).toBe(5);
    expect(syncLabel(null)).toBe("Not run on this replica");
    expect(
      syncLabel({
        tenant: "acme",
        at: "",
        trigger: "catch_up",
        outcome: "ingested",
        version: "0123456789abcdef",
        status: "live",
        error: null,
      }),
    ).toBe("Ingested 0123456 (live)");
  });
});

describe("a new tenant's initial setup (TEMPA-120)", () => {
  const base = { draft: null, packs: [], skipped: [], published: null, publish_refused: null };

  it("names the default packs that went live", () => {
    const setup = {
      ...base,
      draft: { id: "d1", title: "Initial setup: tempa-baseline 1.1.0" },
      packs: [{ pack: "tempa-baseline", version: "1.1.0", node: "globex" }],
      published: { version: "draft:d1" },
    };
    expect(initialSetupNote(setup)).toBe("It starts with tempa-baseline 1.1.0.");
  });

  it("says when the setup stayed a draft and which packs were left out", () => {
    const setup = {
      ...base,
      packs: [{ pack: "tempa-baseline", version: "1.1.0", node: "globex" }],
      skipped: [{ pack: "web", reason: "no version latest the tenant may see" }],
      publish_refused: "does not validate",
    };
    expect(initialSetupNote(setup)).toBe(
      "Its initial setup with tempa-baseline 1.1.0 is a draft: does not validate. Left out: web (no version latest the tenant may see).",
    );
    expect(initialSetupNote(null)).toBe("");
  });
});

describe("a day from the address bar", () => {
  it("takes only whole days", () => {
    expect(usageDay("2026-11-01")).toBe("2026-11-01");
    expect(usageDay("2026-11-1")).toBeUndefined();
    expect(usageDay("2026-13-45")).toBeUndefined();
    expect(usageDay(undefined)).toBeUndefined();
  });
});
