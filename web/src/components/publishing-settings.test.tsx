import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { SettingSource, TenantSettings } from "@/lib/api-types";
import { approvalsForm } from "@/lib/publishing-settings";
import { ApprovalsFields, McpUrlFields, PublishingSettings, PullRequestFields } from "./publishing-settings";

const noop = () => undefined;
const EDITABLE = ["publish_approvals", "config_pull_requests", "mcp_urls"];

function settings(editable: string[], sources: Partial<Record<string, SettingSource>> = {}): TenantSettings {
  const platform = {
    config_source: null,
    config_mode: "git" as const,
    entra_tenant_ids: [],
    mcp_urls: { "company-docs": "https://brain.example.com/mcp" },
    bootstrap_admins: [],
    feature_flags: {},
    limits: {},
    publish_approvals: { required: 1, by_kind: { tenant: 2 } },
    config_pull_requests: { enabled: true, branch_prefix: "tempa/" },
  };
  const all = Object.fromEntries(Object.keys(platform).map((k) => [k, sources[k] ?? "tenant"]));
  return {
    tenant: "acme",
    home: false,
    platform,
    sources: all as TenantSettings["sources"],
    editable,
    config: { profile_ttl_seconds: null, retention_days: null, default_node: null },
    plan: null,
  };
}

function view(initial: TenantSettings): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <PublishingSettings initial={initial} />
    </QueryClientProvider>,
  );
}

describe("the publishing settings (TEMPA-272)", () => {
  it("shows each value with where it comes from, and Edit for a platform owner", () => {
    const html = view(settings(EDITABLE));
    expect(html).toContain("1 per draft; tenant: 2");
    expect(html).toContain("On, branches tempa/draft-…");
    expect(html).toContain("company-docs: https://brain.example.com/mcp");
    expect(html).toContain("Set for this organisation.");
    expect(html.match(/>Edit</g)).toHaveLength(3);
  });

  it("shows a key the API does not let the viewer change read-only, with who set it", () => {
    const html = view(settings(["publish_approvals"], { mcp_urls: "environment" }));
    expect(html.match(/>Edit</g)).toHaveLength(1);
    expect(html).toContain("Set by the installation&#x27;s operator. Only the operator changes this.");
  });

  it("lets nothing be changed when the API lists no editable key", () => {
    expect(view(settings([]))).not.toContain(">Edit<");
  });
});

describe("the publishing forms", () => {
  it("approvals: on with a count per draft and per kind of node", () => {
    const html = renderToStaticMarkup(
      <ApprovalsFields form={approvalsForm({ required: 2, by_kind: { team: 1 } })} onChange={noop} />,
    );
    expect(html).toContain("Drafts need approvals before they are published");
    expect(html).toContain("Approvals per draft (0 to 5)");
    expect(html).toContain('id="approvals-required" inputMode="numeric"');
    expect(html).toContain('value="2"');
    for (const label of [
      "The whole organisation",
      "An operating company",
      "A department",
      "A team",
      "A project",
    ])
      expect(html).toContain(label);
    const off = renderToStaticMarkup(<ApprovalsFields form={approvalsForm(null)} onChange={noop} />);
    expect(off).not.toContain("Approvals per draft");
  });

  it("pull requests: on or off and the branch prefix", () => {
    const html = renderToStaticMarkup(
      <PullRequestFields form={{ enabled: true, prefix: "tempa/" }} onChange={noop} />,
    );
    expect(html).toContain("Open a pull request on the config repository for each draft");
    expect(html).toContain("Branch prefix (ends in a slash)");
    expect(html).toContain('value="tempa/"');
  });

  it("MCP urls: a labelled row per endpoint with Remove, and Add an endpoint", () => {
    const html = renderToStaticMarkup(
      <McpUrlFields
        rows={[{ name: "company-docs", url: "https://brain.example.com/mcp" }]}
        onChange={noop}
      />,
    );
    expect(html).toContain('<label for="mcp-name-0"');
    expect(html).toContain('<label for="mcp-url-0"');
    expect(html).toContain('aria-label="Remove company-docs"');
    expect(html).toContain("Add an endpoint");
  });
});
