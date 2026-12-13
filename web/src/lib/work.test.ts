import { describe, expect, it } from "vitest";
import type { WorkDeliveredRow, WorkItemCard, WorkLogEvent, WorkNowRow } from "./api-types";
import {
  DELIVERED_GROUP,
  MAX_SHOWN,
  PAGE_SIZE,
  boardColumns,
  cardPeople,
  cardStep,
  deliveredCsv,
  deliveredPage,
  describeEvent,
  eventPerson,
  formatDuration,
  hasMore,
  itemLabel,
  itemLogHref,
  itemsPaging,
  kanbanColumns,
  logRows,
  moreParam,
  peopleLabel,
  personLabel,
  presets,
  showMore,
  shownIn,
  stepLabel,
  stepShares,
  workHref,
  workMore,
  workPolicy,
  workView,
} from "./work";

function row(overrides: Partial<WorkNowRow> = {}): WorkNowRow {
  return {
    session: "s1",
    team: "team-platform",
    node: "team-platform",
    person: null,
    item: {
      key: "Devleaps/shop#174",
      url: "https://github.com/Devleaps/shop/issues/174",
      title: null,
      tracker: "github",
    },
    branch: null,
    step: { step: "develop", sub_step: "test" },
    step_since: null,
    started_at: null,
    last_seen_at: null,
    activity: { prompts: 1, tool_calls: 2, cost_usd: 0.1 },
    harness: "claude-code",
    ...overrides,
  };
}

describe("work board", () => {
  it("groups work into columns in SDLC order, work without a step first, custom steps last", () => {
    const columns = boardColumns([
      row({ session: "a", step: { step: "review", sub_step: "pr-open" } }),
      row({ session: "b", step: null }),
      row({ session: "c" }),
      row({ session: "d", step: { step: "ship", sub_step: null } }),
      row({ session: "e", step: { step: "develop", sub_step: "build" } }),
    ]);
    expect(columns.map((c) => [c.label, c.rows.map((r) => r.session)])).toEqual([
      ["No step yet", ["b"]],
      ["Develop", ["c", "e"]],
      ["Review", ["a"]],
      ["Ship", ["d"]],
    ]);
    expect(boardColumns([])).toEqual([]);
  });

  it("labels steps and sub-steps", () => {
    expect(["develop", "pr-open", "ci", "changes-requested", "none"].map(stepLabel)).toEqual([
      "Develop",
      "PR open",
      "CI",
      "Changes requested",
      "No step yet",
    ]);
  });

  it("shows a name only when the API sent one", () => {
    expect(personLabel(row())).toBe("Someone in team-platform");
    expect(personLabel(row({ team: null }))).toBe("Someone");
    expect(personLabel(row({ person: { name: "Dev", you: false } }))).toBe("Dev");
    expect(personLabel(row({ person: { name: "Joost", you: true } }))).toBe("Joost (you)");
  });

  it("labels items, durations and people", () => {
    expect(itemLabel({ key: "BRIDGE-7", url: null, title: "Fix login", tracker: "key" })).toBe(
      "BRIDGE-7 · Fix login",
    );
    expect(itemLabel({ key: "BRIDGE-7", url: null, title: null, tracker: "key" })).toBe("BRIDGE-7");
    expect(
      [30, 59 * 60, 3 * 3600, 3 * 3600 + 20 * 60, 2 * 86400, 2 * 86400 + 4 * 3600].map(formatDuration),
    ).toEqual(["<1m", "59m", "3h", "3h 20m", "2d", "2d 4h"]);
    expect(peopleLabel({ people: ["Dev", "Joost"], others: 0 })).toBe("Dev, Joost");
    expect(peopleLabel({ people: ["Dev"], others: 1 })).toBe("Dev + 1 other");
    expect(peopleLabel({ people: [], others: 2 })).toBe("2 others");
    expect(peopleLabel({ people: [], others: 0 })).toBe("—");
  });

  it("offers date presets ending today", () => {
    const sunday = new Date("2026-10-18T10:00:00Z");
    expect(presets(sunday).map((p) => [p.id, p.from, p.to])).toEqual([
      ["today", "2026-10-18", "2026-10-18"],
      ["week", "2026-10-12", "2026-10-18"],
      ["7d", "2026-10-12", "2026-10-18"],
      ["30d", "2026-09-19", "2026-10-18"],
    ]);
  });

  it("exports the delivered list as CSV, quoting where needed, without pseudonyms", () => {
    const delivered: WorkDeliveredRow = {
      item: { key: "BRIDGE-7", url: "https://x.test/7", title: 'Fix "login", again', tracker: "jira" },
      team: "team-platform",
      people: ["Dev", "Joost"],
      others: 1,
      first_at: "2026-10-17T09:00:00+00:00",
      delivered_at: "2026-10-17T15:00:00+00:00",
      seconds_to_deliver: 6 * 3600,
      steps: [
        { step: "develop", seconds: 4 * 3600 },
        { step: "review", seconds: 2 * 3600 },
      ],
      sessions: 2,
      cost_usd: 1.75,
      tokens: 1500,
      harnesses: ["claude-code", "copilot"],
    };
    const [header, line] = deliveredCsv([delivered]).trim().split("\n");
    expect(header).toBe(
      "key,title,url,tracker,team,people,others,first_seen,delivered,hours_to_deliver,refine_hours,design_hours,develop_hours,review_hours,deliver_hours,sessions,tokens,cost_usd,harnesses",
    );
    expect(line).toBe(
      'BRIDGE-7,"Fix ""login"", again",https://x.test/7,jira,team-platform,Dev; Joost,1,2026-10-17T09:00:00+00:00,2026-10-17T15:00:00+00:00,6,0,0,4,2,0,2,1500,1.75,claude-code; copilot',
    );
    expect(stepShares(delivered.steps).map((s) => s.share)).toEqual([4 / 6, 2 / 6]);
  });

  it("shows an item by its key alone where tool details are off (#648)", () => {
    // Ingest drops the title, link and branch unless the repository's profile turns on log_tool_details.
    const item = { key: "Devleaps/shop#174", url: null, title: null, tracker: "github" };
    expect(itemLabel(item)).toBe("Devleaps/shop#174");
    const delivered: WorkDeliveredRow = {
      item,
      team: "team-platform",
      people: [],
      others: 1,
      first_at: "2026-10-17T09:00:00+00:00",
      delivered_at: "2026-10-17T15:00:00+00:00",
      seconds_to_deliver: 3600,
      steps: [{ step: "develop", seconds: 3600 }],
      sessions: 1,
      cost_usd: 0.5,
      tokens: 100,
      harnesses: ["claude-code"],
    };
    const [, line] = deliveredCsv([delivered]).trim().split("\n");
    expect(line!.startsWith("Devleaps/shop#174,,,github,team-platform,,1,")).toBe(true);
  });
});

function card(overrides: Partial<WorkItemCard> = {}): WorkItemCard {
  return {
    item: { key: "Devleaps/shop#1", url: null, title: null, tracker: "github" },
    team: "team-platform",
    people: [],
    others: 1,
    you: false,
    column: "develop",
    step: { step: "develop", sub_step: "test" },
    step_since: "2026-10-18T09:00:00+00:00",
    first_at: "2026-10-17T09:00:00+00:00",
    last_at: "2026-10-18T09:00:00+00:00",
    delivered_at: null,
    live: false,
    sessions: 1,
    cost_usd: 0,
    harnesses: [],
    ...overrides,
  };
}

describe("kanban view", () => {
  it("reads the view from the URL, list by default", () => {
    expect(workView(undefined)).toBe("list");
    expect(workView("kanban")).toBe("kanban");
    expect(workView("cards")).toBe("list");
  });

  it("keeps the dashboard's policy filter in its links, and drops it on request", () => {
    expect(workPolicy(" python_uv ")).toBe("python_uv");
    expect(workPolicy("")).toBeUndefined();
    expect(workPolicy("x".repeat(201))).toBeUndefined();
    const q = { node: "team-platform", from: "2026-10-12", to: "2026-11-08", policy: "python_uv" };
    expect(workHref({ ...q, view: "kanban" })).toBe(
      "/insights/work?node=team-platform&from=2026-10-12&to=2026-11-08&view=kanban&policy=python_uv",
    );
    expect(workHref({ ...q, view: "list", policy: null })).toBe(
      "/insights/work?node=team-platform&from=2026-10-12&to=2026-11-08",
    );
  });

  it("always shows every step, in order; items without a step open the refine column", () => {
    expect(kanbanColumns([]).map((c) => c.step)).toEqual([
      "refine",
      "design",
      "develop",
      "review",
      "deliver",
    ]);
    const unstarted = card({
      item: { key: "U", url: null, title: null, tracker: null },
      column: null,
      step: null,
    });
    const refining = card({
      item: { key: "R", url: null, title: null, tracker: null },
      column: "refine",
      live: true,
    });
    const columns = kanbanColumns([refining, unstarted, card({ column: "qa" })]);
    expect(columns.map((c) => c.step)).toEqual(["refine", "design", "develop", "review", "deliver", "qa"]);
    expect(columns[0]!.cards.map((c) => c.item.key)).toEqual(["U", "R"]);
    expect(columns.find((c) => c.step === "develop")!.cards).toEqual([]);
  });

  it("puts live items first, then the most recent; delivered by delivery time", () => {
    const old = card({
      item: { key: "A", url: null, title: null, tracker: null },
      last_at: "2026-10-18T08:00:00Z",
    });
    const recent = card({
      item: { key: "B", url: null, title: null, tracker: null },
      last_at: "2026-10-18T10:00:00Z",
    });
    const live = card({
      item: { key: "C", url: null, title: null, tracker: null },
      live: true,
      last_at: "2026-10-17T00:00:00Z",
    });
    const develop = kanbanColumns([old, recent, live]).find((c) => c.step === "develop")!;
    expect(develop.cards.map((c) => c.item.key)).toEqual(["C", "B", "A"]);
    const d1 = card({
      column: "deliver",
      item: { key: "D1", url: null, title: null, tracker: null },
      delivered_at: "2026-10-16T00:00:00Z",
    });
    const d2 = card({
      column: "deliver",
      item: { key: "D2", url: null, title: null, tracker: null },
      delivered_at: "2026-10-18T00:00:00Z",
    });
    expect(
      kanbanColumns([d1, d2])
        .find((c) => c.step === "deliver")!
        .cards.map((c) => c.item.key),
    ).toEqual(["D2", "D1"]);
  });

  it("gives each lane the API's total, also of a lane it sent no cards of (#675)", () => {
    const columns = kanbanColumns([card()], { develop: 134, review: 3, qa: 2 });
    const develop = columns.find((c) => c.step === "develop")!;
    expect([develop.cards.length, develop.total]).toEqual([1, 134]);
    expect(columns.find((c) => c.step === "review")!.total).toBe(3);
    expect(columns.at(-1)!.step).toBe("qa");
    expect(kanbanColumns([card()]).find((c) => c.step === "develop")!.total).toBe(1);
  });

  it("labels a card's step for the list", () => {
    expect(cardStep(card())).toBe("Develop");
    expect(cardStep(card({ column: null }))).toBe("Not started");
    expect(cardStep(card({ column: "deliver" }))).toBe("Delivered");
  });

  it("names people where allowed, else the team", () => {
    expect(cardPeople({ people: ["Anna", "Bram"], others: 0, team: "demo-dev" })).toBe("Anna, Bram");
    expect(cardPeople({ people: ["Anna"], others: 2, team: "demo-dev" })).toBe("Anna + 2 others");
    expect(cardPeople({ people: [], others: 1, team: "demo-dev" })).toBe("Someone in demo-dev");
    expect(cardPeople({ people: [], others: 3, team: "demo-dev" })).toBe("3 people in demo-dev");
    expect(cardPeople({ people: [], others: 2, team: null })).toBe("2 others");
  });
});

describe("paging the lanes and the list (#675)", () => {
  it("reads the opened lanes from the URL, rounded to whole pages, leaving out what it cannot read", () => {
    expect(workMore(undefined)).toEqual({});
    expect(workMore("develop:40,review:60")).toEqual({ develop: 40, review: 60 });
    expect(workMore("develop:30,all:41")).toEqual({ develop: 40, all: 60 });
    expect(workMore("develop:20,review:0,x,:40,Develop:40,qa:99999999")).toEqual({});
    expect(workMore("develop:999999")).toEqual({ develop: MAX_SHOWN });
  });

  it("writes them back in name order, so the link is stable", () => {
    expect(moreParam({ review: 60, develop: 40, refine: 20 })).toBe("develop:40,review:60");
    expect(moreParam({})).toBe("");
  });

  it("opens one lane by 20 at a time and leaves the others", () => {
    expect(shownIn({}, "develop")).toBe(PAGE_SIZE);
    expect(showMore({}, "develop")).toEqual({ develop: 40 });
    expect(showMore({ develop: 40, review: 60 }, "develop")).toEqual({ develop: 60, review: 60 });
    expect(showMore({ develop: MAX_SHOWN }, "develop")).toEqual({ develop: MAX_SHOWN });
    expect([hasMore(20, 134), hasMore(134, 134), hasMore(20, 5), hasMore(MAX_SHOWN, 5000)]).toEqual([
      true,
      false,
      false,
      false,
    ]);
  });

  it("keeps the opened lanes in the board's links", () => {
    expect(workHref({ from: "2026-10-12", to: "2026-10-18", view: "kanban", more: { develop: 40 } })).toBe(
      "/insights/work?from=2026-10-12&to=2026-10-18&view=kanban&more=develop%3A40",
    );
  });

  it("asks the API for 20 per lane, more where opened; the list as one group", () => {
    expect(itemsPaging("kanban", {})).toEqual({ limit: 20 });
    expect(itemsPaging("kanban", { develop: 40, all: 60 })).toEqual({
      limit: 20,
      column_limit: ["develop:40"],
    });
    expect(itemsPaging("list", {})).toEqual({ group: "all", limit: 20 });
    expect(itemsPaging("list", { all: 60, develop: 40 })).toEqual({ group: "all", limit: 60 });
  });

  it("never asks the API for the delivered list's paging as a lane", () => {
    expect(itemsPaging("kanban", { [DELIVERED_GROUP]: 40 })).toEqual({ limit: 20 });
    expect(itemsPaging("kanban", { develop: 40, [DELIVERED_GROUP]: 60 })).toEqual({
      limit: 20,
      column_limit: ["develop:40"],
    });
    expect(itemsPaging("list", { [DELIVERED_GROUP]: 60 })).toEqual({ group: "all", limit: 20 });
  });
});

function shipped(i: number, deliveredAt: string | null): WorkDeliveredRow {
  return {
    item: { key: `SHIP-${i}`, url: null, title: null, tracker: "key" },
    team: "team-platform",
    people: [],
    others: 1,
    first_at: "2026-10-01T09:00:00+00:00",
    delivered_at: deliveredAt,
    seconds_to_deliver: 3600,
    steps: [],
    sessions: 1,
    cost_usd: 0,
    tokens: 0,
    harnesses: [],
  };
}

describe("paging the delivered list (#675)", () => {
  const rows = Array.from({ length: 45 }, (_, i) =>
    shipped(i, new Date(Date.UTC(2026, 10, 29, 12) - i * 3_600_000).toISOString()),
  );

  it("shows the 20 most recently delivered first, with the total", () => {
    const page = deliveredPage([...rows].reverse(), {});
    expect(page.total).toBe(45);
    expect(page.rows.map((r) => r.item.key)).toEqual(rows.slice(0, 20).map((r) => r.item.key));
  });

  it("shows as many as the URL opened, and every row once that is past the total", () => {
    expect(deliveredPage(rows, { [DELIVERED_GROUP]: 40 }).rows).toHaveLength(40);
    expect(deliveredPage(rows, { [DELIVERED_GROUP]: 60 }).rows).toHaveLength(45);
    // The lanes' paging does not page the delivered list.
    expect(deliveredPage(rows, { develop: 60, all: 60 }).rows).toHaveLength(20);
  });

  it("keeps the API's order where it cannot tell, a row without a date last", () => {
    const same = [shipped(1, rows[0]!.delivered_at), shipped(2, null), shipped(3, rows[0]!.delivered_at)];
    expect(deliveredPage(same, {}).rows.map((r) => r.item.key)).toEqual(["SHIP-1", "SHIP-3", "SHIP-2"]);
  });

  it("opens it by 20 in the URL, next to the opened lanes", () => {
    const more = showMore({ develop: 40 }, DELIVERED_GROUP);
    expect(moreParam(more)).toBe("delivered:40,develop:40");
    expect(workMore(moreParam(more))).toEqual({ delivered: 40, develop: 40 });
  });
});

function logEvent(overrides: Partial<WorkLogEvent>): WorkLogEvent {
  return {
    at: "2026-10-18T09:00:00+00:00",
    session: "s1",
    event: "policy.decision",
    kind: "decision",
    notable: false,
    person: null,
    team: "demo-dev",
    ...overrides,
  };
}

describe("work item log", () => {
  it("links to the log with the key in the query", () => {
    expect(itemLogHref("devleaps/bookshop-api#2", "demo-dev")).toBe(
      "/insights/work/item?key=devleaps%2Fbookshop-api%232&node=demo-dev",
    );
    expect(itemLogHref("TEMPA-037")).toBe("/insights/work/item?key=TEMPA-037");
  });

  it("opens a section per step change and filters to the notable events", () => {
    const events = [
      logEvent({ kind: "prompt", event: "claude_code.user_prompt" }),
      logEvent({ kind: "step", event: "work.step", step: "develop", sub_step: "test", notable: true }),
      logEvent({ decision: "allow" }),
      logEvent({ decision: "deny", notable: true, policies: ["python_uv"] }),
    ];
    expect(logRows(events, false).map((r) => r.type)).toEqual(["event", "step", "event", "event"]);
    const notable = logRows(events, true);
    expect(notable.map((r) => r.type)).toEqual(["step", "event"]);
    expect(notable[0]).toMatchObject({ step: "develop", subStep: "test", person: "Someone in demo-dev" });
  });

  it("describes every kind of event", () => {
    expect(describeEvent(logEvent({ tool: "Bash", decision: "deny", policies: ["python_uv"] }))).toEqual({
      label: "Bash · Tempa policy",
      badge: "deny",
      tone: "err",
      detail: "python_uv",
    });
    expect(describeEvent(logEvent({ tool: "Edit", decision: "ask" })).tone).toBe("warn");
    expect(
      describeEvent(logEvent({ origin: "claude-code", tool: "Bash", decision: "accept", source: "config" })),
    ).toMatchObject({
      label: "Bash · Claude Code permission",
      detail: "config",
    });
    expect(
      describeEvent(logEvent({ kind: "tool", tool: "Bash", success: false, duration_ms: 1500 })),
    ).toEqual({
      label: "Bash",
      badge: "failed",
      tone: "err",
      detail: "1.5 s",
    });
    expect(describeEvent(logEvent({ kind: "model", model: "opus", cost_usd: 0.42 })).label).toBe(
      "Model call · opus",
    );
    expect(describeEvent(logEvent({ kind: "session", what: "offline_cached" })).badge).toBe("offline");
    expect(describeEvent(logEvent({ kind: "item", key: "devleaps/x#1" })).detail).toBe("devleaps/x#1");
    expect(describeEvent(logEvent({ kind: "other", event: "render.drift" })).label).toBe("render.drift");
  });

  it("names the person where allowed", () => {
    expect(eventPerson({ person: { name: "Anna (demo)", you: false }, team: "demo-dev" })).toBe(
      "Anna (demo)",
    );
    expect(eventPerson({ person: { name: "Joost", you: true }, team: null })).toBe("Joost (you)");
    expect(eventPerson({ person: null, team: null })).toBe("Someone");
  });
});
