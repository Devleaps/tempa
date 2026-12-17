import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Profile, Why } from "@/generated";
import type { ConfigHome } from "@/lib/config-home";
import { profileSections } from "@/lib/why";
import { ProfileSections } from "./profile-sections";

const TEAM = "devleaps.opco-nl.team-a";
const why = (node: string, mode: Why["mode"]): Why => ({ node, mode, version: "fixture1" });

const profile: Profile = {
  version: "fixture1",
  issued_at: "2026-11-07T00:00:00Z",
  expires_at: "2026-11-14T00:00:00Z",
  tenant: { id: "devleaps", name: "Devleaps" },
  node: { id: "team-a", path: TEAM, kind: "team" },
  standards: [
    { name: "git-and-pr", content: "# Git", content_hash: "h1", why: why("devleaps.opco-nl", "locked") },
  ],
  skills: [],
  commands: [],
  agents: [],
  policies: { bundles: [], default_decision: "ask" },
  mcp: [],
  permissions: { allow: [], ask: [], deny: ["Bash(rm -rf:*)"] },
  settings: {},
  telemetry: { enabled: true, log_prompts: false, log_tool_details: false },
  offline: { allow_tools: ["Read"], default_decision: "ask" },
};

const MANAGED: ConfigHome = { managed: true, name: null, url: null, files: null };

function render(home: ConfigHome = MANAGED): string {
  const sections = profileSections(
    profile,
    {
      standards: { "git-and-pr": "standards/git-and-pr.md" },
      skills: {},
      commands: {},
      agents: {},
      mcp: {},
      policies: {},
      nodes: {},
    },
    {
      chains: {
        standards: {
          "git-and-pr": {
            present: true,
            steps: [
              { node: "devleaps", action: "added", mode: "open" },
              { node: "devleaps.opco-nl", action: "overridden", mode: "locked" },
            ],
          },
        },
        skills: {
          tdd: {
            present: false,
            steps: [
              { node: "devleaps", action: "added", mode: "open" },
              { node: TEAM, action: "removed", mode: "extendable" },
            ],
          },
        },
      },
      ruleSources: { allow: {}, ask: {}, deny: { "Bash(rm -rf:*)": "devleaps" } },
    },
  );
  return renderToStaticMarkup(
    <ProfileSections
      sections={sections}
      nodePath={TEAM}
      linkableNodes={["opco-nl"]}
      home={home}
      telemetry={profile.telemetry}
    />,
  );
}

describe("ProfileSections with the chain (TEMPA-273)", () => {
  it("shows every step of an item's chain, the nodes linked where the viewer may open them", () => {
    const html = render();
    expect(html).toContain('aria-label="Chain of git-and-pr"');
    expect(html).toContain("Overrode");
    expect(html).toContain('href="/teams/opco-nl"');
  });

  it("shows an item set at the tenant and removed lower down with both steps", () => {
    const html = render();
    const removed = html.slice(html.indexOf('aria-label="Skills removed on the path"'));
    expect(removed).toContain(">tdd<");
    expect(removed).toContain('title="Added at devleaps (open)"');
    expect(removed).toContain(`title="Removed at ${TEAM} (extendable)"`);
    expect(removed).toContain("this node");
  });

  it("names the node that set every permission rule", () => {
    const html = render();
    const rules = html.slice(html.indexOf("Bash(rm -rf:*)"));
    expect(rules).toMatch(/set at <\/span><span class="font-mono text-fg">devleaps<\/span>/);
  });

  it("shows no config repo path for a managed tenant", () => {
    expect(render()).not.toContain("standards/git-and-pr.md");
    expect(render({ managed: false, name: null, url: null, files: null })).toContain(
      "standards/git-and-pr.md",
    );
  });
});
