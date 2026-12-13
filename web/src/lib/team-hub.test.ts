import { describe, expect, it } from "vitest";
import type { Role, RoleBinding } from "./api-types";
import { CHANGES_HREF, CONTEXT_HREF, GUARDRAILS_HREF, INSIGHTS_HREF } from "./nav";
import { hubSections, teamLinks } from "./team-hub";

const bind = (role: Role, path: string): RoleBinding => ({ role, path, node: path.split(".").pop()! });

const TEAM = "devleaps.opco-nl.team-platform";
const OTHER = "devleaps.opco-nl.team-data";

const owner = bind("platform_owner", "devleaps");
const nodeAdmin = bind("node_admin", "devleaps.opco-nl");
const lead = bind("team_lead", TEAM);
const standards = bind("standards_owner", "devleaps");
const auditor = bind("auditor", "devleaps");
const dev = bind("developer", TEAM);

describe("the parts of a team's hub per role (gap audit 5.4 step 6)", () => {
  it("gives a team lead their own team's tiles, people and devices", () => {
    expect(hubSections([lead], TEAM)).toEqual({ tiles: true, people: true, devices: true });
  });

  it("gives a team lead nothing of another team but its profile", () => {
    expect(hubSections([lead], OTHER)).toEqual({ tiles: false, people: false, devices: false });
  });

  it("gives node admins and platform owners every part below them", () => {
    for (const roles of [[nodeAdmin], [owner]]) {
      expect(hubSections(roles, OTHER)).toEqual({ tiles: true, people: true, devices: true });
    }
  });

  it("gives an auditor the people only: the API counts no team numbers for them", () => {
    expect(hubSections([auditor], TEAM)).toEqual({ tiles: false, people: true, devices: false });
  });

  it("gives a standards owner and a developer none of these parts", () => {
    for (const roles of [[standards], [dev]]) {
      expect(hubSections(roles, TEAM)).toEqual({ tiles: false, people: false, devices: false });
    }
  });
});

describe("the hub's links to the rest of the console", () => {
  const hrefs = (roles: RoleBinding[], path = TEAM) =>
    teamLinks(roles, "team-platform", path).map((l) => l.href);

  it("links Guardrails, Context, Insights and Changes with the node for a team lead", () => {
    const links = teamLinks([lead], "team-platform", TEAM);
    expect(links.map((l) => l.label)).toEqual(["Guardrails", "Context", "Adoption and decisions", "Changes"]);
    expect(links.map((l) => l.href)).toEqual([
      `${GUARDRAILS_HREF}?node=team-platform`,
      `${CONTEXT_HREF}?node=team-platform`,
      `${INSIGHTS_HREF}?node=team-platform`,
      `${CHANGES_HREF}?node=team-platform`,
    ]);
    for (const l of links) expect(l.note).not.toBe("");
  });

  it("leaves out what the viewer may not open on that node", () => {
    expect(hrefs([lead], OTHER)).toEqual([]);
    // A standards owner approves and reads config, but reads no KPIs.
    expect(hrefs([standards])).toEqual([
      `${GUARDRAILS_HREF}?node=team-platform`,
      `${CONTEXT_HREF}?node=team-platform`,
      `${CHANGES_HREF}?node=team-platform`,
    ]);
    // An auditor reads the guardrails (read-only) and approves nothing.
    expect(hrefs([auditor])).toContain(`${GUARDRAILS_HREF}?node=team-platform`);
    expect(hrefs([dev])).toEqual([]);
  });

  it("encodes the node", () => {
    expect(teamLinks([owner], "a b&c", TEAM)[0]!.href).toBe(`${GUARDRAILS_HREF}?node=a+b%26c`);
  });
});
