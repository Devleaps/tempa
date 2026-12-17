import { describe, expect, it } from "vitest";
import type {
  AccountKindRow,
  ActiveUseRow,
  EnrolmentRow,
  HarnessUseRow,
  PolicyDecisionRow,
} from "./api-types";
import {
  accountKindsTable,
  activeShare,
  activeUseTable,
  dashboardHref,
  dashboardPeriod,
  dashboardPresets,
  decisionRates,
  deltaText,
  enrolmentTable,
  harnessTable,
  knownDevelopers,
  nextSort,
  policyTable,
  previousLabel,
  previousPeriod,
  rateDelta,
  sortRows,
  tableCsv,
  weeksIn,
  workBoardHref,
  type KpiTable,
} from "./dashboard";

// A Sunday; the periods below are relative to it, so they never rot.
const TODAY = new Date(Date.UTC(2026, 10, 8, 15, 0));
const PERIOD = { from: "2026-10-12", to: "2026-11-08" }; // 28 days, Monday to Sunday: four weeks
const EARLIER = { from: "2026-09-14", to: "2026-10-11" };

const enrolment: EnrolmentRow[] = [
  { team: "team-platform", developers: 4, enrolled: 3, in_sync: 3, enrolment_rate: 0.75, compliance_rate: 1 },
  { team: "team-data", developers: 6, enrolled: 2, in_sync: 1, enrolment_rate: 0.3333, compliance_rate: 0.5 },
];

function week(team: string, w: string, active: number, sessions: number): ActiveUseRow {
  return { team, week: w, active_developers: active, developers: 0, active_rate: null, sessions };
}

/** This period: platform 2, 2, 3, 1 active in its four weeks; data once 3. The period before: half of that. */
const active = [
  week("team-platform", "2026-10-12", 2, 10),
  week("team-platform", "2026-10-19", 2, 8),
  week("team-platform", "2026-10-26", 3, 12),
  week("team-platform", "2026-11-02", 1, 2),
  week("team-data", "2026-10-26", 3, 3),
];
const activeBefore = [week("team-platform", "2026-09-14", 4, 9), week("team-data", "2026-09-21", 3, 3)];

const decisions: PolicyDecisionRow[] = [
  { team: "team-platform", policy: "python_uv", decision: "allow", decisions: 30 },
  { team: "team-platform", policy: "python_uv", decision: "deny", decisions: 6 },
  { team: "team-platform", policy: "git_safety", decision: "ask", decisions: 4 },
  { team: "team-data", policy: "python_uv", decision: "deny", decisions: 10 },
];
const decisionsBefore: PolicyDecisionRow[] = [
  { team: "team-platform", policy: "python_uv", decision: "allow", decisions: 45 },
  { team: "team-platform", policy: "python_uv", decision: "deny", decisions: 5 },
];

describe("the period", () => {
  it("defaults to the work board's last 30 days and keeps a valid one from the URL", () => {
    expect(dashboardPeriod({}, TODAY)).toEqual({ from: "2026-10-10", to: "2026-11-08" });
    expect(dashboardPeriod({ from: "2026-10-12", to: "2026-11-08" }, TODAY)).toEqual(PERIOD);
    expect(dashboardPeriod({ from: "12-10-2026", to: "x" }, TODAY)).toEqual({
      from: "2026-10-10",
      to: "2026-11-08",
    });
  });

  it("has presets that link to the dashboard with the period in the URL, keeping node and harness", () => {
    const q = { node: "team-platform", harness: "copilot", from: "2026-11-02", to: "2026-11-08" };
    const presets = dashboardPresets(q, TODAY);
    expect(presets.map((p) => [p.label, p.from, p.to, p.active])).toEqual([
      ["Today", "2026-11-08", "2026-11-08", false],
      ["This week", "2026-11-02", "2026-11-08", true],
      ["Last 7 days", "2026-11-02", "2026-11-08", true],
      ["Last 30 days", "2026-10-10", "2026-11-08", false],
    ]);
    const url = new URL(presets[3]!.href, "https://tempa.example.com");
    expect(url.pathname).toBe("/insights");
    expect(Object.fromEntries(url.searchParams)).toEqual({
      node: "team-platform",
      from: "2026-10-10",
      to: "2026-11-08",
      harness: "copilot",
    });
    // And what the URL holds is what the page reads back.
    expect(dashboardPeriod(Object.fromEntries(url.searchParams), TODAY)).toEqual({
      from: "2026-10-10",
      to: "2026-11-08",
    });
    expect(dashboardHref({ from: "2026-11-08", to: "2026-11-08" })).toBe(
      "/insights?from=2026-11-08&to=2026-11-08",
    );
  });

  it("compares with the period of the same length right before it", () => {
    expect(previousPeriod(PERIOD)).toEqual(EARLIER);
    expect(previousPeriod({ from: "2026-11-08", to: "2026-11-08" })).toEqual({
      from: "2026-11-07",
      to: "2026-11-07",
    });
    // Across the change to winter time (25 October) a day is still a day.
    expect(previousPeriod({ from: "2026-10-26", to: "2026-11-01" })).toEqual({
      from: "2026-10-19",
      to: "2026-10-25",
    });
    expect(previousLabel(PERIOD)).toBe("the previous 28 days");
    expect(previousLabel({ from: "2026-11-08", to: "2026-11-08" })).toBe("the previous day");
  });

  it("counts the calendar weeks a period touches", () => {
    expect(weeksIn(PERIOD)).toBe(4);
    expect(weeksIn({ from: "2026-10-10", to: "2026-11-08" })).toBe(5);
    expect(weeksIn({ from: "2026-11-08", to: "2026-11-08" })).toBe(1);
  });
});

describe("rates compared with the previous period", () => {
  it("gives the change in percentage points, or says there is nothing to compare", () => {
    expect(rateDelta(0.5, 0.25)).toBe(25);
    expect(rateDelta(0.1, 0.125)).toBe(-2.5);
    expect(rateDelta(0.5, null)).toBeNull();
    expect([deltaText(25), deltaText(-2.5), deltaText(0), deltaText(null)]).toEqual([
      "+25 pts",
      "-2.5 pts",
      "no change",
      "no earlier data",
    ]);
  });

  it("active use: the share of known developers in an average week, this period and the one before", () => {
    const known = knownDevelopers(enrolment, active);
    const now = activeShare(active, known, weeksIn(PERIOD));
    const before = activeShare(activeBefore, known, weeksIn(EARLIER));
    // (2 + 2 + 3 + 1 + 3) / 4 weeks = 2.75 of 10 known; before (4 + 3) / 4 = 1.75 of 10.
    expect(now).toEqual({ perWeek: 2.75, known: 10, rate: 0.275 });
    expect(before.rate).toBe(0.175);
    expect(rateDelta(now.rate, before.rate)).toBe(10);
  });

  it("policy decisions: the ask and deny rates", () => {
    const now = decisionRates(decisions);
    const before = decisionRates(decisionsBefore);
    expect(now).toEqual({ total: 50, ask: 4, deny: 16, askRate: 0.08, denyRate: 0.32 });
    expect(rateDelta(now.denyRate, before.denyRate)).toBe(22);
    expect(rateDelta(now.askRate, before.askRate)).toBe(8);
    expect(decisionRates([]).denyRate).toBeNull();
  });
});

const ids = (t: KpiTable, key: string, dir: "asc" | "desc") => sortRows(t, { key, dir }).map((r) => r.id);

describe("tables", () => {
  it("sort by any column, unknown values last, and the CSV holds the rows as shown", () => {
    const table = enrolmentTable(
      [...enrolment, { ...enrolment[0]!, team: "team-new", enrolled: 0, in_sync: 0, compliance_rate: null }],
      PERIOD,
    );
    expect(ids(table, "team", "asc")).toEqual(["team-data", "team-new", "team-platform"]);
    expect(ids(table, "developers", "desc")).toEqual(["team-data", "team-new", "team-platform"]);
    expect(ids(table, "live_rate", "desc")).toEqual(["team-platform", "team-data", "team-new"]);
    expect(ids(table, "live_rate", "asc")).toEqual(["team-data", "team-platform", "team-new"]);

    const shown = sortRows(table, { key: "enrolled", dir: "desc" });
    expect(tableCsv(table.columns, shown).split("\n")).toEqual([
      "Team,Developers,Enrolled,On the live config,Enrolment rate,On the live config rate",
      "team-platform,4,3,3,0.75,1",
      "team-data,6,2,1,0.3333,0.5",
      "team-new,4,0,0,0.75,",
      "",
    ]);
  });

  it("flips the column clicked again; a new column starts high to low for numbers, A to Z for text", () => {
    const [team, developers] = enrolmentTable(enrolment, PERIOD).columns;
    expect(nextSort({ key: "team", dir: "asc" }, team!)).toEqual({ key: "team", dir: "desc" });
    expect(nextSort({ key: "team", dir: "asc" }, developers!)).toEqual({ key: "developers", dir: "desc" });
    expect(nextSort({ key: "developers", dir: "desc" }, team!)).toEqual({ key: "team", dir: "asc" });
  });

  it("links a team to its node, Fleet and Work board for the period", () => {
    const team = enrolmentTable(enrolment, PERIOD).rows[0]!.cells.team!;
    expect(team.href).toBe("/teams/team-platform");
    expect(team.links).toEqual([
      { label: "Devices", href: "/devices?node=team-platform" },
      { label: "Work", href: "/insights/work?node=team-platform&from=2026-10-12&to=2026-11-08" },
    ]);
  });

  it("pivots policy decisions per team and policy, every policy, and each count opens the work behind it", () => {
    const many: PolicyDecisionRow[] = Array.from({ length: 15 }, (_, i) => ({
      team: "team-platform",
      policy: `policy_${String(i).padStart(2, "0")}`,
      decision: "allow",
      decisions: i + 1,
    }));
    expect(policyTable(many, PERIOD).rows).toHaveLength(15);

    const table = policyTable(decisions, PERIOD);
    expect(table.columns.map((c) => c.label)).toEqual(["Team", "Policy", "Allow", "Ask", "Deny", "Total"]);
    expect(ids(table, "total", "desc")).toEqual([
      "team-platform|python_uv",
      "team-data|python_uv",
      "team-platform|git_safety",
    ]);
    const row = table.rows.find((r) => r.id === "team-platform|python_uv")!;
    expect([row.cells["d:allow"]!.value, row.cells["d:ask"]!.value, row.cells["d:deny"]!.value]).toEqual([
      30, 0, 6,
    ]);
    expect(row.cells["d:ask"]!.href).toBeUndefined(); // nothing to open behind a 0
    const url = new URL(row.cells["d:deny"]!.href!, "https://tempa.example.com");
    expect(url.pathname).toBe("/insights/work");
    expect(Object.fromEntries(url.searchParams)).toEqual({
      node: "team-platform",
      from: "2026-10-12",
      to: "2026-11-08",
      view: "kanban",
      policy: "python_uv",
    });
    expect(row.cells.total!.href).toBe(row.cells["d:deny"]!.href);
    expect(workBoardHref({ node: "team-data", policy: "(none)", ...PERIOD })).toBe(
      "/insights/work?node=team-data&from=2026-10-12&to=2026-11-08&view=kanban&policy=%28none%29",
    );
  });

  it("active use is one row per known team, with the change in its share", () => {
    const known = knownDevelopers(enrolment, active);
    const table = activeUseTable(active, activeBefore, known, { current: PERIOD, previous: EARLIER });
    const rows = Object.fromEntries(
      table.rows.map((r) => [r.id, [r.cells.per_week!.value, r.cells.share!.value, r.cells.delta!.text]]),
    );
    expect(rows).toEqual({
      // 8 / 4 weeks = 2 of 4; before 4 / 4 = 1 of 4.
      "team-platform": [2, 0.5, "+25 pts"],
      // 3 / 4 = 0.75 of 6; before 3 / 4 = 0.75 of 6.
      "team-data": [0.8, 0.125, "no change"],
    });
    const withoutBefore = activeUseTable(active, null, known, { current: PERIOD, previous: EARLIER });
    expect(withoutBefore.rows[0]!.cells.delta).toEqual({ value: null, text: "no earlier data" });
  });

  it("per harness: labels, and cost in the CSV as the page shows it", () => {
    const row: HarnessUseRow = {
      team: "team-platform",
      harness: "copilot",
      active_developers: 2,
      sessions: 4,
      prompts: 9,
      tokens: 1500,
      cost_usd: null,
      ai_units: 7.5,
      policy_denials: 2,
      decisions: { allow: 7, ask: 1, deny: 2 },
    };
    const table = harnessTable([row, { ...row, harness: "codex", ai_units: null }], PERIOD);
    expect(tableCsv(table.columns, table.rows).split("\n").slice(1, 3)).toEqual([
      "team-platform,GitHub Copilot,2,4,7,1,2,7.5 AIU",
      "team-platform,Codex,2,4,7,1,2,not reported",
    ]);
  });
});

describe("team is the lowest grain", () => {
  it("no developer name or e-mail reaches a table or its CSV, even if the API sent one", () => {
    const leak = { name: "Jane Doe", email: "jane.doe@example.com", user: "jane.doe@example.com" };
    const tables = [
      enrolmentTable(
        enrolment.map((r) => ({ ...r, ...leak })),
        PERIOD,
      ),
      accountKindsTable(
        [
          {
            team: "team-platform",
            account_kind: "api_key",
            devices: 2,
            attested: 1,
            ...leak,
          } as AccountKindRow,
        ],
        PERIOD,
      ),
      activeUseTable(
        active.map((r) => ({ ...r, ...leak })),
        activeBefore,
        knownDevelopers(enrolment, active),
        { current: PERIOD, previous: EARLIER },
      ),
      policyTable(
        decisions.map((r) => ({ ...r, ...leak })),
        PERIOD,
      ),
    ];
    for (const table of tables) {
      const text = JSON.stringify(table) + tableCsv(table.columns, table.rows);
      expect(text).not.toMatch(/Jane|Doe|@/);
    }
  });
});
