import { describe, expect, it } from "vitest";
import type { Overview, RoleBinding } from "./api-types";
import { AUDIT_ACTION_GROUPS, parseAuditFilters } from "./audit";
import { formatDateTime } from "./format";
import { NAV_ITEMS, navFor } from "./nav";
import {
  BLURBS,
  auditAreas,
  defaultTeamNote,
  fleetFilter,
  licenceTile,
  overviewTiles,
  seesTiles,
} from "./overview";

const binding = (role: RoleBinding["role"], path = "t"): RoleBinding => ({
  role,
  node: path.split(".").at(-1)!,
  path,
});

const team: NonNullable<Overview["team"]> = {
  scopes: ["t.a"],
  teams: 1,
  enrolment: { developers: 4, enrolled: 3, rate: 0.75 },
  telemetry: {
    active: { from: "2026-11-02", to: "2026-11-07", active_developers: 2, developers: 4, rate: 0.5 },
    denials: {
      from: "2026-11-01",
      to: "2026-11-07",
      decisions: 10,
      deny: 3,
      deny_rate: 0.3,
      previous: { from: "2026-10-25", to: "2026-10-31", decisions: 8, deny: 1, deny_rate: 0.125 },
    },
  },
};
const devices = { stale: 2, behind: 1, can_revoke: false };
const audit: NonNullable<Overview["audit"]> = {
  from: "2026-11-01",
  to: "2026-11-07",
  total: 6,
  actions: { "config.publish": 2, "config.rollback": 1, "device.revoke": 2, "brand.new_action": 1 },
  chain: {
    ok: true,
    first: 10,
    last: 20,
    checked: 11,
    broken_at: null,
    outside_scope: false,
    reason: null,
  },
};
const none: Overview = { today: "2026-11-07", team: null, devices: null, join_requests: null, audit: null };

const ids = (o: Overview) => overviewTiles(o).flatMap((g) => g.tiles.map((t) => t.id));
const tile = (o: Overview, id: string) =>
  overviewTiles(o)
    .flatMap((g) => g.tiles)
    .find((t) => t.id === id)!;

describe("tiles per role", () => {
  it("gives a team lead the team and device tiles only", () => {
    expect(ids({ ...none, team, devices })).toEqual(["enrolled", "active", "denials", "stale", "behind"]);
  });

  it("gives a node admin the join requests and devices to revoke", () => {
    const o = { ...none, team, devices: { ...devices, can_revoke: true }, join_requests: { pending: 2 } };
    expect(ids(o)).toEqual(["enrolled", "active", "denials", "stale", "behind", "join-requests"]);
    expect(tile(o, "stale").title).toBe("Stale devices to revoke");
  });

  it("gives an auditor the audit log only", () => {
    expect(ids({ ...none, audit })).toEqual(["audit-entries", "audit-chain"]);
  });

  it("shows no tiles for a section the API left out", () => {
    expect(overviewTiles(none)).toEqual([]);
  });

  it("asks the API only for the roles it has tiles for", () => {
    expect(seesTiles([binding("team_lead", "t.a")])).toBe(true);
    expect(seesTiles([binding("auditor")])).toBe(true);
    expect(seesTiles([binding("standards_owner")])).toBe(false);
    expect(seesTiles([binding("developer", "t.a")])).toBe(false);
  });
});

describe("every tile shows the number of the page it opens", () => {
  it("links the device counts to Fleet filtered on them", () => {
    const o = { ...none, devices };
    expect([tile(o, "stale").value, tile(o, "stale").href]).toEqual(["2", "/devices?filter=stale"]);
    expect([tile(o, "behind").value, tile(o, "behind").href]).toEqual(["1", "/devices?filter=behind"]);
  });

  it("links the telemetry to the dashboard on the same days", () => {
    const o = { ...none, team };
    expect(tile(o, "enrolled")).toMatchObject({ value: "75%", href: "/insights#kpi-enrolment" });
    expect(tile(o, "active")).toMatchObject({
      value: "2",
      href: "/insights?from=2026-11-02&to=2026-11-07#kpi-active-use",
    });
    const denials = tile(o, "denials");
    expect(denials.value).toBe("30%");
    expect(denials.href).toBe("/insights?from=2026-11-01&to=2026-11-07#kpi-policy-decisions");
    expect(denials.note).toContain("+17.5 pts compared with the previous 7 days");
    expect(denials.tone).toBe("warn");
  });

  it("says when there is no telemetry instead of a zero", () => {
    const o = { ...none, team: { ...team, telemetry: null } };
    expect(tile(o, "active").value).toBe("—");
    expect(tile(o, "denials").note).toMatch(/No telemetry yet/);
  });

  it("links the join requests to People", () => {
    expect(tile({ ...none, join_requests: { pending: 3 } }, "join-requests")).toMatchObject({
      value: "3",
      href: "/people#join-requests",
    });
  });

  it("links the open exception requests to their page, next to the join requests (TEMPA-278)", () => {
    expect(tile({ ...none, exception_requests: { open: 2 } }, "exception-requests")).toMatchObject({
      value: "2",
      href: "/guardrails/exceptions",
      tone: "warn",
    });
    const both = overviewTiles({ ...none, join_requests: { pending: 0 }, exception_requests: { open: 0 } });
    expect(both.find((g) => g.id === "admin")!.tiles.map((t) => t.id)).toEqual([
      "join-requests",
      "exception-requests",
    ]);
  });

  it("links the audit total and each area to the audit log filtered on its days and actions", () => {
    const entries = tile({ ...none, audit }, "audit-entries");
    expect(entries.value).toBe("6");
    expect(entries.href).toBe("/evidence/audit?from=2026-11-01&to=2026-11-07");
    expect(entries.links!.map((l) => l.label)).toEqual(["Config 3", "Devices and connections 2", "Other 1"]);
    const config = new URL(entries.links![0]!.href, "http://x");
    const filters = parseAuditFilters(
      Object.fromEntries(
        [...new Set(config.searchParams.keys())].map((k) => [k, config.searchParams.getAll(k)]),
      ),
    );
    expect(filters.actions).toEqual(["config.publish", "config.rollback"]);
    expect([filters.from, filters.to]).toEqual(["2026-11-01", "2026-11-07"]);
  });

  it("shows the chain check of the same days", () => {
    expect(tile({ ...none, audit }, "audit-chain")).toMatchObject({ value: "Intact", tone: "ok" });
    const broken = {
      ...audit,
      chain: { ...audit.chain!, ok: false, broken_at: 12, reason: "row content does not match its hash" },
    };
    expect(tile({ ...none, audit: broken }, "audit-chain")).toMatchObject({ value: "Broken", tone: "err" });
    expect(
      tile({ ...none, audit: { ...audit, total: 0, actions: {}, chain: null } }, "audit-chain").value,
    ).toBe("—");
  });
});

describe("the evidence readiness tile (TEMPA-288)", () => {
  const evidence: NonNullable<Overview["evidence"]> = {
    sections: 7,
    unavailable: {},
    last_report: { at: "2026-11-05T09:30:00+00:00", by: "owner@example.com" },
  };

  it("shows the sections available, the chain status and the last report, and opens the report", () => {
    const t = tile({ ...none, audit, evidence }, "evidence-readiness");
    expect(t.title).toBe("Evidence readiness");
    expect(t.value).toBe("7 of 7 sections");
    expect(t.note).toContain("Audit chain intact (last 7 days)");
    expect(t.note).toContain(`Last made ${formatDateTime(evidence.last_report!.at)} by owner@example.com`);
    expect(t.href).toBe("/evidence");
    expect(t.tone).toBe("ok");
  });

  it("names the sections a report could not fill now, and warns", () => {
    const missing = { decisions: "telemetry is not configured on this installation" };
    const t = tile({ ...none, audit, evidence: { ...evidence, unavailable: missing } }, "evidence-readiness");
    expect(t.value).toBe("6 of 7 sections");
    expect(t.note).toContain(
      "Not available now: How Tempa's decisions split (telemetry is not configured on this installation)",
    );
    expect(t.tone).toBe("warn");
  });

  it("says when the report was never made", () => {
    const t = tile({ ...none, audit, evidence: { ...evidence, last_report: null } }, "evidence-readiness");
    expect(t.note).toContain("Not made yet");
    expect(t.tone).toBe("warn");
  });

  it("turns red on a broken chain, and says when there was nothing to check", () => {
    const broken = { ...audit, chain: { ...audit.chain!, ok: false, broken_at: 12, reason: "hash" } };
    const red = tile({ ...none, audit: broken, evidence }, "evidence-readiness");
    expect(red.note).toContain("Audit chain broken (last 7 days)");
    expect(red.tone).toBe("err");
    const quiet = tile({ ...none, audit: { ...audit, chain: null }, evidence }, "evidence-readiness");
    expect(quiet.note).toContain("No audit entries in the last 7 days to check");
  });

  it("is its own group before the audit log, only when the API sends it", () => {
    expect(overviewTiles({ ...none, audit, evidence }).map((g) => g.id)).toEqual(["evidence", "audit"]);
    expect(ids({ ...none, audit })).not.toContain("evidence-readiness");
    expect(ids({ ...none, audit, evidence: null })).not.toContain("evidence-readiness");
  });
});

describe("the tiles of one node, on its team hub (gap audit 5.4 step 6)", () => {
  const hub = (o: Overview) => overviewTiles(o, "team-a");
  const at = (o: Overview, id: string) =>
    hub(o)
      .flatMap((g) => g.tiles)
      .find((t) => t.id === id)!;

  it("opens Insights and Devices filtered to the node", () => {
    const o = { ...none, node: "team-a", team, devices };
    expect(at(o, "enrolled").href).toBe("/insights?node=team-a#kpi-enrolment");
    expect(at(o, "active").href).toBe("/insights?node=team-a&from=2026-11-02&to=2026-11-07#kpi-active-use");
    expect(at(o, "denials").href).toBe(
      "/insights?node=team-a&from=2026-11-01&to=2026-11-07#kpi-policy-decisions",
    );
    expect(at(o, "stale").href).toBe("/devices?node=team-a&filter=stale");
    expect(at(o, "behind").href).toBe("/devices?node=team-a&filter=behind");
  });

  it("calls the group by what it counts, not the viewer's teams", () => {
    const groups = hub({ ...none, team, devices });
    expect(groups.map((g) => g.title)).toEqual(["Adoption and devices"]);
    expect(overviewTiles({ ...none, team }).map((g) => g.title)).toEqual(["Your teams"]);
  });

  it("encodes the node in every link", () => {
    const tiles = overviewTiles({ ...none, team, devices }, "a b&c").flatMap((g) => g.tiles);
    for (const t of tiles) expect(t.href).toContain("node=a+b%26c");
  });
});

describe("audit areas", () => {
  it("sum to the total, every action in one area", () => {
    const areas = auditAreas(audit.actions);
    expect(areas.reduce((s, a) => s + a.count, 0)).toBe(audit.total);
    expect(areas.flatMap((a) => a.actions).sort()).toEqual(Object.keys(audit.actions).sort());
    expect(areas.map((a) => a.id)).toEqual(["config", "devices", "other"]);
    const named = AUDIT_ACTION_GROUPS.flatMap((g) => g.actions.map((a) => a.action));
    expect(named).not.toContain("brand.new_action");
  });
});

describe("section links", () => {
  it("describe every section", () => {
    for (const item of NAV_ITEMS.filter((i) => i.href !== "/"))
      expect(BLURBS[item.href], item.href).toBeTruthy();
  });

  it("show the operator console to an operator only", () => {
    expect(navFor([binding("platform_owner")], true).map((i) => i.href)).toContain("/operator");
    expect(navFor([binding("platform_owner")]).map((i) => i.href)).not.toContain("/operator");
  });
});

describe("the fleet filter from the URL", () => {
  it("takes stale and behind, nothing else", () => {
    expect(fleetFilter("stale")).toBe("stale");
    expect(fleetFilter("behind")).toBe("behind");
    expect(fleetFilter("all")).toBeUndefined();
    expect(fleetFilter(undefined)).toBeUndefined();
  });
});

describe("the default team card (TEMPA-255)", () => {
  it("names Entra groups only for an Entra sign-in", () => {
    expect(defaultTeamNote("team-platform", "entra")).toContain("Entra groups");
    for (const provider of ["google", "github", "email", null, undefined] as const) {
      expect(defaultTeamNote("team-platform", provider)).toBe("the first team you got a role on");
    }
  });

  it("says how a person without one gets it", () => {
    expect(defaultTeamNote(null, "google")).toBe("none yet: the first team you get a role on becomes it");
  });
});

describe("the licence tile (TEMPA-323)", () => {
  const licence = {
    state: "valid" as const,
    expires: "2028-01-01T00:00:00+00:00",
    grace_ends: "2028-01-31T00:00:00+00:00",
    notice: null,
    licence_id: "lic-test",
    customer: "Example BV",
    developers: 10,
    modules: { evidence: "active" as const },
  };

  it("says what a valid licence covers", () => {
    const tile = licenceTile(licence);
    expect(tile.tone).toBe("ok");
    expect(tile.note).toBe("For Example BV, until 2028-01-01, modules: evidence (active)");
  });

  it("shows the notice from 30 days before expiry", () => {
    const tile = licenceTile({ ...licence, notice: "The Tempa licence expires on 2028-01-01" });
    expect(tile.tone).toBe("warn");
    expect(tile.note).toContain("expires on");
  });

  it("is an error once read-only", () => {
    const tile = licenceTile({ ...licence, state: "expired", modules: { evidence: "read_only" } });
    expect(tile.tone).toBe("err");
    expect(tile.value).toBe("Expired, read-only");
  });

  it("is a group of the overview only when the API sends it", () => {
    const base: Overview = {
      today: "2027-06-01",
      team: null,
      devices: null,
      join_requests: null,
      audit: null,
    };
    expect(overviewTiles(base).map((g) => g.id)).not.toContain("licence");
    expect(overviewTiles({ ...base, licence }).map((g) => g.id)).toContain("licence");
  });
});
