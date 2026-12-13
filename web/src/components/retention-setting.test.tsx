import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { TenantSettings } from "@/lib/api-types";
import { RetentionSetting } from "./retention-setting";

function settings(overrides: Partial<TenantSettings> = {}): TenantSettings {
  return {
    tenant: "acme",
    home: false,
    platform: {
      config_source: null,
      entra_tenant_ids: [],
      mcp_urls: {},
      bootstrap_admins: [],
      feature_flags: {},
      limits: {},
      telemetry_retention: { events_days: 7, aggregates_days: null },
    },
    sources: {} as TenantSettings["sources"],
    editable: ["telemetry_retention"],
    config: { profile_ttl_seconds: null, retention_days: null, default_node: null },
    plan: null,
    retention: { events_days: 7, aggregates_days: 14, plan_days: 14, plan: "Free" },
    ...overrides,
  };
}

function view(initial: TenantSettings): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <RetentionSetting initial={initial} />
    </QueryClientProvider>,
  );
}

describe("the telemetry retention setting (TEMPA-285)", () => {
  it("shows the days that apply, the plan's limit and where the value comes from", () => {
    const html = view(settings());
    expect(html).toContain("Events 7 days, aggregates 14 days.");
    expect(html).toContain("The Free plan keeps telemetry for at most 14 days.");
    expect(html).toContain("Set for this organisation.");
    expect(html).toContain(">Edit<");
  });

  it("is read-only when the API does not list it as editable", () => {
    expect(view(settings({ editable: [] }))).not.toContain(">Edit<");
  });

  it("shows nothing for a tempa-api before the setting", () => {
    expect(view(settings({ retention: undefined }))).toBe("");
  });
});
