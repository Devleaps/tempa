import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { settled, streamed } from "../../../../../test/stream";
import { refreshTick, startAutoRefresh } from "@/components/auto-refresh";
import { ApiError } from "@/lib/api";
import type {
  RoleBinding,
  WorkDeliveredRow,
  WorkItemCard,
  WorkItems,
  WorkItemsQuery,
  WorkNow,
  WorkNowRow,
} from "@/lib/api-types";

/** The board's work in the period (#675): 134 in develop, 3 in review, 2 delivered. */
const LANES: Record<string, number> = { develop: 134, review: 3, deliver: 2 };
const AT = "2026-10-18T12:00:00+00:00";

function card(column: string, i: number): WorkItemCard {
  const prefix = { develop: "DEV", review: "REV", deliver: "DEL" }[column] ?? column;
  return {
    item: { key: `${prefix}-${i}`, url: null, title: null, tracker: "key" },
    team: "team-platform",
    people: [],
    others: 1,
    you: false,
    column,
    step: { step: column, sub_step: null },
    step_since: null,
    first_at: "2026-10-17T09:00:00+00:00",
    last_at: "2026-10-18T09:00:00+00:00",
    delivered_at: column === "deliver" ? "2026-10-18T08:00:00+00:00" : null,
    live: false,
    sessions: 1,
    cost_usd: 0.5,
    harnesses: ["claude-code"],
  };
}

const LIVE: WorkNowRow = {
  session: "s1",
  team: "team-platform",
  node: "team-platform",
  person: null,
  item: { key: "DEV-0", url: null, title: null, tracker: "key" },
  branch: null,
  step: { step: "develop", sub_step: "build" },
  step_since: null,
  started_at: null,
  last_seen_at: AT,
  activity: { prompts: 1, tool_calls: 1, cost_usd: 0 },
  harness: "claude-code",
};

/** What /v1/work/items answers: the API's paging, per lane or as one list. */
function workItems(q: WorkItemsQuery): WorkItems {
  const base = { node: "team-platform", scopes: [], own_only: false, from: AT, to: AT, policy: null };
  const all = Object.entries(LANES).flatMap(([column, n]) =>
    Array.from({ length: n }, (_, i) => card(column, i)),
  );
  const rest = { ...base, online_within_seconds: 300, at: AT, limit: q.limit ?? null };
  if (q.group === "all") {
    const total = state.listTotal;
    return {
      ...rest,
      group: "all",
      totals: { all: total },
      rows: all.slice(0, Math.min(total, q.limit ?? total)),
    };
  }
  const limits = Object.fromEntries(
    (q.column_limit ?? []).map((v) => [v.split(":")[0], Number(v.split(":")[1])]),
  );
  const rows = Object.keys(LANES).flatMap((column) =>
    all.filter((c) => c.column === column).slice(0, limits[column] ?? q.limit ?? Infinity),
  );
  return { ...rest, group: "column", totals: { ...LANES }, rows };
}

type Call = "workNow" | "workItems" | "workDelivered";

const state = vi.hoisted(() => ({
  roles: [] as RoleBinding[],
  queries: [] as WorkItemsQuery[],
  working: [] as WorkNowRow[],
  listTotal: 0,
  /** How many items /v1/work/delivered answers in the period. */
  delivered: 0,
  /** Calls that never answer (a slow section) and calls that fail with a 500. */
  slow: new Set<string>(),
  failing: new Set<string>(),
}));

/** The answer of a call, unless the test made it slow or failing. */
function answer<T>(call: Call, value: () => T): Promise<T> {
  if (state.slow.has(call)) return new Promise<T>(() => undefined);
  if (state.failing.has(call)) return Promise.reject(new ApiError(call, 500, "boom"));
  return Promise.resolve(value());
}

const fakeApi = {
  nodes: async () => ({ nodes: [] }),
  workNow: (): Promise<WorkNow> =>
    answer("workNow", () => ({
      node: "team-platform",
      scopes: [],
      own_only: false,
      online_within_seconds: 300,
      at: AT,
      rows: state.working,
    })),
  workItems: (q: WorkItemsQuery) =>
    answer("workItems", () => {
      state.queries.push(q);
      return workItems(q);
    }),
  workDelivered: () =>
    answer("workDelivered", () => ({
      node: "team-platform",
      scopes: [],
      own_only: false,
      from: AT,
      to: AT,
      policy: null,
      rows: Array.from({ length: state.delivered }, (_, i) => shipped(i)),
    })),
};

/** A delivered item, the most recent first as the API sends them: SHIP-0 an hour before AT, SHIP-1 two... */
function shipped(i: number): WorkDeliveredRow {
  return {
    item: { key: `SHIP-${i}`, url: null, title: null, tracker: "key" },
    team: "team-platform",
    people: [],
    others: 1,
    first_at: "2026-10-01T09:00:00+00:00",
    delivered_at: new Date(Date.parse(AT) - (i + 1) * 3_600_000).toISOString(),
    seconds_to_deliver: 3600,
    steps: [],
    sessions: 1,
    cost_usd: 0.5,
    tokens: 100,
    harnesses: ["claude-code"],
  };
}

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: () => undefined }) }));
vi.mock("@/lib/server-api", () => ({
  getViewer: async () => ({ email: "lead@example.com", name: "Lea", tenant: "devleaps", roles: state.roles }),
  load: async <T,>(fn: (api: typeof fakeApi) => Promise<T>) => {
    try {
      return { data: await fn(fakeApi) };
    } catch (err) {
      return { error: err };
    }
  },
}));

const { default: WorkPage } = await import("./page");

async function render(searchParams: Record<string, string>): Promise<string> {
  return settled(await WorkPage({ searchParams: Promise.resolve(searchParams) }));
}

async function renderStreamed(searchParams: Record<string, string>): Promise<string> {
  return streamed(await WorkPage({ searchParams: Promise.resolve(searchParams) }));
}

/** The keys of the cards of one lane prefix shown on the page. */
function shown(html: string, prefix: string): number {
  return new Set(html.match(new RegExp(`>${prefix}-\\d+<`, "g")) ?? []).size;
}

/** The URL of the "Show 20 more" link of a lane, as search params, or null without one. */
function showMoreLink(html: string, lane: string): Record<string, string> | null {
  const match = new RegExp(`href="([^"]+)"[^>]*>Show \\d+ more<span class="sr-only"> in ${lane}<`).exec(html);
  if (!match) return null;
  const url = new URL(match[1]!.replace(/&amp;/g, "&"), "http://web");
  return Object.fromEntries(url.searchParams);
}

describe("the work board pages its lanes and its list (#675)", () => {
  beforeEach(() => {
    state.roles = [{ role: "team_lead", path: "devleaps.opco-nl.team-platform", node: "team-platform" }];
    state.queries = [];
    state.working = [];
    state.listTotal = 45;
    state.slow = new Set();
    state.failing = new Set();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows the period's work items in the list view when nobody is working", async () => {
    const html = await render({});
    expect(html).not.toContain('id="work-now"');
    expect(html).toContain('id="work-items"');
    expect(state.queries.at(-1)).toMatchObject({ group: "all", limit: 20 });
    expect(shown(html, "DEV")).toBe(20);
    expect(html).toContain("20 of 45");
    expect(showMoreLink(html, "the list")).toMatchObject({ more: "all:40" });
  });

  it("puts Working now on top of the list while someone works", async () => {
    state.working = [LIVE];
    const html = await render({});
    expect(html).toContain('id="work-now"');
    expect(html.indexOf('id="work-now"')).toBeLessThan(html.indexOf('id="work-items"'));
    // Below it, the period's items as before.
    expect(shown(html, "DEV")).toBe(20);
  });

  it("pages the list with Show 20 more until every item shows", async () => {
    let params: Record<string, string> | null = {};
    let html = "";
    let clicks = 0;
    while (params) {
      html = await render(params);
      params = showMoreLink(html, "the list");
      if (params) clicks += 1;
    }
    expect(clicks).toBe(2);
    expect(state.queries.at(-1)).toMatchObject({ group: "all", limit: 60 });
    expect(html).toContain("45</span> work items");
  });

  it("shows 20 cards per lane with the total, and Show 20 more where there are more", async () => {
    const html = await render({ view: "kanban" });
    expect(state.queries.at(-1)).toEqual(expect.objectContaining({ limit: 20 }));
    expect(state.queries.at(-1)?.column_limit).toBeUndefined();
    expect(shown(html, "DEV")).toBe(20);
    expect(html).toContain("20 of 134");
    expect(showMoreLink(html, "Develop")).toMatchObject({ view: "kanban", more: "develop:40" });
    // A lane that shows all its cards has no button and just its count.
    expect(shown(html, "REV")).toBe(3);
    expect(showMoreLink(html, "Review")).toBeNull();
  });

  it("adds 20 to that lane only on each click, until all are shown", async () => {
    let params: Record<string, string> | null = { view: "kanban" };
    let html = "";
    const counts: number[] = [];
    while (params) {
      html = await render(params);
      counts.push(shown(html, "DEV"));
      expect(shown(html, "REV")).toBe(3);
      params = showMoreLink(html, "Develop");
    }
    expect(counts).toEqual([20, 40, 60, 80, 100, 120, 134]);
    expect(state.queries.at(-1)?.column_limit).toEqual(["develop:140"]);
    expect(html).not.toContain(" of 134");
  });

  it("keeps the opened lanes when the 60 second refresh re-renders the page", async () => {
    vi.useFakeTimers();
    const url = { view: "kanban", more: "develop:40" };
    const pages: Promise<string>[] = [render(url)];
    // The refresh re-renders the server page for the same URL (router.refresh()), where the lanes live.
    const stop = startAutoRefresh(
      60,
      refreshTick({ visible: () => true, pending: () => false, refresh: () => pages.push(render(url)) }),
    );
    vi.advanceTimersByTime(59_000);
    expect(pages).toHaveLength(1);
    vi.advanceTimersByTime(1_000);
    expect(pages).toHaveLength(2);
    stop();
    const refreshed = await pages[1]!;
    expect(shown(refreshed, "DEV")).toBe(40);
    expect(refreshed).toContain("40 of 134");
    expect(state.queries.at(-1)?.column_limit).toEqual(["develop:40"]);
    expect(showMoreLink(refreshed, "Develop")).toMatchObject({ more: "develop:60" });
  });
});

describe("the work board pages its delivered list (#675)", () => {
  beforeEach(() => {
    state.roles = [{ role: "team_lead", path: "devleaps.opco-nl.team-platform", node: "team-platform" }];
    state.queries = [];
    state.working = [];
    state.listTotal = 45;
    state.delivered = 45;
    state.slow = new Set();
    state.failing = new Set();
  });

  afterEach(() => {
    state.delivered = 0;
    vi.useRealTimers();
  });

  /** The delivered card of the page. */
  function deliveredCard(html: string): string {
    return html.slice(html.indexOf('id="work-delivered"'));
  }

  it("shows the 20 most recently delivered with the total and Show 20 more", async () => {
    const html = deliveredCard(await render({}));
    expect(shown(html, "SHIP")).toBe(20);
    expect(html).toContain(">SHIP-0<");
    expect(html).toContain(">SHIP-19<");
    expect(html).not.toContain(">SHIP-20<");
    expect(html).toContain("20 of 45</span> delivered");
    expect(showMoreLink(html, "the delivered work")).toMatchObject({ more: "delivered:40" });
  });

  it("adds 20 on each click until every delivered item shows, and keeps the lanes as they were", async () => {
    let params: Record<string, string> | null = { view: "kanban", more: "develop:40" };
    let html = "";
    const counts: number[] = [];
    while (params) {
      html = await render(params);
      counts.push(shown(deliveredCard(html), "SHIP"));
      expect(shown(html, "DEV")).toBe(40);
      params = showMoreLink(html, "the delivered work");
      if (params) expect(params).toMatchObject({ view: "kanban" });
    }
    expect(counts).toEqual([20, 40, 45]);
    expect(deliveredCard(html)).toContain("45</span> delivered");
    expect(deliveredCard(html)).not.toContain(" of 45");
    // The delivered list's paging never reaches the API as a lane.
    expect(state.queries.at(-1)?.column_limit).toEqual(["develop:40"]);
  });

  it("keeps the list's paging and the delivered list's apart", async () => {
    const html = await render({ more: "all:40" });
    expect(shown(html, "DEV")).toBe(40);
    expect(shown(deliveredCard(html), "SHIP")).toBe(20);
    expect(showMoreLink(html, "the delivered work")).toMatchObject({ more: "all:40,delivered:40" });
    expect(showMoreLink(html, "the list")).toMatchObject({ more: "all:60" });
  });

  it("has no Show more when everything delivered fits on the first page", async () => {
    state.delivered = 12;
    const html = deliveredCard(await render({}));
    expect(shown(html, "SHIP")).toBe(12);
    expect(showMoreLink(html, "the delivered work")).toBeNull();
    expect(html).toContain("12</span> delivered");
  });

  it("exports every delivered item, whatever the page shows", async () => {
    const html = await render({ more: "delivered:40" });
    const csv = /href="(\/insights\/work\/delivered\.csv\?[^"]+)"/.exec(html)?.[1]?.replace(/&amp;/g, "&");
    expect(csv).toBeDefined();
    expect(new URL(csv!, "http://web").searchParams.has("more")).toBe(false);
  });

  it("keeps the opened delivered list when the 60 second refresh re-renders the page", async () => {
    vi.useFakeTimers();
    const url = { more: "delivered:40" };
    const pages: Promise<string>[] = [render(url)];
    const stop = startAutoRefresh(
      60,
      refreshTick({ visible: () => true, pending: () => false, refresh: () => pages.push(render(url)) }),
    );
    vi.advanceTimersByTime(60_000);
    stop();
    expect(pages).toHaveLength(2);
    const refreshed = deliveredCard(await pages[1]!);
    expect(shown(refreshed, "SHIP")).toBe(40);
    expect(refreshed).toContain("40 of 45");
    expect(showMoreLink(refreshed, "the delivered work")).toMatchObject({ more: "delivered:60" });
  });
});

describe("the work board streams its sections (#674)", () => {
  beforeEach(() => {
    state.roles = [{ role: "team_lead", path: "devleaps.opco-nl.team-platform", node: "team-platform" }];
    state.queries = [];
    state.working = [LIVE];
    state.listTotal = 45;
    state.slow = new Set();
    state.failing = new Set();
  });

  it("shows the header, the filters, the periods and the other sections while the delivered list loads", async () => {
    state.slow.add("workDelivered");
    const html = await renderStreamed({});
    expect(html).toContain("What is going on");
    expect(html).toContain('name="from"');
    expect(html).toContain('aria-label="Periods"');
    expect(html).toContain('id="work-now"');
    expect(shown(html, "DEV")).toBe(20);
    // The delivered card is there with its placeholder, not its content.
    expect(html).toContain('id="work-delivered"');
    expect(html).toContain("Loading the delivered work");
    expect(html).not.toContain("Nothing delivered in this period");
  });

  it("shows the list and the delivered work while Working now loads", async () => {
    state.slow.add("workNow");
    const html = await renderStreamed({});
    expect(html).toContain('id="work-items"');
    expect(shown(html, "DEV")).toBe(20);
    expect(html).toContain("Nothing delivered in this period");
  });

  it("shows the board's placeholder while the kanban loads, with the view switch already there", async () => {
    state.slow.add("workItems");
    const html = await renderStreamed({ view: "kanban" });
    expect(html).toContain('id="work-kanban"');
    expect(html).toContain('aria-label="Board view"');
    expect(html).toContain("Loading the board");
    expect(html).toContain("Nothing delivered in this period");
  });

  it("shows a failing section's error in its own card and the rest of the page as usual", async () => {
    state.failing.add("workItems");
    const html = await render({});
    const items = html.slice(html.indexOf('id="work-items"'), html.indexOf('id="work-delivered"'));
    expect(items).toContain("Something went wrong");
    expect(html.split("Something went wrong")).toHaveLength(2);
    expect(html).toContain('id="work-now"');
    expect(html).toContain("Nothing delivered in this period");
    expect(html).toContain("What is going on");
  });

  it("shows a failing delivered list's error in its card and no CSV button", async () => {
    state.failing.add("workDelivered");
    const html = await render({});
    expect(html.slice(html.indexOf('id="work-delivered"'))).toContain("Something went wrong");
    expect(html.split("Something went wrong")).toHaveLength(2);
    expect(html).not.toContain("delivered.csv");
    expect(shown(html, "DEV")).toBe(20);
  });
});
