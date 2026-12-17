import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Role, RoleBinding, TenantSettings } from "@/lib/api-types";
import { CONFIG_TABS, VERSION_LEGEND, configIntro, configViewer } from "@/lib/config-pages";
import { NoVersions } from "./config-page";
import { DRAFT_TABS, PublishButton } from "./drafts-view";
import { HowThisWorks } from "./how-this-works";
import { StatusLegend, SubNav } from "./sub-nav";
import { PublishingSettings } from "./publishing-settings";
import { LimitSettingsTable, SignInSettingsTable } from "./tenant-settings-table";

function publishing(initial: TenantSettings): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <PublishingSettings initial={initial} />
    </QueryClientProvider>,
  );
}

function bind(role: Role, path: string): RoleBinding {
  return { role, path, node: path.split(".").pop()! };
}

const OWNER = [bind("platform_owner", "devleaps")];
const AUDITOR = [bind("auditor", "devleaps")];

function settings(mode: "git" | "managed"): TenantSettings {
  const platform = {
    config_source: null,
    config_mode: mode,
    entra_tenant_ids: ["00000000-0000-0000-0000-000000000001"],
    mcp_urls: { "company-docs": "https://mcp.example.com" },
    bootstrap_admins: ["owner@example.com"],
    feature_flags: { work_board: true },
    limits: {},
    min_cli_version: null,
    publish_approvals: null,
    config_pull_requests: { enabled: false, branch_prefix: "tempa/" },
  };
  const sources = Object.fromEntries(Object.keys(platform).map((k) => [k, "default"]));
  return {
    tenant: "acme",
    home: false,
    platform,
    sources: sources as TenantSettings["sources"],
    editable: [],
    config: { profile_ttl_seconds: null, retention_days: null, default_node: null },
    plan: null,
  };
}

describe("the Config tab bar", () => {
  it("is a labelled nav of links with the current page marked", () => {
    const html = renderToStaticMarkup(
      <SubNav label="Config" links={CONFIG_TABS} current="/config/rollout" />,
    );
    expect(html).toContain('<nav aria-label="Config"');
    expect(html).toMatch(/aria-current="page"[^>]*href="\/config\/rollout"/);
    expect(html.match(/aria-current/g)).toHaveLength(1);
    expect(html).not.toContain('role="tab"');
  });
});

describe("How this works", () => {
  it("starts open, with the viewer's text and the doc link, and renders without storage", () => {
    const intro = configIntro("drafts", configViewer(AUDITOR, "managed"));
    const html = renderToStaticMarkup(<HowThisWorks id="config-drafts" intro={intro} />);
    expect(html).toContain("<details open=");
    expect(html).toContain("How this works");
    expect(html).toContain("platform owners make and publish them");
    expect(html).toContain('href="/docs/config#drafts-change-the-config-in-tempa"');
  });
});

describe("mode-aware empty states and settings", () => {
  it("tell a managed tenant to publish a draft, and a Git tenant to commit", () => {
    const managed = renderToStaticMarkup(<NoVersions viewer={configViewer(OWNER, "managed")} />);
    expect(managed).toContain("Start a draft");
    expect(managed).not.toMatch(/commit|merge|config repo/i);
    const reader = renderToStaticMarkup(<NoVersions viewer={configViewer(AUDITOR, "managed")} />);
    expect(reader).toContain("Platform owners publish a draft");
    const git = renderToStaticMarkup(<NoVersions viewer={configViewer(AUDITOR, "git")} />);
    expect(git).toContain("commit on the config repository");
  });

  it("show pull requests from Tempa to a Git tenant only", () => {
    expect(publishing(settings("git"))).toContain("Pull requests from Tempa");
    const managed = publishing(settings("managed"));
    expect(managed).not.toContain("Pull requests from Tempa");
    expect(managed).toContain("Publish approvals");
    expect(managed).toContain("MCP endpoint urls");
  });

  it("keep the sign-in and limit rows on their own pages", () => {
    const config = publishing(settings("git"));
    expect(config).not.toContain("Bootstrap admins");
    expect(renderToStaticMarkup(<SignInSettingsTable settings={settings("git")} />)).toContain(
      "Entra directories",
    );
    expect(renderToStaticMarkup(<LimitSettingsTable settings={settings("git")} />)).toContain(
      "Oldest supported CLI",
    );
  });

  it("explain the version statuses", () => {
    const html = renderToStaticMarkup(<StatusLegend label="Version statuses" entries={VERSION_LEGEND} />);
    expect(html).toContain('aria-label="Version statuses"');
    for (const status of ["live", "valid", "superseded", "invalid", "pending"])
      expect(html).toContain(status);
  });
});

describe("a draft's tabs and Publish", () => {
  it("has Diff against live and Preview as tabs of their own", () => {
    expect(DRAFT_TABS.map(([id]) => id)).toEqual(["tree", "assets", "policies", "files", "diff", "preview"]);
  });

  it("shows why Publish is off beside the button", () => {
    const html = renderToStaticMarkup(
      <PublishButton
        draft={{ publish: { allowed: false, reason: "Needs 1 more approval", action: null } }}
        onPublish={() => {}}
      />,
    );
    expect(html).toContain('id="publish-reason"');
    expect(html).toContain("Needs 1 more approval");
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*aria-describedby="publish-reason"/);
  });

  it("shows no reason when Publish is on", () => {
    const html = renderToStaticMarkup(
      <PublishButton
        draft={{ publish: { allowed: true, reason: null, action: null } }}
        onPublish={() => {}}
      />,
    );
    expect(html).not.toContain("publish-reason");
    expect(html).not.toContain(`disabled=""`);
  });
});
