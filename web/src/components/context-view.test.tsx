import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ContextEndpoint, ContextNode, McpContext } from "@/lib/api-types";
import { CONTEXT_HREF, allowedPath, navFor } from "@/lib/nav";
import { ContextView } from "./context-view";

const ATLAS: ContextEndpoint = {
  name: "company-docs",
  description: "Atlas, the second brain",
  url: "https://atlas.example.com/mcp",
  auth: "per-user",
  scope: null,
  tools: ["search", "fetch"],
  source: "mcp/company-docs.yaml",
  pack: null,
  withdrawn: false,
};
const JIRA: ContextEndpoint = {
  ...ATLAS,
  name: "jira",
  description: null,
  url: "https://jira.example.com/mcp",
  auth: "tempa-device",
  tools: null,
  source: "packs/tickets/mcp/jira.yaml",
  pack: "tickets",
  withdrawn: true,
};

function node(id: string, endpoints: string[], via: ContextNode["via"] = "live"): ContextNode {
  return {
    node: id,
    name: `Team ${id}`,
    kind: "team",
    path: `acme.${id}`,
    repos: [`github.com/acme/${id}`],
    via,
    endpoints: endpoints.map((name) => ({ name, auth: "per-user", tools: ["search"], from: "acme" })),
  };
}

const DATA: McpContext = {
  version: "abc123def4567890",
  strict_repos: false,
  endpoints: [ATLAS, JIRA],
  nodes: [node("data", ["company-docs"]), node("web", [], "minimal"), node("ops", [])],
};

const render = (data: McpContext, counts: Parameters<typeof ContextView>[0]["counts"] = null) =>
  renderToStaticMarkup(<ContextView data={data} counts={counts} />);

const bind = (role: string, path: string) =>
  ({ role, path, node: path.split(".").at(-1)! }) as Parameters<typeof navFor>[0][number];

describe("ContextView (gap audit step 8)", () => {
  it("shows every endpoint with how it signs in, its tools and the teams that get it", () => {
    const html = render(DATA);
    expect(html).toContain("company-docs");
    expect(html).toContain("Atlas, the second brain");
    expect(html).toContain("Each person signs in");
    expect(html).toContain("search, fetch");
    expect(html).toContain('href="/teams/data"');
    expect(html).toContain("mcp/company-docs.yaml");
    // From a pack, withdrawn by the kill list, every tool.
    expect(html).toContain("pack tickets");
    expect(html).toContain("withdrawn");
    expect(html).toContain("every tool");
    expect(html).toContain("none in your part of the tree");
  });

  it("gives a platform owner sign-in counts, never names", () => {
    const html = render(DATA, { endpoints: { "company-docs": { connected: 4, needs_reconnect: 1 } } });
    expect(html).toContain("Signed in");
    expect(html).toContain("4 people signed in, 1 needs to reconnect");
    expect(html).toContain("no sign-in needed");
    expect(html).toContain('href="/me/servers"');
  });

  it("leaves the counts out for anyone the API gives none (team lead, auditor, node admin)", () => {
    const html = render(DATA, null);
    expect(html).not.toContain("Signed in");
    expect(html).not.toContain("people signed in");
  });

  it("says per node what its developers get, and why a node gets nothing", () => {
    const html = render(DATA);
    expect(html).toContain("set on <span");
    expect(html).toContain("github.com/acme/data");
    expect(html).toMatch(/kill switch serves the minimal profile/);
    expect(html).toContain("No MCP endpoint reaches this node.");
  });

  it("mentions strict mode only when it is on", () => {
    expect(render(DATA)).not.toContain("Strict mode");
    expect(render({ ...DATA, strict_repos: true })).toContain(
      "Strict mode is on: a repo that no node registered gets no MCP endpoint.",
    );
  });

  it("has an empty state before the first publish, without endpoints and without nodes in scope", () => {
    expect(render({ ...DATA, version: null, endpoints: [], nodes: [] })).toContain("No config is live yet");
    const none = render({ ...DATA, endpoints: [], nodes: [] });
    expect(none).toContain("No MCP endpoints in the live config");
    expect(none).toContain('href="/config/drafts"');
    expect(none).toContain("No part of the tree in your scope");
  });
});

describe("who opens the Context page", () => {
  it("is for config.read: every admin role, never a developer or a partner admin only", () => {
    for (const role of ["platform_owner", "node_admin", "team_lead", "standards_owner", "auditor"]) {
      const roles = [bind(role, "acme.nl")];
      expect(allowedPath(CONTEXT_HREF, roles), role).toBe(true);
      expect(navFor(roles).find((i) => i.href === CONTEXT_HREF)?.label, role).toBe("Context");
    }
    for (const roles of [[bind("developer", "acme")], [bind("partner_admin", "acme")], []]) {
      expect(allowedPath(CONTEXT_HREF, roles)).toBe(false);
      expect(navFor(roles).map((i) => i.href)).not.toContain(CONTEXT_HREF);
    }
  });
});
