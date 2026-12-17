import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Profile } from "@/generated";
import { ApiError } from "@/lib/api";
import type { Device, Overview, Role, RoleBinding, TreeNode } from "@/lib/api-types";

const TEAM = "devleaps.opco-nl.team-platform";

const NODE: TreeNode = {
  id: "team-platform",
  kind: "team",
  name: "Platform",
  parent: "opco-nl",
  path: TEAM,
  repos: ["github.com/devleaps/shop"],
};

const PROFILE: Profile = {
  version: "fixture1",
  issued_at: "2026-11-07T00:00:00Z",
  expires_at: "2026-11-14T00:00:00Z",
  tenant: { id: "devleaps", name: "Devleaps" },
  node: { id: "team-platform", path: TEAM, kind: "team" },
  standards: [],
  skills: [],
  commands: [],
  agents: [],
  policies: { bundles: [], default_decision: "ask" },
  mcp: [],
  permissions: { allow: [], ask: [], deny: [] },
  settings: {},
  telemetry: { enabled: true, log_prompts: false, log_tool_details: false },
  offline: { allow_tools: ["Read"], default_decision: "ask" },
};

const OVERVIEW: Overview = {
  today: "2026-11-07",
  node: "team-platform",
  team: {
    scopes: [TEAM],
    teams: 1,
    enrolment: { developers: 4, enrolled: 3, rate: 0.75 },
    telemetry: null,
  },
  devices: { stale: 1, behind: 2, can_revoke: false },
  join_requests: null,
  exception_requests: { open: 1 },
  audit: null,
  evidence: null,
};

const DEVICE: Device = {
  id: "d1",
  name: "laptop",
  user: "ann@example.com",
  node: "team-platform",
  os: "macOS",
  cli_version: "0.37.0",
  harness: "claude-code",
  harness_version: "2.0.0",
  profile_version: "fixture0",
  cache_age_seconds: 10,
  last_seen_at: "2026-11-07T09:00:00Z",
  revoked_at: null,
  stale: false,
  update_available: false,
  config: "behind",
};

const state = vi.hoisted(() => ({
  roles: [] as RoleBinding[],
  calls: [] as string[],
  /** Calls that answer 403, as the API does outside the viewer's scope. */
  refused: new Set<string>(),
}));

function answer<T>(call: string, value: T): Promise<T> {
  state.calls.push(call);
  if (state.refused.has(call))
    return Promise.reject(new ApiError("overview", 403, "outside your part of the tree"));
  return Promise.resolve(value);
}

const fakeApi = {
  node: () => answer("node", NODE),
  effective: () =>
    answer("effective", { node: "team-platform", version: "fixture1", profile: PROFILE, chains: null }),
  nodes: () => answer("nodes", { nodes: [NODE] }),
  drafts: () => answer("drafts", { drafts: [], source: null }),
  viewAs: () =>
    answer("viewAs", {
      node: "team-platform",
      people: [
        { user_id: "u2", email: "ann@example.com", name: "Ann", via: null, default_node: "team-platform" },
      ],
      truncated: false,
    }),
  overview: (q: { node?: string }) => answer(`overview:${q.node ?? ""}`, OVERVIEW),
  members: () =>
    answer("members", {
      node: "team-platform",
      path: TEAM,
      members: [
        {
          user_id: "u1",
          email: "lead@example.com",
          name: "Lea",
          roles: [{ role: "team_lead", source: "config" }],
        },
      ],
      invitations: [],
      assignable_roles: [],
    }),
  devices: (q: { node?: string }) =>
    answer(`devices:${q.node ?? ""}`, {
      latest_cli_version: "0.37.0",
      stale_after_seconds: 604800,
      filter: null,
      devices: [DEVICE],
    }),
};

vi.mock("@/lib/server-api", () => ({
  getViewer: async () => ({
    email: "viewer@example.com",
    name: "Viewer",
    tenant: "devleaps",
    roles: state.roles,
  }),
  load: async <T,>(fn: (api: typeof fakeApi) => Promise<T>) => {
    try {
      return { data: await fn(fakeApi) };
    } catch (err) {
      return { error: err };
    }
  },
}));

const { default: NodePage } = await import("./page");

const bind = (role: Role, path: string): RoleBinding => ({ role, path, node: path.split(".").pop()! });

async function render(roles: RoleBinding[]): Promise<string> {
  state.roles = roles;
  return renderToStaticMarkup(
    await NodePage({ params: Promise.resolve({ id: "team-platform" }), searchParams: Promise.resolve({}) }),
  );
}

describe("the team hub on /teams/[id] (gap audit 5.4 step 6)", () => {
  beforeEach(() => {
    state.calls = [];
    state.refused = new Set();
  });

  it("shows a team lead their team's tiles, people, devices, profile and filtered links", async () => {
    const html = await render([bind("team_lead", TEAM)]);
    // Tiles for the node only, opening Insights and Devices filtered to it.
    expect(state.calls).toContain("overview:team-platform");
    expect(html).toContain("Adoption and devices");
    expect(html).toContain('href="/insights?node=team-platform#kpi-enrolment"');
    expect(html).toContain('href="/devices?node=team-platform&amp;filter=behind"');
    // The people with a role on it, read only: managing them stays on People.
    expect(html).toContain("lead@example.com");
    expect(html).toContain('href="/people?node=team-platform"');
    // Its devices and their sync state, from the API's node filter.
    expect(state.calls).toContain("devices:team-platform");
    expect(html).toContain("ann@example.com");
    expect(html).toContain(">behind<");
    expect(html).toContain('href="/devices?node=team-platform"');
    // What the team's agents get, with Explain.
    expect(html).toContain("Effective profile");
    expect(html).toContain("Explain");
    // Guardrails, Context, Insights and Changes, each for this node.
    for (const href of ["/guardrails", "/context", "/insights", "/config"]) {
      expect(html).toContain(`href="${href}?node=team-platform"`);
    }
  });

  it("renders Explain inside a query provider, so it works at runtime (TEMPA-258)", async () => {
    // Without the provider TanStack Query throws "No QueryClient set" while rendering the page.
    await expect(render([bind("team_lead", TEAM)])).resolves.toContain("Effective profile");
  });

  it("shows a node admin above the team the same hub, with every part", async () => {
    const html = await render([bind("node_admin", "devleaps.opco-nl")]);
    expect(state.calls).toEqual(
      expect.arrayContaining(["overview:team-platform", "members", "devices:team-platform"]),
    );
    expect(html).toContain("Adoption and devices");
  });

  it("gives an auditor the people and the profile, without asking for numbers or devices", async () => {
    const html = await render([bind("auditor", "devleaps")]);
    expect(state.calls).toContain("members");
    expect(state.calls.some((c) => c.startsWith("overview") || c.startsWith("devices"))).toBe(false);
    expect(html).not.toContain("Adoption and devices");
    // Guardrails is read-only, so an auditor gets its link; the exception requests stay with approvers.
    expect(html).toContain('href="/guardrails?node=team-platform"');
    expect(html).not.toContain("/guardrails/exceptions");
    expect(html).toContain('href="/insights?node=team-platform"');
  });

  it("gives a standards owner only the profile and the config links", async () => {
    const html = await render([bind("standards_owner", "devleaps")]);
    expect(state.calls.some((c) => /^(overview|members|devices)/.test(c))).toBe(false);
    expect(html).not.toContain("Open on Devices");
    expect(html).toContain('href="/config?node=team-platform"');
    expect(html).not.toContain('href="/insights?node=team-platform"');
  });

  it("shows a team lead nothing of another team but its profile", async () => {
    const html = await render([bind("team_lead", "devleaps.opco-nl.team-data")]);
    expect(state.calls.some((c) => /^(overview|members|devices)/.test(c))).toBe(false);
    expect(html).not.toContain("?node=team-platform");
    expect(html).toContain("Effective profile");
  });

  it("leaves the tiles out when the API refuses them, and keeps the rest", async () => {
    state.refused.add("overview:team-platform");
    const html = await render([bind("team_lead", TEAM)]);
    expect(html).not.toContain("Adoption and devices");
    expect(html).toContain("lead@example.com");
  });

  it("refuses a developer, who may read no node's profile", async () => {
    const html = await render([bind("developer", TEAM)]);
    expect(state.calls).toEqual([]);
    expect(html).toContain("Not part of your roles");
  });
});
