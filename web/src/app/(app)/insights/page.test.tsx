import { beforeEach, describe, expect, it, vi } from "vitest";
import { streamed as streamedPage } from "../../../../test/stream";
import { ApiError } from "@/lib/api";
import type { KpiName, KpiResult, RoleBinding } from "@/lib/api-types";

/** The KPI calls that never answer (a slow card) and the ones that fail (a 503 from the telemetry store). */
const state = vi.hoisted(() => ({
  calls: [] as string[],
  slow: new Set<string>(),
  failing: new Set<string>(),
}));

function result<K extends KpiName>(kpi: K, rows: KpiResult<K>["rows"]): KpiResult<K> {
  return {
    kpi,
    title: kpi,
    node: "devleaps",
    scopes: ["devleaps"],
    from: "2026-11-01",
    to: "2026-11-29",
    grain: "team",
    harness: null,
    live_version: null,
    rows,
  };
}

const ROWS: { [K in KpiName]: KpiResult<K>["rows"] } = {
  enrolment: [
    {
      team: "team-platform",
      developers: 4,
      enrolled: 3,
      in_sync: 2,
      enrolment_rate: 0.75,
      compliance_rate: 0.6667,
    },
  ],
  account_kinds: [],
  active_use: [
    {
      team: "team-platform",
      week: "2026-11-23",
      active_developers: 2,
      developers: 4,
      active_rate: 0.5,
      sessions: 9,
    },
  ],
  policy_decisions: [{ team: "team-platform", policy: "no-force-push", decision: "deny", decisions: 3 }],
  harness_use: [],
};

const fakeApi = {
  nodes: () => Promise.resolve({ nodes: [] }),
  kpi: <K extends KpiName>(kpi: K) => {
    state.calls.push(kpi);
    if (state.slow.has(kpi)) return new Promise<KpiResult<K>>(() => undefined);
    if (state.failing.has(kpi)) return Promise.reject(new ApiError("kpi", 503, "store unavailable"));
    return Promise.resolve(result(kpi, ROWS[kpi]));
  },
};

vi.mock("@/lib/server-api", () => ({
  getViewer: async () => ({
    email: "owner@example.com",
    name: "Owner",
    tenant: "devleaps",
    roles: [{ role: "platform_owner", path: "devleaps", node: "devleaps" }] satisfies RoleBinding[],
  }),
  load: async <T,>(fn: (api: typeof fakeApi) => Promise<T>) => {
    try {
      return { data: await fn(fakeApi) };
    } catch (err) {
      return { error: err };
    }
  },
}));

const { default: DashboardPage } = await import("./page");

/** What the server has streamed: the shell and every card that settled by then. */
async function streamed(): Promise<string> {
  return streamedPage(await DashboardPage({ searchParams: Promise.resolve({}) }));
}

describe("the Insights page streams its cards (#674)", () => {
  beforeEach(() => {
    state.calls = [];
    state.slow = new Set();
    state.failing = new Set();
  });

  it("shows the header, the filters and the other cards while one KPI is still loading", async () => {
    state.slow.add("harness_use");
    const html = await streamed();
    expect(html).toContain("How we use AI in delivery");
    expect(html).toContain('name="from"');
    // The settled cards are there.
    expect(html).toContain("Known developers");
    expect(html).toContain("Active developers per week");
    expect(html).toContain("Decisions per policy");
    // The slow one shows its placeholder, not its content.
    expect(html).toContain("Loading use per harness");
    expect(html).not.toContain("No harness sessions in this period");
    expect(state.calls).toContain("harness_use");
  });

  it("shows a failing KPI's error in its own card and the rest of the page as usual", async () => {
    state.failing.add("policy_decisions");
    const html = await streamed();
    expect(html).toContain("No telemetry yet");
    expect(html).toContain("Known developers");
    expect(html).toContain("Active developers per week");
    expect(html).toContain("No harness sessions in this period");
  });
});
